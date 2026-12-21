"""Fail-closed production preflight and autonomous-outreach interlock.

All state is supplied by environment snapshots/adapters; this module performs no
network calls and never sends email or Discord messages.
"""
from __future__ import annotations

import math
import os
from typing import Any, Mapping

REQUIRED = {
    "GMAIL_USER": (6, False),
    "GMAIL_APP_PASSWORD": (16, True),
    "RESEND_API_KEY": (24, True),
    "RESEND_WEBHOOK_SECRET": (24, True),
    "NOWPAYMENTS_API_KEY": (24, True),
    "NOWPAYMENTS_IPN_SECRET": (24, True),
    "DEAL_APPROVAL_HMAC_SECRET": (32, True),
    "DISCORD_BOSS_WEBHOOK": (24, True),
    "DEAL_LOCK_WEBHOOK": (24, True),
    "BUSINESS_POSTAL_ADDRESS": (12, False),
}
def _alias_value(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = str(env.get(name, "")).strip()
        if value:
            return value
    return ""

SENDER_EMAIL = "ummehiba290@gmail.com"
SENDER_DOMAIN = "contact@ummehiba.agency"

def _entropy_bits_per_char(value: str) -> float:
    if not value:
        return 0.0
    counts = {char: value.count(char) for char in set(value)}
    return -sum((count / len(value)) * math.log2(count / len(value)) for count in counts.values())

def _valid_secret(name: str, value: str, minimum: int) -> tuple[bool, str]:
    if len(value.encode("utf-8")) < minimum:
        return False, f"must be at least {minimum} bytes"
    if _entropy_bits_per_char(value) < 2.5:
        return False, "estimated character entropy is below 2.5 bits/character"
    if name == "DEAL_APPROVAL_HMAC_SECRET" and len(value.encode("utf-8")) < 32:
        return False, "must be at least 32 bytes"
    return True, ""

def run_preflight_audit(
    *,
    environ: Mapping[str, str] | None = None,
    circuit_breaker: Mapping[str, Any] | None = None,
    pacing: Mapping[str, Any] | None = None,
    dlq: Any = None,
) -> dict[str, Any]:
    """Audit configuration and health. Degraded + enabled outreach creates a DLQ abort."""
    env = dict(os.environ if environ is None else environ)
    aliases = {"GMAIL_USER": ("SENDER_EMAIL", "GMAIL_USER"), "DISCORD_BOSS_WEBHOOK": ("DISCORD_BOSS_WEBHOOK_URL", "DISCORD_BOSS_WEBHOOK"), "DEAL_LOCK_WEBHOOK": ("DISCORD_DEAL_WEBHOOK_URL", "DEAL_LOCK_WEBHOOK", "DISCORD_DEAL_WEBHOOK")}
    for canonical, names in aliases.items():
        resolved = _alias_value(env, *names)
        if resolved:
            env[canonical] = resolved
    missing: list[str] = []
    failures: list[str] = []
    secret_checks: dict[str, str] = {}
    for name, (minimum, entropy_required) in REQUIRED.items():
        value = str(env.get(name, "")).strip()
        if not value:
            missing.append(name)
            secret_checks[name] = "MISSING"
            continue
        if entropy_required:
            valid, reason = _valid_secret(name, value, minimum)
            if not valid:
                failures.append(f"{name}: {reason}")
                secret_checks[name] = f"INVALID: {reason}"
            else:
                secret_checks[name] = "OK"
        elif len(value.encode("utf-8")) < minimum:
            failures.append(f"{name}: must be at least {minimum} bytes")
            secret_checks[name] = "INVALID"
        else:
            secret_checks[name] = "OK"

    breaker = dict(circuit_breaker or {})
    breaker_state = str(breaker.get("state", env.get("CIRCUIT_BREAKER_STATE", ""))).upper()
    try:
        bounce_rate = float(breaker.get("bounce_rate_24h", env.get("BOUNCE_RATE_24H", "nan")))
    except (TypeError, ValueError):
        bounce_rate = float("nan")
    breaker_ok = breaker_state == "CLOSED" and math.isfinite(bounce_rate) and 0 <= bounce_rate < 0.02
    if not breaker_ok:
        failures.append("Circuit breaker must be CLOSED with 24h hard-bounce rate below 2.0%")

    pace = dict(pacing or {})
    def number(key: str, default: Any, cast: Any = float):
        try:
            return cast(pace.get(key, env.get(key, default)))
        except (TypeError, ValueError):
            return None
    cap = number("MAX_EMAILS_24H", 24, int)
    per_run = number("MAX_NEW_EMAILS_PER_RUN", 2, int)
    interval = number("MIN_DISPATCH_INTERVAL_SECONDS", 120, int)
    sent = number("EMAILS_SENT_24H", 0, int)
    this_run = number("NEW_EMAILS_THIS_RUN", 0, int)
    since_last = number("SECONDS_SINCE_LAST_DISPATCH", 10**9, float)
    pacing_checks = {
        "rolling_24h_cap": cap is not None and cap <= 24 and cap > 0 and sent is not None and 0 <= sent <= cap,
        "new_emails_per_run": per_run is not None and per_run <= 2 and per_run > 0 and this_run is not None and 0 <= this_run <= per_run,
        "minimum_dispatch_interval": interval is not None and interval >= 120 and since_last is not None and since_last >= interval,
    }
    for name, ok in pacing_checks.items():
        if not ok:
            failures.append(f"Pacing invariant failed: {name}")

    if missing:
        failures.append("Missing required environment variables: " + ", ".join(missing))
    enabled = str(env.get("ENABLE_AUTONOMOUS_OUTREACH", "false")).strip().lower() == "true"
    passed = not failures
    safety_abort = enabled and not passed
    dlq_written = False
    if safety_abort and dlq is not None:
        record = {
            "agent_name": "PreflightInterlock",
            "error_type": "PreflightSafetyAbort",
            "error_message": "Autonomous outreach requested while preflight is degraded: " + "; ".join(failures),
            "payload": {"missing": missing, "failures": failures, "sender": f"{SENDER_EMAIL} / {SENDER_DOMAIN}"},
            "retry_count": 0,
            "status": "PENDING_REVIEW",
            "resolved": False,
        }
        try:
            if hasattr(dlq, "enqueue"):
                dlq.enqueue(record)
            else:
                dlq.table("agent_dead_letter_queue").insert(record).execute()
            dlq_written = True
        except Exception:
            failures.append("DLQ write failed during safety abort")
    return {
        "passed": passed,
        "launch_allowed": passed,
        "outbound_enabled": enabled,
        "outbound_allowed": enabled and passed,
        "safety_abort": safety_abort,
        "dlq_written": dlq_written,
        "missing": missing,
        "failures": failures,
        "secret_checks": secret_checks,
        "circuit_breaker": {"state": breaker_state or "UNKNOWN", "bounce_rate_24h": bounce_rate, "healthy": breaker_ok},
        "pacing": pacing_checks,
        "sender_identity": f"{SENDER_EMAIL} / {SENDER_DOMAIN}",
    }
