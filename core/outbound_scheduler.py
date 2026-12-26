"""Scheduled autonomous discovery and outbound dispatcher; fail-closed by default."""
from __future__ import annotations
import os
import logging
import time
from urllib.request import Request, urlopen
from datetime import datetime,timezone
from typing import Any,Mapping
from urllib.parse import quote
MAX_PER_RUN=2
MAX_PER_24H=24
MIN_GAP_SECONDS=120
QUEUE_ENRICHMENT_BATCH_SIZE=20
logger = logging.getLogger(__name__)

def _research_queue_exact_count(db):
    """Ask PostgREST for an exact database count without fetching the table."""
    url = db.base + "prospect_research_queue?select=id"
    request = Request(url, headers={"apikey": db.key, "Authorization": "Bearer " + db.key,
        "Accept": "application/json", "Prefer": "count=exact", "Range": "0-0"}, method="GET")
    with urlopen(request, timeout=15) as response:
        content_range = response.headers.get("Content-Range", "")
    total = content_range.rsplit("/", 1)[-1]
    if not total.isdigit():
        raise RuntimeError("Research queue exact count unavailable; Content-Range missing")
    return int(total)

def _log_queue_diagnostics(db):
    """Log Queue A status and field completeness without exposing mailbox values."""
    from collections import Counter
    try:
        rows = db.request("prospect_research_queue", query="select=status&limit=1000")
        breakdown = Counter(str(row.get("status") or "UNKNOWN") for row in (rows or []))
        logger.info("[QUEUE BREAKDOWN] %s", dict(breakdown))
        queue_count = len(rows or [])
    except Exception as exc:
        logger.warning("[QUEUE BREAKDOWN] unavailable error=%s", type(exc).__name__)
        queue_count = 0
    try:
        samples = db.request("prospect_research_queue", query="select=*&limit=5")
        expected = ("email", "mx_verified", "outbound_approved", "legal_basis", "business_name", "domain")
        for row in samples or []:
            missing = [key for key in expected if not row.get(key)]
            logger.info("[QUEUE SAMPLE] id=%s status=%s missing_fields=%s",
                        row.get("id"), row.get("status"), missing)
    except Exception as exc:
        logger.warning("[QUEUE SAMPLE] unavailable error=%s", type(exc).__name__)
    return queue_count


def canonical_email(value:str)->str: return value.strip().lower()

def _delivery_status_label(rows: list[dict]) -> str:
    """Distinguish SMTP/provider acceptance from independently confirmed delivery."""
    if not rows:
        return "ACCEPTED_BY_PROVIDER_LEDGER_UNRECONCILED"
    ledger_status = str(rows[0].get("status") or "").upper()
    if ledger_status == "DELIVERED":
        return "DELIVERED"
    if ledger_status == "SENT":
        return "ACCEPTED_BY_PROVIDER"
    return ledger_status or "UNKNOWN"


def eligible_to_dispatch(email:str,*,suppression_rows:list[Mapping[str,Any]],recent_dispatches:list[Mapping[str,Any]],rate_limit_rows:list[Mapping[str,Any]],now:datetime|None=None,run_dispatch_count:int=0)->tuple[bool,str]:
    import hashlib
    from datetime import timedelta
    address=canonical_email(email)
    if not address or "@" not in address:return False,"invalid_email"
    digest=hashlib.sha256(address.encode()).hexdigest()
    if any(canonical_email(str(r.get("canonical_email","")))==address or r.get("email_hash")==digest for r in suppression_rows):return False,"suppressed"
    if rate_limit_rows:return False,"public_contact_rate_limited"
    if run_dispatch_count>=MAX_PER_RUN:return False,"per_run_cap"
    if run_dispatch_count<0:return False,"invalid_run_dispatch_count"
    current=now or datetime.now(timezone.utc); sent=[]
    for row in recent_dispatches:
        try: stamp=datetime.fromisoformat(str(row.get("sent_at")).replace("Z","+00:00"))
        except (TypeError,ValueError):return False,"invalid_dispatch_ledger_timestamp"
        if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
        if (current-stamp).total_seconds()<86400:sent.append(stamp)
    if len(sent)>=MAX_PER_24H:return False,"rolling_24h_cap"
    if sent and (current-max(sent)).total_seconds()<MIN_GAP_SECONDS:return False,"minimum_inter_email_gap"
    return True,"eligible"

