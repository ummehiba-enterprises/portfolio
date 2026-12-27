"""Scheduled sales runner with durable end-of-run telemetry and signal guards."""
from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from io import StringIO
import json
import logging
import os
from pathlib import Path
import signal
import sys
import time
import uuid
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.outbound_dispatcher import SupabaseREST


class EngineInterrupted(BaseException):
    """Raised by a signal handler so Python unwinds through the telemetry finally block."""


def _discord_telemetry(payload: dict, env: dict) -> bool:
    webhook = env.get("DISCORD_BOSS_WEBHOOK_URL") or env.get("DISCORD_BOSS_WEBHOOK")
    if not webhook:
        return False
    from core.discord_notifier import build_production_sales_cycle_report
    body = build_production_sales_cycle_report(payload)
    request = Request(webhook, data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json",
                               "User-Agent": "Ummehiba-Sales-Telemetry/1.0"},
                      method="POST")
    try:
        with urlopen(request, timeout=5) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


def _persist_telemetry(db, payload: dict) -> bool:
    """Reconcile send, delivery and bounce counters from the authoritative ledger."""
    from urllib.parse import quote
    run_id = str(payload["run_id"])
    ledger_rows = db.request(
        "outbound_delivery_ledger",
        query="select=status&run_id=eq." + quote(run_id, safe="") + "&limit=1000",
    )
    statuses = [str(item.get("status") or "").upper() for item in (ledger_rows or [])]
    payload["accepted_count"] = sum(1 for status in statuses if status in {"SENT", "DELIVERED"})
    payload["delivered_count"] = sum(1 for status in statuses if status == "DELIVERED")
    payload["bounces"] = sum(1 for status in statuses if status in {"HARD_BOUNCED", "SOFT_BOUNCED", "COMPLAINED"})
    payload["ledger_rows_reconciled"] = len(statuses)
    row = {
        "run_id": payload["run_id"],
        "discovered_count": payload["discovered"],
        "verified_ready_count": payload["staged"],
        "qualified_count": int(payload.get("eligible", 0) or 0),
        "held_count": payload["rejected"],
        "rejected_count": payload["rejected"],
        "mx_verified_count": payload["mx_verified"],
        "emails_sent_count": payload["accepted_count"],
        "bounces_count": int(payload.get("bounces", 0) or 0),
        "emails_accepted_count": int(payload.get("accepted_count", 0) or 0),
        "emails_delivered_count": int(payload.get("delivered_count", 0) or 0),
        "emails_bounced_count": int(payload.get("bounces", 0) or 0),
        "replies_received_count": int(payload.get("replies_received", 0) or 0),
        "gmail_inbox_status": str(payload.get("gmail_inbox_status") or "UNKNOWN").upper(),
        "duration_ms": int(payload.get("duration_ms", 0) or 0),
        "discovered": payload["discovered"],
        "rejected": payload["rejected"],
        "staged": payload["staged"],
        "cold_sent": payload["cold_sent"],
        "replies_sent": payload["replies_sent"],
        "status": payload["status"],
        "telemetry_payload": payload,
    }
    try:
        db.request("sales_engine_runs", method="POST", query="on_conflict=run_id", body=row,
                   prefer="resolution=merge-duplicates,return=representation")
        return True
    except Exception:
        # One bounded retry covers transient REST transport failures.
        try:
            time.sleep(0.25)
            db.request("sales_engine_runs", method="POST", query="on_conflict=run_id", body=row,
                       prefer="resolution=merge-duplicates,return=representation")
            return True
        except Exception:
            return False


