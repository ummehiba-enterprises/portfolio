"""Process existing research records through the same fail-closed qualification path."""
from __future__ import annotations

import logging
import re
import time
import traceback
from datetime import datetime, timezone
from collections import Counter
from urllib.parse import quote

from core.compliance_matrix import detect_jurisdiction
from core.hunter_discovery import DomainContactCrawler, _infer_role_relevance
from core.lead_gatekeeper import verify_permission, PermissionGateError
from core.sales_orchestrator import stage_candidate_lead, LeadStagingError

logger = logging.getLogger(__name__)

BATCH_SIZE = 20
PER_RECORD_TIMEOUT = 60  # seconds

def _safe_error_message(exc, env):
    """Keep actionable provider diagnostics while redacting credentials and mailboxes."""
    message = str(exc)[:2000]
    for value in (env or {}).values():
        if isinstance(value, str) and len(value) >= 8:
            message = message.replace(value, "[redacted-secret]")
    message = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", message)
    message = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[redacted-email]", message, flags=re.I)
    message = re.sub(r"([?&](?:token|key|secret|signature)=)[^&\s]+", r"\1[redacted]", message, flags=re.I)
    return message


def _checkpoint_queue_progress(db, counts, started):
    """Checkpoint every ten records; SupabaseREST writes are synchronous per request."""
    processed = int(counts.get("processed") or 0)
    if processed == 0 or processed % 10:
        return
    flush = getattr(db, "flush", None)
    if callable(flush):
        flush()
        write_state = "flushed"
    else:
        # SupabaseREST.request waits for each HTTP response, so completed PATCHes
        # are already committed; there is no in-memory write buffer to flush.
        write_state = "synchronous"
    logger.info("[CHECKPOINT] processed=%s enriched=%s ready_for_dispatch=%s elapsed=%.0fs db_writes=%s",
        processed, counts.get("crawled", 0) + counts.get("verified", 0),
        counts.get("ready", 0), time.monotonic() - started, write_state)


def _claim_queue_record(db, record):
    """Atomically claim one eligible row using its observed last_processed_at value."""
    record_id = str(record.get("id") or "")
    if not record_id:
        return None
    previous = record.get("last_processed_at")
    predicate = "last_processed_at=is.null" if not previous else "last_processed_at=eq." + quote(str(previous), safe="")
    claimed_at = datetime.now(timezone.utc).isoformat()
    rows = db.request(
        "prospect_research_queue", method="PATCH",
        query="id=eq." + quote(record_id, safe="") + "&" + predicate,
        body={"last_processed_at": claimed_at},
    )
    if isinstance(rows, list) and not rows:
        return None
    return claimed_at


