"""Bounded LLM validation recovery, rate-limit backoff, and DLQ quarantine.

All provider, sleep, randomness, database, and memory dependencies are injected.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from typing import Any, Callable, Mapping
import json
import random
import traceback

from core.institutional_memory import update_memory_on_event

class DeadLetterStore:
    def enqueue(self, record: Mapping[str, Any]) -> None:
        raise NotImplementedError

class InMemoryDeadLetterQueue(DeadLetterStore):
    def __init__(self):
        self.records: list[dict[str, Any]] = []
    def enqueue(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))

class SupabaseDeadLetterQueue(DeadLetterStore):
    """Service client is injected; this adapter never creates credentials or network clients."""
    def __init__(self, client: Any):
        if client is None or not hasattr(client, "table"):
            raise ValueError("configured Supabase client is required")
        self.client = client
    def enqueue(self, record: Mapping[str, Any]) -> None:
        self.client.table("agent_dead_letter_queue").insert(dict(record)).execute()

@dataclass(frozen=True)
class RecoveryConfig:
    max_validation_retries: int = 2
    max_rate_limit_retries: int = 3
    base_delay_seconds: float = 2.0
    multiplier: float = 2.0
    max_delay_seconds: float = 10.0

def is_rate_limit_error(error: BaseException) -> bool:
    return getattr(error, "status_code", None) == 429 or getattr(error, "status", None) == 429 or "rate limit" in type(error).__name__.casefold() or "too many requests" in str(error).casefold()

def backoff_delay(attempt: int, *, base: float = 2.0, multiplier: float = 2.0,
                  maximum: float = 10.0, random_value: float = 0.5) -> float:
    if attempt < 0 or base < 0 or multiplier < 1 or maximum < 0:
        raise ValueError("invalid backoff configuration")
    jitter = min(1.0, max(0.0, float(random_value)))
    ceiling = min(maximum, base * (multiplier ** attempt))
    return ceiling * (0.5 + 0.5 * jitter)

def _validation_error(validator: Callable[[Any], Any], parsed: Any) -> str | None:
    try:
        result = validator(parsed)
        if result is False:
            return "validator returned false"
        if isinstance(result, str) and result:
            return result
        return None
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"

def with_self_healing(operation: Callable[..., Any], *, validator: Callable[[Any], Any],
                      dlq: DeadLetterStore, agent_name: str = "unknown",
                      memory_store: Any = None, config: RecoveryConfig | None = None,
                      sleep_fn: Callable[[float], None] = lambda _seconds: None,
                      random_fn: Callable[[], float] = random.random):
    """Return a callable accepting (prompt, payload); exhausted work is quarantined and returns None."""
    cfg = config or RecoveryConfig()
    if cfg.max_validation_retries < 0 or cfg.max_rate_limit_retries < 0:
        raise ValueError("retry counts cannot be negative")
    def wrapped(prompt: str, payload: Any = None):
        current_prompt = str(prompt)
        validation_retries = 0
        rate_retries = 0
        total_attempts = 0
        last_error: BaseException | None = None
        while True:
            total_attempts += 1
            try:
                raw = operation(current_prompt, payload)
                parsed = raw if isinstance(raw, (dict, list)) else json.loads(raw)
                error = _validation_error(validator, parsed)
                if error is None:
                    if validation_retries or rate_retries:
                        _record_memory(memory_store, "failure_mode",
                            f"{agent_name} recovered after {validation_retries} schema retries and {rate_retries} rate-limit retries",
                            f"recovery:{agent_name}:{total_attempts}")
                    return parsed
                last_error = ValueError(error)
                if validation_retries < cfg.max_validation_retries:
                    validation_retries += 1
                    current_prompt = (current_prompt + "\n\nCORRECTION REQUIRED: Previous output failed validation. "
                        "Return only corrected JSON. Exact validation error: " + error)
                    continue
                break
            except Exception as exc:
                last_error = exc
                if is_rate_limit_error(exc) and rate_retries < cfg.max_rate_limit_retries:
                    delay = backoff_delay(rate_retries, base=cfg.base_delay_seconds,
                        multiplier=cfg.multiplier, maximum=cfg.max_delay_seconds,
                        random_value=random_fn())
                    rate_retries += 1
                    sleep_fn(delay)
                    continue
                if not is_rate_limit_error(exc) and isinstance(exc, (json.JSONDecodeError, ValueError)) and validation_retries < cfg.max_validation_retries:
                    validation_retries += 1
                    current_prompt = (current_prompt + "\n\nCORRECTION REQUIRED: Previous output was invalid JSON. "
                        "Exact validation error: " + f"{type(exc).__name__}: {exc}" + ". Return only corrected JSON.")
                    continue
                break
        _quarantine(dlq, memory_store, agent_name, payload, last_error, total_attempts)
        return None
    return wraps(operation)(wrapped)

def _record_memory(store: Any, category: str, content: str, source_event: str) -> None:
    if store is None:
        return
    try:
        update_memory_on_event(store, category=category, content=content[:1800],
                               source_event=source_event[:160], confidence=0.85)
    except Exception:
        # Memory is best-effort and must never break the main execution loop.
        return

def _quarantine(dlq: DeadLetterStore, memory_store: Any, agent_name: str,
                payload: Any, error: BaseException | None, retry_count: int) -> None:
    message = f"{type(error).__name__}: {error}" if error else "Unknown terminal failure"
    record = {"agent_name": str(agent_name)[:120], "error_type": type(error).__name__ if error else "UnknownError",
              "error_message": message[:4000], "stack_trace": "".join(traceback.format_exception(type(error), error, error.__traceback__))[-12000:] if error else "", "payload": payload if isinstance(payload, (dict, list, str, int, float, bool)) or payload is None else repr(payload)[:4000],
              "retry_count": int(retry_count), "status": "PENDING_REVIEW", "resolved": False}
    try:
        dlq.enqueue(record)
    except Exception:
        # Keep the worker alive even if the DLQ adapter is unavailable.
        pass
    _record_memory(memory_store, "failure_mode",
        f"{agent_name} exhausted recovery attempts; quarantined as PENDING_REVIEW ({record['error_type']})",
        f"dlq:{agent_name}:{retry_count}")