def _counts_from_output(output: str) -> dict:
    for line in reversed(output.splitlines()):
        try:
            data = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        discovery = data.get("discovery") or {}
        dispatch = data.get("dispatch") or data
        queue_diagnostics = dict(data.get("queue_diagnostics") or {})
        discovery_staged_leads = list(discovery.get("staged_leads") or [])
        staged_leads = list(discovery_staged_leads)
        known_ids = {str(item.get("lead_id")) for item in staged_leads if item.get("lead_id")}
        staged_leads.extend(
            item for item in (queue_diagnostics.get("eligible_leads") or [])
            if item.get("lead_id") and str(item.get("lead_id")) not in known_ids
        )
        actual_staged_count = len(discovery_staged_leads) if discovery_staged_leads else int(discovery.get("staged", 0) or 0)
        rejected_leads = list(discovery.get("rejected_leads") or [])
        rejected_leads.extend(queue_diagnostics.get("reasons") or [])
        return {
            "discovered": int(discovery.get("discovered", 0) or 0),
            "rejected": int(discovery.get("rejected", 0) or 0),
            "staged": actual_staged_count,
            "passed_legitimate_interest": (sum(1 for lead in staged_leads if str(lead.get("legal_basis") or lead.get("lawful_basis") or "").lower().startswith("legitimate_interest")) if staged_leads else int(discovery.get("passed_legitimate_interest", 0) or 0)),
            "passed_consent": (sum(1 for lead in staged_leads if str(lead.get("legal_basis") or lead.get("lawful_basis") or "").lower() == "consent") if staged_leads else int(discovery.get("passed_consent", 0) or 0)),
            "passed_can_spam": sum(1 for lead in staged_leads if str(lead.get("legal_basis") or lead.get("lawful_basis") or "").lower() == "can_spam_compliant"),
            "passed_casl": int(discovery.get("passed_casl", 0) or 0),
            "rejection_breakdown": dict(discovery.get("rejection_breakdown") or {}),
            "junk_domains_filtered": int(discovery.get("junk_domains_filtered", 0) or 0),
            "cold_sent": int(dispatch.get("cold_sent", 0) or 0),
            "replies_sent": int(dispatch.get("replies_sent", 0) or 0),
            "inspected": int(dispatch.get("inspected", 0) or 0),
            "eligible": int(dispatch.get("eligible", 0) or 0),
            "mx_verified": int(discovery.get("mx_verified", discovery.get("staged", 0)) or 0),
            "suppressed": int(discovery.get("suppressed", 0) or 0),
            "duplicates_dropped": int(discovery.get("duplicates_dropped", 0) or 0),
            "source_summary": str(discovery.get("source_summary") or discovery.get("sources") or "Not reported"),
            "inbound_replies_handled": int(dispatch.get("inbound_replies_handled", 0) or 0),
            "payment_intents": int(dispatch.get("payment_intents", 0) or 0),
            "crawler_pages": int(discovery.get("crawler_pages", 0) or 0),
            "websites_crawled": int(discovery.get("websites_crawled", 0) or 0),
            "crawler_evidence_count": int(discovery.get("crawler_evidence_count", 0) or 0),
            "pending_review_count": int(data.get("pending_review_count", 0) or 0),
            "contacts_extracted": int(discovery.get("contacts_extracted", 0) or 0),
            "payment_ipn_verified": int(dispatch.get("payment_ipn_verified", 0) or 0),
            "catalyst_activated": bool((discovery.get("catalyst") or {}).get("activated")),
            "booster_status": str(dispatch.get("booster_status") or "STANDBY"),
            "staged_leads": staged_leads,
            "rejected_leads": rejected_leads,
            "queue_diagnostics": queue_diagnostics,
            "candidate_queue": int(data.get("candidate_queue", 0) or 0),
            "research_queue_size": int(data.get("research_queue_size", 0) or 0),
            "dispatch_errors": list(dispatch.get("errors") or []),
            "dispatch_reason": str(dispatch.get("reason") or ""),
            "resend_message_ids": list(dispatch.get("resend_message_ids") or []),
            "delivery_statuses": list(dispatch.get("delivery_statuses") or []),
            "accepted_count": int(dispatch.get("accepted_count", 0) or 0),
            "delivered_count": int(dispatch.get("delivered_count", 0) or 0),
            "bounces": int(dispatch.get("bounced_count", 0) or 0),
            "replies_received": int(dispatch.get("replies_received", dispatch.get("inbound_replies_handled", 0)) or 0),
            "gmail_inbox_status": str(dispatch.get("gmail_inbox_status") or "UNKNOWN"),
            "resend_failure_audit": dict(dispatch.get("resend_failure_audit") or {}),
            "partial": (discovery.get("reason") not in (None, "TARGET_REACHED", "QUEUE_SUFFICIENT")
                        or bool(dispatch.get("errors")) or int(dispatch.get("skipped", 0) or 0) > 0),
        }
    return {"discovered": 0, "rejected": 0, "staged": 0,
            "passed_legitimate_interest": 0, "passed_consent": 0, "rejection_breakdown": {},
            "cold_sent": 0, "replies_sent": 0, "accepted_count": 0, "delivered_count": 0, "replies_received": 0, "gmail_inbox_status": "UNKNOWN", "mx_verified": 0, "suppressed": 0, "bounces": 0,
            "duplicates_dropped": 0, "source_summary": "Not reported",
            "passed_legitimate_interest": 0, "passed_consent": 0, "rejection_breakdown": {},
            "inbound_replies_handled": 0, "payment_intents": 0, "crawler_pages": 0, "websites_crawled": 0, "crawler_evidence_count": 0, "pending_review_count": 0, "contacts_extracted": 0, "payment_ipn_verified": 0, "catalyst_activated": False, "booster_status": "STANDBY", "staged_leads": [], "rejected_leads": [], "queue_diagnostics": {}, "candidate_queue": 0, "research_queue_size": 0, "dispatch_errors": [], "dispatch_reason": "", "resend_message_ids": [], "delivery_statuses": [], "partial": True}



