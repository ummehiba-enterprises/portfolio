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

def build_production_sales_cycle_report(event: Mapping[str, Any]) -> dict:
    """Build structured sales-cycle reporting; missing evidence stays UNKNOWN."""
    status = str(event.get("status") or "PARTIAL").upper()
    color = 0x2ECC71 if status in {"SUCCESS", "OK"} else 0x3498DB
    payment_events = event.get("payment_events") or []
    revenue = settled_revenue(payment_events)
    paid = [e for e in payment_events if e.get("status") == "PAID_CONFIRMED"]
    txids = [str(e.get("provider_payment_id") or e.get("payment_id") or e.get("txid") or "") for e in paid]
    txids = [x for x in txids if x]
    agents = event.get("agent_health") or event.get("agents") or {}
    stages = event.get("pipeline_stages") or event.get("stages") or {}
    fields = [
        {"name": "Pipeline health", "value": pipeline_health(stages, agents), "inline": True},
        {"name": "Settled revenue (USD)", "value": str(revenue), "inline": True},
        {"name": "🏹 Hunter Discovery", "value": "Discovered: {0}\nRejected: {1}\nSources: {2}".format(int(event.get("discovered", 0) or 0), int(event.get("rejected", 0) or 0), _safe(event.get("source_summary", "Not reported"))), "inline": True},
        {"name": "⚖️ Lawful Basis", "value": "Legitimate interest passed: {0}\nConsent passed: {1}\\nCAN-SPAM compliant: {2}".format(int(event.get("passed_legitimate_interest", 0) or 0), int(event.get("passed_consent", 0) or 0), int(event.get("passed_can_spam", 0) or 0)), "inline": True},
        {"name": "Rejection breakdown", "value": _safe(", ".join(f"{_safe(k, 80)}: {int(v)}" for k, v in sorted((event.get("rejection_breakdown") or {}).items(), key=lambda item: (-int(item[1]), str(item[0])))[:8]) or "None", 1000), "inline": False},
        {"name": "🛡️ Scraper Gate", "value": "DNS MX verified: {0}\nSuppressed: {1}\nDuplicates dropped: {2}\nJunk domains filtered: {3}".format(int(event.get("mx_verified", event.get("staged", 0)) or 0), int(event.get("suppressed", 0) or 0), int(event.get("duplicates_dropped", 0) or 0), int(event.get("junk_domains_filtered", 0) or 0)), "inline": True},
        {"name": "📊 Strategist & Pricing", "value": "Staged: {0}\nAssigned tiers: {1}\nFloor: $1,000+".format(int(event.get("staged", 0) or 0), _safe(event.get("assigned_tiers", "Custom / Enterprise"))), "inline": True},
        {"name": "✍️ Copywriter & Dispatch", "value": "Cold sent: {0}\nReplies sent: {1}\nThrottle: 120s\nStatus: {2}".format(int(event.get("cold_sent", 0) or 0), int(event.get("replies_sent", 0) or 0), _safe(status)), "inline": True},
        {"name": "🤝 Closer & Negotiation", "value": "Inbound replies handled: {0}\nPayment intents: {1}".format(int(event.get("inbound_replies_handled", 0) or 0), int(event.get("payment_intents", 0) or 0)), "inline": True},
        {"name": "💰 Settled Revenue", "value": "Verified paid revenue: " + "$" + format(revenue, ",.2f") + "\nVerified TxID: " + _safe(", ".join(txids) if txids else "None"), "inline": True},
    ]
    agent_names = ("Scout", "Crawler", "Gatekeeper", "Strategist", "Copywriter", "Sentinel", "Closer", "Settlement", "Booster", "Catalyst")
    safe_agents = {name: ("OK" if str(agents.get(name, "STANDBY")).upper() == "HEALTHY" else str(agents.get(name, "STANDBY")).upper() if str(agents.get(name, "STANDBY")).upper() in {"OK", "ACTIVE", "STANDBY"} else "DEGRADED") for name in agent_names}
    # Per-lead fields use Discord markdown links so the website/source open on click.
    staged_leads = list(event.get("staged_leads") or [])
    rejected_leads = list(event.get("rejected_leads") or [])
    for index, lead in enumerate(staged_leads[:10], 1):
        website = str(lead.get("website") or "").strip()
        source_url = str(lead.get("source_url") or "").strip()
        website_value = f"[{_safe(website, 180)}]({website})" if website.startswith(("https://", "http://")) else "Not available"
        source_value = f"[Open source]({source_url})" if source_url.startswith(("https://", "http://")) else "Not available"
        email = str(lead.get("email") or "Not available").replace("\n", "")[:180]
        value = (
            f"🏢 Business: {_safe(lead.get('business'), 160)}\n"
            f"🌐 Website: {website_value}\n"
            f"📧 Email: {email}\n"
            f"📍 Jurisdiction: {_safe(lead.get('jurisdiction'), 100)}\n"
            f"⚖️ Legal Basis: {_safe(lead.get('legal_basis'), 100)}\n"
            f"💰 Tier: {_safe(lead.get('tier'), 140)}\n"
            f"📎 Source: {source_value}"
        )
        fields.append({"name": f"🟢 STAGED LEAD #{index}", "value": value[:1024], "inline": False})
    rejected_lines = []
    for lead in rejected_leads[:10]:
        website = str(lead.get("website") or "").strip()
        website_value = f"[{_safe(website, 120)}]({website})" if website.startswith(("https://", "http://")) else "No website"
        rejected_lines.append(
            f"• {_safe(lead.get('business'), 90)} | {website_value} | {_safe(lead.get('reason'), 100)}"
        )
    fields.append({
        "name": "🔴 REJECTED LEADS (first 10)",
        "value": ("\n".join(rejected_lines) or "None")[:1024],
        "inline": False,
    })
    queue_diagnostics = event.get("queue_diagnostics") or {}
    evidence_count = sum(1 for lead in staged_leads if lead.get("crawler_evidence_captured"))
    fields.append({
        "name": "📊 RESEARCH QUEUE",
        "value": (
            f"Total records: {int(event.get('research_queue_size', 0) or 0)}\n"
            f"Websites crawled: {int(event.get('websites_crawled', 0) or 0)}\n"
            f"Crawler pages: {int(event.get('crawler_pages', 0) or 0)}\n"
            f"Contacts extracted: {int(event.get('contacts_extracted', 0) or 0)}\n"
            f"Evidence captured: {int(event.get('crawler_evidence_count', evidence_count) or 0)}\n"
            f"Dispatch candidates: {int(event.get('candidate_queue', 0) or 0)}\n"
            f"Pending review: {int(event.get('pending_review_count', 0) or 0)}"
        ),
        "inline": False,
    })
    dispatch_errors = list(event.get("dispatch_errors") or [])
    dispatch_reason = str(event.get("dispatch_reason") or "")
    fields.append({
        "name": "🚦 Dispatch diagnostics",
        "value": f"Reason: {_safe(dispatch_reason or 'Not reported', 200)}\nQueue eligible: {int((event.get('queue_diagnostics') or {}).get('eligible', 0) or 0)}\nErrors: {_safe(', '.join(dispatch_errors) or 'None', 700)}\nResend IDs: {_safe(', '.join(event.get('resend_message_ids') or []) or 'None', 300)}\nDelivery: {_safe(', '.join(str(item.get('message_id')) + '=' + str(item.get('status')) for item in (event.get('delivery_statuses') or [])) or 'Awaiting provider webhook', 300)}",
        "inline": False,
    })
    fields.append({"name": "10-Agent Health", "value": " | ".join(name + ": " + safe_agents[name] for name in agent_names), "inline": False})
    stage_lines = ["Stage {0:02d}: {1}".format(i, _safe(stages.get("stage_" + str(i), "UNKNOWN"), 80)) for i in range(1, 14)]
    fields.append({"name": "13-Stage Pipeline", "value": "\n".join(stage_lines), "inline": False})
    return {"content": "", "embeds": [{"title": "📊 [PRODUCTION SALES CYCLE REPORT]", "color": color,
        "description": "Run: {0} | Overall: {1}".format(_safe(event.get("run_id", "unknown")), _safe(status)), "fields": fields}]}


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