def process_researched_queue(db, env, *, limit=BATCH_SIZE, http_get=None):
    batch_limit = min(BATCH_SIZE, max(1, int(limit)))
    rows = db.request("prospect_research_queue",
        query="select=*&status=in.(RESEARCHED,CRAWLED,VERIFIED)&order=last_processed_at.asc.nullsfirst,created_at.asc&limit=" + str(batch_limit))
    logger.info("[QUEUE LIFECYCLE] found %s RESEARCHED/CRAWLED records to process", len(rows or []))
    counts = Counter()
    started = time.monotonic()
    for record in rows or []:
        claim_timestamp = _claim_queue_record(db, record)
        if claim_timestamp is None:
            counts["claim_lost"] += 1
            continue
        record_started = time.monotonic()
        deadline = record_started + PER_RECORD_TIMEOUT
        missing = [field for field in ("email", "mx_verified", "legal_basis", "outbound_approved") if not record.get(field)]
        logger.info("[QUEUE ENRICH] id=%s missing=%s status=%s", record.get("id"), missing, record.get("status"))
        counts["processed"] += 1
        domain = str(record.get("domain") or record.get("website_url") or "").strip()
        operation = "validate_domain"
        crawler = None
        try:
            if not domain:
                db.request("prospect_research_queue", method="PATCH",
                    query="id=eq." + quote(str(record["id"]), safe=""),
                    body={"status":"NO_WEBSITE"})
                counts["incomplete"] += 1
                _checkpoint_queue_progress(db, counts, started)
                continue
            operation = "crawl_public_contact_pages"
            crawler = DomainContactCrawler(
                http_get or __import__("core.hunter_discovery", fromlist=["_http"])._http,
                deadline=deadline,
            )
            emails = crawler.crawl(domain)
            if time.monotonic() >= deadline:
                raise TimeoutError(f"record processing exceeded {PER_RECORD_TIMEOUT}s")
            evidence = dict(crawler.last_evidence or {})
            if not emails:
                operation = "persist_no_public_contact"
                db.request("prospect_research_queue", method="PATCH",
                    query="id=eq." + quote(str(record["id"]), safe=""),
                    body={"status":"NO_PUBLIC_CONTACT"})
                counts["incomplete"] += 1
                _checkpoint_queue_progress(db, counts, started)
                continue
            operation = "persist_crawled_status"
            db.request("prospect_research_queue", method="PATCH",
                query="id=eq." + quote(str(record["id"]), safe=""),
                body={"status":"CRAWLED"})
            counts["crawled"] += 1
            country = str(record.get("country") or "").strip()
            candidate = None
            eligible_mailbox_seen = False
            for email in emails:
                local = email.split("@", 1)[0].lower()
                mailbox_role_relevant = local in {"owner", "founder", "director", "info", "hello", "contact"}
                if not mailbox_role_relevant:
                    continue
                eligible_mailbox_seen = True
                role_relevant, role_evidence = _infer_role_relevance(
                    {"url": record.get("website_url") or domain,
                     "niche": record.get("niche") or ""},
                    evidence,
                    email=email,
                )
                role_evidence = {**role_evidence, "mailbox_role": local,
                    "mailbox_role_match": mailbox_role_relevant}
                candidate = {
                    "email": email, "company": record.get("business_name") or domain,
                    "website": record.get("website_url") or domain, "domain": domain,
                    "country": country, "client_country": country,
                    "source": record.get("source") or "research_queue",
                    "source_reference": (evidence.get("contact_page_urls") or evidence.get("proof_urls") or [record.get("source_reference")])[0],
                    "business_relevance_score": 0.8, "public_business_context": True,
                    "publicly_published": email in set(evidence.get("published_emails") or []),
                    "no_unsolicited_statement": evidence.get("no_unsolicited_statement") is True,
                    "business_role_relevance_confirmed": role_relevant,
                    "business_role_relevance_evidence": role_evidence,
                    "business_category": record.get("niche") or record.get("business_category") or "",
                    "industry": record.get("industry") or record.get("niche") or record.get("business_category") or "",
                    "employee_count": record.get("employee_count") or record.get("employees"),
                    "business_type": "corporate",
                    "unsubscribe_functional": len(str(env.get("UNSUBSCRIBE_HMAC_SECRET", "")).encode()) >= 32,
                    "website_crawl_evidence": evidence,
                    "tier_key": "professional",
                }
                try:
                    operation = "verify_permission"
                    permission = verify_permission(candidate)
                    candidate.update(permission)
                    break
                except PermissionGateError as exc:
                    logger.info("[QUEUE ENRICH REJECT] id=%s jurisdiction=%s reason=%s",
                        record.get("id"), detect_jurisdiction(candidate), str(exc))
                    candidate = None
            if not candidate:
                if not eligible_mailbox_seen:
                    db.request("prospect_research_queue", method="PATCH",
                        query="id=eq." + quote(str(record["id"]), safe=""),
                        body={"status":"NO_ELIGIBLE_CONTACT"})
                    counts["no_eligible_contact"] += 1
                    logger.info("[QUEUE ENRICH REJECT] id=%s reason=NO_ELIGIBLE_CONTACT", record.get("id"))
                counts["incomplete"] += 1
                _checkpoint_queue_progress(db, counts, started)
                continue
            # UK corporate-subscriber evidence is mandatory in verify_permission;
            # no registry evidence is fabricated by this queue worker.
            operation = "persist_verified_evidence"
            db.request("prospect_research_queue", method="PATCH",
                query="id=eq." + quote(str(record["id"]), safe=""),
                body={"status":"VERIFIED", "email":candidate["email"],
                    "legal_basis":candidate.get("legal_basis"),
                    "jurisdiction":candidate.get("jurisdiction"),
                    "permission_evidence":{"source_reference":candidate.get("source_reference"),
                        "publicly_published":candidate.get("publicly_published"),
                        "no_unsolicited_statement":candidate.get("no_unsolicited_statement"),
                        "business_role_relevance_evidence":candidate.get("business_role_relevance_evidence")}})
            counts["verified"] += 1
            operation = "stage_candidate_lead"
            staged = stage_candidate_lead(candidate, db=db, env=env)
            db.request("prospect_research_queue", method="PATCH",
                query="id=eq." + quote(str(record["id"]), safe=""),
                body={"status":"READY_FOR_DISPATCH", "mx_verified":True,
                    "mx_hosts":staged.get("mx_hosts") or [],
                    "outbound_approved":True, "platform_lead_id":staged.get("lead", {}).get("id"),
                    "legal_basis":candidate.get("legal_basis"),
                    "permission_evidence":{**(candidate.get("website_crawl_evidence") or {}),
                        "business_role_relevance_evidence":candidate.get("business_role_relevance_evidence")}})
            counts["ready"] += 1
        except TimeoutError:
            logger.warning("[QUEUE ENRICH] record=%s timeout after %ss",
                record.get("id"), PER_RECORD_TIMEOUT)
            counts["incomplete"] += 1
        except (PermissionGateError, LeadStagingError) as exc:
            logger.info("[QUEUE ENRICH REJECT] id=%s reason=%s", record.get("id"), str(exc))
            counts["incomplete"] += 1
        except Exception as exc:
            diagnostic_traceback = _safe_error_message(traceback.format_exc(), env)
            logger.error(
                "[QUEUE ENRICH ERROR] record_id=%s domain=%s operation=%s "
                "error_type=%s crawler_type=%s error_message=%s traceback=%s",
                record.get("id"),
                str(record.get("domain") or "")[:253],
                operation,
                type(exc).__name__,
                type(crawler).__name__ if crawler is not None else "uninitialized",
                _safe_error_message(exc, env),
                diagnostic_traceback,
            )
            counts["incomplete"] += 1
        finally:
            # Refresh the rotation timestamp after every attempt, including early
            # continues, permission rejections, timeouts and unexpected failures.
            try:
                db.request(
                    "prospect_research_queue", method="PATCH",
                    query="id=eq." + quote(str(record["id"]), safe="") +
                          "&last_processed_at=eq." + quote(claim_timestamp, safe=""),
                    body={"last_processed_at": datetime.now(timezone.utc).isoformat()},
                )
            except Exception as checkpoint_exc:
                logger.error("[QUEUE ROTATION] timestamp update failed id=%s error=%s",
                             record.get("id"), type(checkpoint_exc).__name__)
        elapsed = time.monotonic() - record_started
        if elapsed > PER_RECORD_TIMEOUT:
            logger.warning("[QUEUE ENRICH] record=%s slow: %.1fs",
                record.get("id"), elapsed)
        _checkpoint_queue_progress(db, counts, started)
    logger.info("[QUEUE LIFECYCLE] batch_limit=%s per_record_timeout=%ss", batch_limit, PER_RECORD_TIMEOUT)
    logger.info("[QUEUE LIFECYCLE] processed=%s enriched=%s ready_for_dispatch=%s still_incomplete=%s",
        counts["processed"], counts["crawled"] + counts["verified"], counts["ready"], counts["incomplete"])
    for key in ("processed", "crawled", "verified", "ready", "incomplete", "claim_lost"):
        counts.setdefault(key, 0)
    return dict(counts)

US_UK_QUERIES = (
    "small business website design USA",
    "UK limited company web development",
    "American startup SaaS company",
    "British SME digital agency",
    "US local business no website",
    "UK Ltd company contact email",
)

def jurisdiction_weighted_sources(engine):
    """Run US/UK discovery queries first, retaining every other jurisdiction."""
    import core.hunter_discovery as discovery
    original = discovery.QUERIES
    try:
        discovery.QUERIES = US_UK_QUERIES + tuple(q for q in original if q not in US_UK_QUERIES)
        rows = engine._sources()
    finally:
        discovery.QUERIES = original
    from collections import defaultdict
    grouped = defaultdict(list)
    for lead in rows or []:
        grouped[detect_jurisdiction(lead)].append(lead)
    order = {"US":0, "UK":1, "CA":2}
    prioritized = [lead for jurisdiction in sorted(grouped, key=lambda item: (order.get(item, 3), item))
                   for lead in grouped[jurisdiction]]
    logger.info("[HUNTER JURISDICTIONS] %s", dict(Counter(detect_jurisdiction(lead) for lead in rows or [])))
    return prioritized