def main()->int:
    gatekeeper_summary = {"evaluated": 0, "passed_li": 0, "passed_consent": 0, "passed_can_spam": 0, "passed_casl": 0, "rejected": 0, "mx_verified": 0, "suppressed": 0}
    dispatch_summary = {"inspected": 0, "eligible": 0, "sent": 0, "throttled": 0, "errors": 0, "resend_ids": []}
    telemetry_persisted = False
    queue_total = 0
    queue_eligible = 0
    if os.getenv("ENABLE_AUTONOMOUS_OUTREACH","false").lower()!="true":
        print("SAFE_SKIP: ENABLE_AUTONOMOUS_OUTREACH is false; no discovery or outbound mail attempted.")
        logger.info("[GATEKEEPER] evaluated=0 passed_li=0 passed_consent=0 rejected=0 mx_verified=0 suppressed=0")
        logger.info("[DISPATCH] inspected=0 eligible=0 sent=0 throttled=0 errors=0 resend_ids=[]")
        logger.info("[TELEMETRY] persisted=False queue_total=0 queue_eligible=0")
        return 0
    try:
        from core.outbound_dispatcher import SupabaseREST,load_candidates,dispatch_batch
        from core.hunter_discovery import HunterDiscoveryEngine
        db=SupabaseREST(os.getenv("SUPABASE_URL",""),os.getenv("SUPABASE_SERVICE_ROLE_KEY",""))
        try:
            db.request("prospect_research_queue", query="select=id&limit=1")
        except Exception as schema_exc:
            raise RuntimeError("PRODUCTION_SCHEMA_MISSING: public.prospect_research_queue is unavailable; apply migration 202612220003_prospect_research_queue.sql before running business research.") from schema_exc
        from core.gmail_inbox_reader import process_gmail_inbox
        inbox_result = process_gmail_inbox(db=db, env=os.environ)
        logger.info("[GMAIL INBOX] status=%s unseen=%s latest_checked=%s latest_fetched=%s replies_processed=%s payment_intents=%s delivered_dsns=%s bounce_dsns=%s ignored=%s",
                    inbox_result.get("status"), inbox_result.get("unseen"),
                    inbox_result.get("latest_messages_checked"), inbox_result.get("latest_messages_fetched"),
                    inbox_result.get("replies_processed"), inbox_result.get("payment_intents"),
                    inbox_result.get("delivered_dsns"), inbox_result.get("bounce_dsns"),
                    inbox_result.get("ignored"))
        queue_total = _log_queue_diagnostics(db)
        from core.cmd67_pipeline import process_researched_queue
        lifecycle = process_researched_queue(db, os.environ, limit=QUEUE_ENRICHMENT_BATCH_SIZE)
        logger.info("[QUEUE LIFECYCLE RESULT] %s", lifecycle)
        queue_total = _log_queue_diagnostics(db)
        queue_diagnostics = {}
        leads=load_candidates(db, discover=False, diagnostics=queue_diagnostics)
        queue_eligible = len(leads)
        gatekeeper_summary["evaluated"] = int(queue_diagnostics.get("rows_seen") or 0)
        gatekeeper_summary["rejected"] = int(queue_diagnostics.get("permission_rejected") or 0) + int(queue_diagnostics.get("missing_copy_or_approval") or 0)
        gatekeeper_summary["mx_verified"] = len(leads)
        discovery={
            "reason": "QUEUE_SUFFICIENT",
            "discovered": len(leads),
            "staged": 0,
            "rejected": 0,
            "mx_verified": len(leads),
            "staged_leads": list(queue_diagnostics.get("eligible_leads") or []),
            "rejected_leads": [],
            "crawler_pages": 0,
            "websites_crawled": 0,
            "crawler_evidence_count": 0,
            "contacts_extracted": 0,
        }
        if len(leads)<10:
            hunter = HunterDiscoveryEngine(db=db)
            from core.cmd67_weighting import install_us_uk_priority
            install_us_uk_priority(hunter)
            target_count = min(20, max(0, 10-len(leads)))
            logger.info("[HUNTER] discovery: started target=%s initial_candidates=%s", target_count, len(leads))
            hunter_started = time.monotonic()
            try:
                discovery=hunter.discover_and_stage_candidates(target_count=target_count)
                logger.info("[HUNTER] discovery: completed discovered=%s staged=%s rejected=%s time=%.2fs", discovery.get("discovered", 0), discovery.get("staged", 0), discovery.get("rejected", 0), time.monotonic()-hunter_started)
            except Exception as hunter_exc:
                logger.exception("[HUNTER] discovery: failed error=%s: %s", type(hunter_exc).__name__, str(hunter_exc)[:1000])
                raise
            queue_total = _log_queue_diagnostics(db)
            queue_diagnostics = {}
            leads=load_candidates(db, discover=False, diagnostics=queue_diagnostics)
            queue_eligible = len(leads)
            gatekeeper_summary["evaluated"] += int(queue_diagnostics.get("rows_seen") or 0)
            gatekeeper_summary["rejected"] += int(queue_diagnostics.get("permission_rejected") or 0) + int(queue_diagnostics.get("missing_copy_or_approval") or 0)
            gatekeeper_summary["mx_verified"] = len(leads)
        pre_rejections = {}
        for item in queue_diagnostics.get("reasons", []):
            reason = str(item.get("reason") or "")
            key = "missing_subject" if "subject" in reason.lower() else ("missing_body" if "body" in reason.lower() else ("duplicate_in_ledger" if reason == "duplicate_in_ledger" else "missing_permission"))
            pre_rejections[key] = pre_rejections.get(key, 0) + 1
        result=dispatch_batch(leads[:20],db=db,staged_this_run=int(discovery.get("staged") or len(leads)),pre_inspected=int(queue_diagnostics.get("rows_seen") or len(leads)),pre_rejection_reasons=pre_rejections)
        result["inbound_replies_handled"] = int(inbox_result.get("replies_processed", 0) or 0)
        result["payment_intents"] = int(inbox_result.get("payment_intents", 0) or 0)
        result["replies_received"] = int(inbox_result.get("replies_processed", 0) or 0)
        result["gmail_inbox_status"] = str(inbox_result.get("status") or "UNKNOWN")
        result["gmail_unseen_count"] = int(inbox_result.get("unseen", 0) or 0)
        result["gmail_latest_messages_fetched"] = int(inbox_result.get("latest_messages_fetched", 0) or 0)
        resend_failures = db.request(
            "outbound_delivery_ledger",
            query="select=failure_type&provider=eq.resend&status=in.(FAILED,HARD_BOUNCED,SOFT_BOUNCED)&limit=1000",
        )
        from collections import Counter
        result["resend_failure_audit"] = dict(Counter(
            str(item.get("failure_type") or "unclassified") for item in (resend_failures or [])
        ))
        delivery_statuses = []
        for message_id in result.get("resend_message_ids", []):
            rows = db.request(
                "outbound_delivery_ledger",
                query="select=provider_message_id,status&provider_message_id=eq." + quote(str(message_id), safe="") + "&limit=1",
            )
            delivery_statuses.append({
                "message_id": message_id,
                "status": _delivery_status_label(rows),
            })
        result["delivery_statuses"] = delivery_statuses
        result["accepted_count"] = sum(1 for item in delivery_statuses if item["status"] == "ACCEPTED_BY_PROVIDER")
        result["delivered_count"] = sum(1 for item in delivery_statuses if item["status"] == "DELIVERED") + int(inbox_result.get("delivered_dsns", 0) or 0)
        result["bounced_count"] = sum(1 for item in delivery_statuses if item["status"] in {"HARD_BOUNCED", "SOFT_BOUNCED", "COMPLAINED"}) + int(inbox_result.get("bounce_dsns", 0) or 0)
        dispatch_summary = {
            "inspected": int(result.get("inspected") or queue_diagnostics.get("rows_seen") or len(leads)),
            "eligible": int(result.get("eligible") or 0),
            "sent": int(result.get("sent") or 0),
            "throttled": sum(1 for item in result.get("errors", []) if item in {"MINIMUM_GAP", "ROLLING_24H_CAP"}),
            "errors": len(result.get("errors", [])) + (1 if result.get("reason") else 0),
            "resend_ids": list(result.get("resend_message_ids") or []),
        }
        telemetry_persisted = bool(result.get("telemetry_persisted"))
        staged_leads = list(discovery.get("staged_leads") or [])
        if staged_leads:
            basis_counts = {"legitimate_interest": 0, "consent": 0, "can_spam_compliant": 0, "implied_consent_casl": 0}
            for staged_lead in staged_leads:
                legal_basis = str(staged_lead.get("legal_basis") or staged_lead.get("lawful_basis") or "").strip().lower()
                if legal_basis.startswith("legitimate_interest"):
                    basis_counts["legitimate_interest"] += 1
                elif legal_basis == "consent":
                    basis_counts["consent"] += 1
                elif legal_basis == "can_spam_compliant":
                    basis_counts["can_spam_compliant"] += 1
                elif legal_basis == "implied_consent_casl":
                    basis_counts["implied_consent_casl"] += 1
                else:
                    logger.warning("[GATEKEEPER] staged lead=%s legal_basis field missing or unknown: %r", staged_lead.get("email") or staged_lead.get("lead_id") or "UNKNOWN", legal_basis)
            gatekeeper_summary["passed_li"] = basis_counts["legitimate_interest"]
            gatekeeper_summary["passed_consent"] = basis_counts["consent"]
            gatekeeper_summary["passed_can_spam"] = basis_counts["can_spam_compliant"]
            gatekeeper_summary["passed_casl"] = basis_counts["implied_consent_casl"]
        else:
            gatekeeper_summary["passed_li"] = int(discovery.get("passed_legitimate_interest") or 0)
            gatekeeper_summary["passed_consent"] = int(discovery.get("passed_consent") or 0)
        discovery["passed_legitimate_interest"] = gatekeeper_summary["passed_li"]
        discovery["passed_consent"] = gatekeeper_summary["passed_consent"]
        discovery["passed_can_spam"] = gatekeeper_summary["passed_can_spam"]
        discovery["passed_casl"] = gatekeeper_summary["passed_casl"]
        logger.info("[TELEMETRY CHECK] staged=%s passed_li=%s passed_consent=%s passed_can_spam=%s passed_casl=%s mismatch=%s",
                    len(staged_leads), gatekeeper_summary["passed_li"], gatekeeper_summary["passed_consent"],
                    gatekeeper_summary["passed_can_spam"], gatekeeper_summary["passed_casl"],
                    len(staged_leads) != (gatekeeper_summary["passed_li"] + gatekeeper_summary["passed_consent"] + gatekeeper_summary["passed_can_spam"] + gatekeeper_summary["passed_casl"]))
        if staged_leads:
            logger.info("[STAGED LEAD FIELDS] %s", dict(staged_leads[0]))
        gatekeeper_summary["suppressed"] = int((discovery.get("rejection_breakdown") or {}).get("SUPPRESSED") or 0)
        gatekeeper_summary["rejected"] += int(discovery.get("rejected") or 0)
        gatekeeper_summary["mx_verified"] = max(gatekeeper_summary["mx_verified"], int(discovery.get("mx_verified") or 0))
        research_queue_size = _research_queue_exact_count(db)
        queue_total = research_queue_size
        logger.info("[RESEARCH QUEUE] actual SQL COUNT=%s", research_queue_size)
        pending_review_count = len(db.request("prospect_research_queue", query="select=id&status=eq.RESEARCHED&limit=1000"))
        import json
        print(json.dumps({"discovery":discovery,"dispatch":result,"candidate_queue":len(leads),"queue_diagnostics":queue_diagnostics,"research_queue_size":research_queue_size,"pending_review_count":pending_review_count},sort_keys=True))
        return 0
    except Exception as exc:
        # Exception messages are bounded; configured credentials are never interpolated here.
        print(f"[SCHEDULER ERROR] {type(exc).__name__}: {str(exc)[:1500]}")
        return 1
    finally:
        logger.info("[GATEKEEPER] evaluated=%s passed_li=%s passed_consent=%s passed_can_spam=%s passed_casl=%s rejected=%s mx_verified=%s suppressed=%s",
                    gatekeeper_summary["evaluated"], gatekeeper_summary["passed_li"],
                    gatekeeper_summary["passed_consent"], gatekeeper_summary["passed_can_spam"], gatekeeper_summary["passed_casl"], gatekeeper_summary["rejected"],
                    gatekeeper_summary["mx_verified"], gatekeeper_summary["suppressed"])
        logger.info("[DISPATCH] inspected=%s eligible=%s sent=%s throttled=%s errors=%s resend_ids=%s",
                    dispatch_summary["inspected"], dispatch_summary["eligible"], dispatch_summary["sent"],
                    dispatch_summary["throttled"], dispatch_summary["errors"], dispatch_summary["resend_ids"])
        logger.info("[TELEMETRY] persisted=%s queue_total=%s queue_eligible=%s",
                    telemetry_persisted, queue_total, queue_eligible)

if __name__=="__main__":raise SystemExit(main())
