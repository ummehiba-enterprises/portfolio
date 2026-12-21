"""Discord message composition and explicitly gated dispatch.

No network client is created here. A caller must inject a transport and opt in.
"""
from __future__ import annotations
from dataclasses import dataclass
import inspect
import os
from typing import Callable, Mapping, Any

ALLOWED_REPLY_EVENTS = {"HOT_LEAD", "OBJECTION_RAISED", "COUNTEROFFER_RECEIVED"}
ROOM_BOSS = "boss"
ROOM_DEAL = "approval"

DISCORD_USER_AGENT = (
    "UmmeHiba-Agency-Bot/1.0 "
    "(compatible; DiscordWebhook/2.0; +https://ummehiba-agency-hq.vercel.app)"
)


def discord_request_headers() -> dict[str, str]:
    """Headers required by HTTP transports posting to Discord webhooks."""
    return {
        "Content-Type": "application/json",
        "User-Agent": DISCORD_USER_AGENT,
    }


def resolve_webhook_url(room: str, environ: Mapping[str, str] | None = None) -> str:
    """Resolve Discord webhook aliases for a logical room; never logs credentials."""
    env = os.environ if environ is None else environ
    aliases = {
        ROOM_BOSS: ("DISCORD_BOSS_WEBHOOK_URL", "DISCORD_BOSS_WEBHOOK"),
        ROOM_APPROVAL: ("DISCORD_DEAL_WEBHOOK_URL", "DEAL_LOCK_WEBHOOK", "DISCORD_DEAL_WEBHOOK"),
    }
    if room not in aliases:
        raise ValueError("unknown Discord room")
    return next((str(env.get(key, "")).strip() for key in aliases[room] if str(env.get(key, "")).strip()), "")
ROOM_RESEARCH = "research"
ROOM_APPROVAL = "approval"
MIN_QUOTE_USD = 1000

@dataclass(frozen=True)
class DispatchResult:
    sent: bool
    reason: str

def _safe(value: Any, limit: int = 900) -> str:
    # Prevent untrusted lead content from becoming Discord mentions or huge embeds.
    return str(value or "").replace("@", "@\u200b").replace("\x00", "")[:limit]

def pipeline_health(stages: Mapping[str, Any], agents: Mapping[str, Any]) -> str:
    """Missing/unknown evidence is DEGRADED; never infer healthy from absence."""
    expected_stages = {f"stage_{i}" for i in range(1, 14)}
    expected_agents = {"Hunter", "Scraper", "Strategist", "Copywriter", "Closer"}
    if not expected_stages.issubset(stages) or not expected_agents.issubset(agents):
        return "DEGRADED"
    valid = {"HEALTHY", "DEGRADED", "FAILED"}
    if any(stages[k] not in valid for k in expected_stages):
        return "DEGRADED"
    if any(agents[k] not in valid for k in expected_agents):
        return "DEGRADED"
    return "HEALTHY" if all(stages[k] == "HEALTHY" for k in expected_stages) and all(agents[k] == "HEALTHY" for k in expected_agents) else "DEGRADED"

def settled_revenue(events: list[Mapping[str, Any]]) -> float:
    """Only explicitly settled PAID_CONFIRMED events count as revenue."""
    return sum(float(e.get("amount_usd", 0)) for e in events if e.get("status") == "PAID_CONFIRMED")

def build_message(room: str, event: Mapping[str, Any]) -> dict:
    if room == ROOM_BOSS:
        return {"content": "", "embeds": [{"title": "Daily pipeline telemetry", "description": _safe(event.get("summary", "Evidence unavailable")), "fields": [{"name": "Pipeline health", "value": pipeline_health(event.get("stages", {}), event.get("agents", {}))}, {"name": "Settled revenue (USD)", "value": str(settled_revenue(event.get("payment_events", [])))}]}]}
    if room == ROOM_RESEARCH:
        kind = _safe(event.get("type", "Discovery batch"))
        if kind not in ALLOWED_REPLY_EVENTS and kind not in {"DISCOVERY_BATCH", "OUTBOUND_PROPOSAL"}:
            raise ValueError("unsupported research event")
        fields = [{"name": "Lead", "value": _safe(event.get("lead", "Not provided"))}, {"name": "Details", "value": _safe(event.get("details", "Not provided"))}]
        if kind == "OUTBOUND_PROPOSAL":
            quote = float(event.get("quote_usd", 0))
            if quote < MIN_QUOTE_USD:
                raise ValueError("quote is below the $1,000 minimum")
            fields.extend([{"name": "Tier", "value": _safe(event.get("tier", "Custom"))}, {"name": "Scope", "value": _safe(event.get("scope", "Not provided"))}, {"name": "Quote", "value": f"${quote:,.2f}"}])
        return {"content": "", "embeds": [{"title": kind, "fields": fields}]}
    if room == ROOM_APPROVAL:
        quote = float(event.get("quote_usd", 0))
        token = _safe(event.get("approval_token", ""), 2048)
        if quote < MIN_QUOTE_USD or not token:
            raise ValueError("approval requires a quote >= $1,000 and an HMAC token")
        return {"content": "@everyone", "allowed_mentions": {"parse": ["everyone"]}, "embeds": [{"title": "RED — Payment approval required", "fields": [{"name": "Lead", "value": _safe(event.get("lead", "Not provided"))}, {"name": "Scope", "value": _safe(event.get("scope", "Not provided"))}, {"name": "Final quote", "value": f"${quote:,.2f}"}, {"name": "Approval", "value": _safe(event.get("approval_url", f"/api/approve-deal?token={token}"), 2048)}, {"name": "Expiry", "value": "48 hours"}]}]}
    raise ValueError("unknown Discord room")

def dispatch(room: str, event: Mapping[str, Any], *, transport: Callable[[dict], Any] | None = None, send_live: bool = False) -> DispatchResult:
    """Dry-run by default. Live dispatch requires explicit send_live and injected transport."""
    payload = build_message(room, event)
    if not send_live:
        return DispatchResult(False, "disabled: dry-run only")
    if transport is None:
        return DispatchResult(False, "no transport configured")
    # HTTP transports can accept these headers explicitly. Preserve the
    # legacy one-argument injected transport contract for non-HTTP adapters.
    try:
        parameters = inspect.signature(transport).parameters.values()
        accepts_headers = any(
            parameter.name == "headers"
            or parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    except (TypeError, ValueError):
        accepts_headers = False
    if accepts_headers:
        transport(payload, headers=discord_request_headers())
    else:
        transport(payload)
    return DispatchResult(True, "transport accepted payload")
