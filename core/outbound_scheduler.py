"""Scheduled autonomous discovery and outbound dispatcher; fail-closed by default."""
from __future__ import annotations
import os
from datetime import datetime,timezone
from typing import Any,Mapping
from urllib.parse import quote
MAX_PER_RUN=2
MAX_PER_24H=24
MIN_GAP_SECONDS=120

def canonical_email(value:str)->str: return value.strip().lower()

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
    if os.getenv("ENABLE_AUTONOMOUS_OUTREACH","false").lower()!="true":
        print("SAFE_SKIP: ENABLE_AUTONOMOUS_OUTREACH is false; no discovery or outbound mail attempted.");return 0
    try:
        from core.outbound_dispatcher import SupabaseREST,load_candidates,dispatch_batch
        from core.hunter_discovery import HunterDiscoveryEngine
        db=SupabaseREST(os.getenv("SUPABASE_URL",""),os.getenv("SUPABASE_SERVICE_ROLE_KEY",""))
        try:
            db.request("prospect_research_queue", query="select=id&limit=1")
        except Exception as schema_exc:
            raise RuntimeError("PRODUCTION_SCHEMA_MISSING: public.prospect_research_queue is unavailable; apply migration 202612220003_prospect_research_queue.sql before running business research.") from schema_exc
        queue_diagnostics = {}
        leads=load_candidates(db, discover=False, diagnostics=queue_diagnostics)
        discovery={
            "reason": "QUEUE_SUFFICIENT",
            "discovered": len(leads),
            "staged": len(leads),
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
            discovery=HunterDiscoveryEngine(db=db).discover_and_stage_candidates(target_count=min(20, max(0, 10-len(leads))))
            queue_diagnostics = {}
            leads=load_candidates(db, discover=False, diagnostics=queue_diagnostics)
        pre_rejections = {}
        for item in queue_diagnostics.get("reasons", []):
            reason = str(item.get("reason") or "")
            key = "missing_subject" if "subject" in reason.lower() else ("missing_body" if "body" in reason.lower() else ("duplicate_in_ledger" if reason == "duplicate_in_ledger" else "missing_permission"))
            pre_rejections[key] = pre_rejections.get(key, 0) + 1
        result=dispatch_batch(leads[:20],db=db,staged_this_run=int(discovery.get("staged") or 0),pre_inspected=int(queue_diagnostics.get("rows_seen") or len(leads)),pre_rejection_reasons=pre_rejections)
        delivery_statuses = []
        for message_id in result.get("resend_message_ids", []):
            rows = db.request(
                "outbound_delivery_ledger",
                query="select=provider_message_id,status&provider_message_id=eq." + quote(str(message_id), safe="") + "&limit=1",
            )
            delivery_statuses.append({
                "message_id": message_id,
                "status": str(rows[0].get("status") or "SENT") if rows else "SENT",
            })
        result["delivery_statuses"] = delivery_statuses
        research_queue_size = len(db.request("prospect_research_queue", query="select=id&limit=1000"))
        pending_review_count = len(db.request("prospect_research_queue", query="select=id&status=eq.RESEARCHED&limit=1000"))
        import json
        print(json.dumps({"discovery":discovery,"dispatch":result,"candidate_queue":len(leads),"queue_diagnostics":queue_diagnostics,"research_queue_size":research_queue_size,"pending_review_count":pending_review_count},sort_keys=True))
        return 0
    except Exception as exc:
        # Do not leak provider credentials or raw response bodies into Actions logs.
        if isinstance(exc, RuntimeError) and str(exc).startswith("PRODUCTION_SCHEMA_MISSING:"):
            print(str(exc))
        else:
            print("SAFE_ABORT: "+type(exc).__name__)
        return 1

if __name__=="__main__":raise SystemExit(main())
