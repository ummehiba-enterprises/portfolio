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
    expected_agents = {"Scout", "Crawler", "Gatekeeper", "Strategist", "Copywriter", "Sentinel", "Closer", "Settlement", "Booster", "Catalyst"}
    if not expected_stages.issubset(stages) or not expected_agents.issubset(agents):
        return "DEGRADED"
    stage_ok = {"HEALTHY", "COMPLETED"}
    stage_known = stage_ok | {"ACTIVE", "STANDBY", "DEGRADED", "FAILED"}
    agent_ok = {"HEALTHY", "OK"}
    agent_known = agent_ok | {"ACTIVE", "STANDBY", "DEGRADED", "FAILED"}
    if any(stages[k] not in stage_known for k in expected_stages):
        return "DEGRADED"
    if any(agents[k] not in agent_known for k in expected_agents):
        return "DEGRADED"
    return "HEALTHY" if all(stages[k] in stage_ok for k in expected_stages) and all(agents[k] in agent_ok for k in expected_agents) else "DEGRADED"

def settled_revenue(events: list[Mapping[str, Any]]) -> float:
    """Only explicitly settled PAID_CONFIRMED events count as revenue."""
    return sum(float(e.get("amount_usd", 0)) for e in events if e.get("status") == "PAID_CONFIRMED")