def _build_agent_stage_telemetry(counts: dict) -> tuple[dict, dict]:
    """Report the eight distinct agents from observed run evidence only."""
    discovered = int(counts.get("discovered", 0) or 0)
    staged = int(counts.get("staged", 0) or 0)
    mx_verified = int(counts.get("mx_verified", 0) or 0)
    sent = int(counts.get("cold_sent", 0) or 0) + int(counts.get("replies_sent", 0) or 0)
    inbound = int(counts.get("inbound_replies_handled", 0) or 0)
    payment_intents = int(counts.get("payment_intents", 0) or 0)
    gmail_inbox_status = str(counts.get("gmail_inbox_status", "NOT_CONFIGURED")).upper()
    closer_connected = gmail_inbox_status == "CONNECTED"
    ipn_verified = int(counts.get("payment_ipn_verified", 0) or 0)
    crawled = int(counts.get("crawler_pages", 0) or 0) or int(counts.get("contacts_extracted", 0) or 0)
    agents = {
        "Scout": "OK" if discovered > 0 else "DEGRADED",
        "Crawler": "OK" if crawled > 0 or mx_verified > 0 else ("ACTIVE" if discovered > 0 else "STANDBY"),
        "Gatekeeper": "OK" if mx_verified > 0 else ("DEGRADED" if discovered > 0 else "STANDBY"),
        "Strategist": "OK" if staged > 0 else ("ACTIVE" if mx_verified > 0 else "STANDBY"),
        "Copywriter": "OK" if staged > 0 or sent > 0 else "STANDBY",
        "Sentinel": "OK" if sent > 0 else ("ACTIVE" if staged > 0 else "STANDBY"),
        "Closer": "OK" if inbound > 0 or payment_intents > 0 or closer_connected else ("DEGRADED" if gmail_inbox_status in {"ERROR", "AUTH_FAILED", "INBOX_UNAVAILABLE", "SEARCH_FAILED"} else "STANDBY"),
        "Settlement": "OK" if ipn_verified > 0 else "STANDBY",
        "Booster": ("OK" if str(counts.get("booster_status", "STANDBY")).upper() in {"GMAIL_SMTP_PRIMARY", "SMTP_FAILOVER"} and sent > 0 else "ACTIVE" if str(counts.get("booster_status", "STANDBY")).upper() in {"GMAIL_SMTP_PRIMARY", "SMTP_FAILOVER"} else str(counts.get("booster_status", "STANDBY")).upper()) if str(counts.get("booster_status", "STANDBY")).upper() in {"OK", "ACTIVE", "STANDBY", "GMAIL_SMTP_PRIMARY", "SMTP_FAILOVER"} else "DEGRADED",
        "Catalyst": "OK" if bool(counts.get("catalyst_activated")) and staged > 0 else ("ACTIVE" if bool(counts.get("catalyst_activated")) else "STANDBY"),
    }
    stages = {
        "stage_1": "COMPLETED" if discovered > 0 else "ACTIVE",
        "stage_2": "COMPLETED" if crawled > 0 or discovered > 0 else "STANDBY",
        "stage_3": "COMPLETED" if mx_verified > 0 else ("ACTIVE" if discovered > 0 else "STANDBY"),
        "stage_4": "COMPLETED" if staged > 0 else "STANDBY",
        "stage_5": "COMPLETED" if staged > 0 else "STANDBY",
        "stage_6": "COMPLETED" if staged > 0 else "STANDBY",
        "stage_7": "COMPLETED" if sent > 0 else "STANDBY",
        "stage_8": "COMPLETED" if sent > 0 else "STANDBY",
        "stage_9": "COMPLETED" if closer_connected or inbound > 0 else ("ACTIVE" if gmail_inbox_status in {"ERROR", "AUTH_FAILED", "INBOX_UNAVAILABLE", "SEARCH_FAILED"} else "STANDBY"),
        "stage_10": "COMPLETED" if inbound > 0 else "STANDBY",
        "stage_11": "COMPLETED" if payment_intents > 0 else "STANDBY",
        "stage_12": "COMPLETED" if ipn_verified > 0 else "STANDBY",
        "stage_13": "COMPLETED" if ipn_verified > 0 else "STANDBY",
    }
    return agents, stages