def build_production_report(run_data: dict) -> str:
    """Render a compact, readable sales-cycle report for the Boss Discord channel."""
    website = "https://ummehiba-agency-hq.vercel.app"
    top_rejections = run_data.get("top_rejections")
    if not top_rejections:
        breakdown = run_data.get("rejection_breakdown") or {}
        top_rejections = "\n".join(
            f"• {_safe(reason, 100)}: {int(count)}"
            for reason, count in sorted(
                breakdown.items(), key=lambda item: (-int(item[1]), str(item[0]))
            )[:5]
        ) or "None"
    sent = run_data.get("sent")
    if sent is None:
        sent = int(run_data.get("cold_sent", 0) or 0) + int(run_data.get("replies_sent", 0) or 0)
    payment_events = run_data.get("payment_events")
    revenue = settled_revenue(payment_events) if payment_events is not None else run_data.get("revenue", "0.00")
    resend_ids = run_data.get("resend_ids", run_data.get("resend_message_ids", "None"))
    if isinstance(resend_ids, (list, tuple)):
        resend_ids = ", ".join(str(item) for item in resend_ids) or "None"
    report = f"""
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🏢 **Ummehiba Agency — Sales Cycle Report**
🔗 {website}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**Run:** `{_safe(run_data.get('run_id', 'unknown'), 100)}` | **Status:** {_safe(run_data.get('status', 'UNKNOWN'), 40)}

📊 **Pipeline Summary**
• Discovered: {int(run_data.get('discovered', 0) or 0)}
• Qualified: {int(run_data.get('qualified', run_data.get('candidate_queue', 0)) or 0)}
• Staged: {int(run_data.get('staged', 0) or 0)}
• Emails Sent: {int(sent or 0)}
• Provider Accepted: {int(run_data.get("accepted_count", 0) or 0)}
• Delivered: {int(run_data.get("delivered_count", 0) or 0)}
• Bounced / Complained: {int(run_data.get("bounces", 0) or 0)}
• Replies Received: {int(run_data.get("replies_received", 0) or 0)}
• Gmail Inbox: {_safe(run_data.get("gmail_inbox_status", "UNKNOWN"), 40)}
• Revenue: ${_safe(revenue, 40)}

📬 **Gmail / Retry Audit**
• Latest messages fetched: {int(run_data.get("gmail_latest_messages_fetched", 0) or 0)}
• Unread messages: {int(run_data.get("gmail_unseen_count", 0) or 0)}
• Resend failure classification: {_safe(run_data.get("resend_failure_audit", {}), 250)}

🛡️ **Compliance**
• Legitimate Interest: {int(run_data.get('passed_li', run_data.get('passed_legitimate_interest', 0)) or 0)}
• Consent: {int(run_data.get('passed_consent', 0) or 0)}
• CAN-SPAM: {int(run_data.get('passed_canspam', run_data.get('passed_can_spam', 0)) or 0)}
• MX Verified: {int(run_data.get('mx_verified', 0) or 0)}

🚦 **Dispatch**
• Inspected: {int(run_data.get('inspected', (run_data.get('dispatch_metrics') or {}).get('inspected', 0)) or 0)}
• Eligible: {int(run_data.get('eligible', (run_data.get('dispatch_metrics') or {}).get('eligible', 0)) or 0)}
• Sent: {int(sent or 0)}
• Resend IDs: {_safe(resend_ids, 250)}

📋 **Queue Status**
• Total Records: {int(run_data.get('queue_total', run_data.get('research_queue_size', 0)) or 0)}
• Ready: {int(run_data.get('queue_ready', run_data.get('candidate_queue', 0)) or 0)}
• Pending: {int(run_data.get('queue_pending', run_data.get('pending_review_count', 0)) or 0)}

⚠️ **Top Rejections**
{_safe(top_rejections, 600)}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔗 Visit: {website}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""
    return report.strip()


def build_production_sales_cycle_report(event: Mapping[str, Any]) -> dict:
    """Preserve the Discord webhook payload contract with the plain-text report."""
    return {"content": build_production_report(dict(event)), "embeds": []}


def build_message(room: str, event: Mapping[str, Any]) -> dict:
    if room == ROOM_BOSS:
        return build_production_sales_cycle_report(event)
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
        if quote < MIN_QUOTE_USD:
            raise ValueError("deal lock requires a quote >= $1,000")
        # Deal lock is an ordinary operational alert, never a payment confirmation.
        return {"content": "", "embeds": [{"title": "Deal locked — payment pending", "color": 3447003, "fields": [{"name": "Lead", "value": _safe(event.get("lead", "Not provided"))}, {"name": "Scope", "value": _safe(event.get("scope", "Not provided"))}, {"name": "Agreed quote", "value": f"${quote:,.2f}"}, {"name": "Status", "value": "Awaiting verified payment"}, {"name": "Approval link", "value": _safe(event.get("approval_url", "Not available"), 900)}]}]}
    raise ValueError("unknown Discord room")


def build_verified_payment_message(
    raw_ipn_body: bytes,
    signature: str,
    ipn_secret: str,
    database_payment: Mapping[str, Any],
) -> dict:
    """Create the only @everyone alert: valid NOWPayments IPN + matching settled DB row."""
    import hashlib
    import hmac
    import json

    if not ipn_secret or len(ipn_secret.encode("utf-8")) < 24:
        raise ValueError("NOWPayments IPN secret is not configured securely")
    try:
        payload = json.loads(raw_ipn_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid NOWPayments IPN payload") from exc
    if not isinstance(payload, dict):
        raise ValueError("invalid NOWPayments IPN payload")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    expected = hmac.new(ipn_secret.encode("utf-8"), canonical, hashlib.sha512).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature.lower()):
        raise ValueError("NOWPayments IPN signature verification failed")
    txid = str(payload.get("payment_id") or payload.get("order_id") or "").strip()
    status = str(payload.get("payment_status") or "").lower()
    if not txid or status not in {"finished", "confirmed"}:
        raise ValueError("payment is not in a settled NOWPayments state")
    db_txid = str(database_payment.get("provider_payment_id") or database_payment.get("payment_id") or "").strip()
    db_status = str(database_payment.get("status") or "").upper()
    if db_status != "PAID_CONFIRMED" or not db_txid or not hmac.compare_digest(txid, db_txid):
        raise ValueError("matching PAID_CONFIRMED database record is required")
    amount = database_payment.get("amount_usd")
    try:
        amount_value = float(amount)
    except (TypeError, ValueError):
        raise ValueError("confirmed database payment amount is missing")
    if amount_value <= 0:
        raise ValueError("confirmed database payment amount is invalid")
    return {
        "content": "@everyone",
        "allowed_mentions": {"parse": ["everyone"]},
        "embeds": [{
            "title": "RED — VERIFIED PAYMENT CONFIRMED",
            "color": 15158332,
            "fields": [
                {"name": "Payment / TxID", "value": _safe(txid, 180)},
                {"name": "Confirmed amount (USD)", "value": f"${amount_value:,.2f}"},
                {"name": "Database status", "value": "PAID_CONFIRMED"},
            ],
        }],
    }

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