def run() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    env = os.environ
    run_id = str(env.get("GITHUB_RUN_ID") or uuid.uuid4())
    started = datetime.now(timezone.utc)
    started_mono = time.monotonic()
    db = None
    status = "FAILED"
    exit_code = 1
    captured = StringIO()
    captured_err = StringIO()
    counts = {"discovered": 0, "rejected": 0, "staged": 0,
              "cold_sent": 0, "replies_sent": 0, "mx_verified": 0, "suppressed": 0,
              "duplicates_dropped": 0, "source_summary": "Not reported",
              "inbound_replies_handled": 0, "payment_intents": 0}
    previous_handlers = {}

    def on_signal(signum, _frame):
        nonlocal status
        status = "TIMEOUT" if signum == getattr(signal, "SIGTERM", -1) else "FAILED"
        raise EngineInterrupted(f"received signal {signum}")

    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                previous_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, on_signal)
            except (ValueError, OSError):
                pass

    try:
        db = SupabaseREST(env.get("SUPABASE_URL", ""),
                          env.get("SUPABASE_SERVICE_ROLE_KEY", ""))
        from core.outbound_scheduler import main as scheduler_main
        with redirect_stdout(captured), redirect_stderr(captured_err):
            exit_code = int(scheduler_main() or 0)
        scheduler_output = captured.getvalue()
        scheduler_errors = captured_err.getvalue()
        if scheduler_output:
            print(scheduler_output, end="" if scheduler_output.endswith("\n") else "\n")
        if scheduler_errors:
            print(scheduler_errors, file=sys.stderr, end="" if scheduler_errors.endswith("\\n") else "\\n")
        if exit_code != 0:
            print(f"[SCHEDULER ERROR] SchedulerExit: scheduler returned exit code {exit_code}", file=sys.stderr)
        counts.update(_counts_from_output(scheduler_output))
        status = "FAILED" if exit_code else ("PARTIAL" if counts["partial"] else "SUCCESS")
    except EngineInterrupted:
        exit_code = 124 if status == "TIMEOUT" else 130
    except BaseException as exc:
        # Reveal the exception while redacting configured secrets before Actions logging.
        message = str(exc)
        for secret_name in ("SUPABASE_SERVICE_ROLE_KEY", "RESEND_API_KEY", "SERPAPI_API_KEY", "NOWPAYMENTS_API_KEY", "NOWPAYMENTS_IPN_SECRET", "DEAL_APPROVAL_HMAC_SECRET", "DISCORD_BOSS_WEBHOOK_URL", "DISCORD_DEAL_WEBHOOK_URL"):
            secret = env.get(secret_name, "")
            if secret:
                message = message.replace(secret, "[REDACTED]")
        print(f"[SCHEDULER ERROR] {type(exc).__name__}: {message[:1500]}", file=sys.stderr)
        status = "FAILED"
        exit_code = 1
    finally:
        payload = {
            "run_id": run_id,
            "started_at": started.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": int((time.monotonic() - started_mono) * 1000),
            **counts,
            "status": status,
        }
        agent_health, pipeline_stages = _build_agent_stage_telemetry(counts)
        # Keep explicit names requested by operations and aliases consumed by the embed.
        payload["agent_health"] = agent_health
        payload["pipeline_stages"] = pipeline_stages
        payload["agents"] = agent_health
        payload["stages"] = pipeline_stages
        persisted = _persist_telemetry(db, payload) if db is not None else False
        payload["telemetry_persisted"] = persisted
        discord_sent = _discord_telemetry(payload, env)
        payload["discord_telemetry_sent"] = discord_sent
        print(json.dumps(payload, sort_keys=True))
        for sig, handler in previous_handlers.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(run())
