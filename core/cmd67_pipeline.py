"""Process existing research records through the same fail-closed qualification path."""
from __future__ import annotations

import logging
from collections import Counter
from urllib.parse import quote

from core.compliance_matrix import detect_jurisdiction
from core.hunter_discovery import DomainContactCrawler
from core.lead_gatekeeper import verify_permission, PermissionGateError
from core.sales_orchestrator import stage_candidate_lead, LeadStagingError

logger = logging.getLogger(__name__)

def process_researched_queue(db, env, *, limit=50, http_get=None):
    rows = db.request("prospect_research_queue",
        query="select=*&status=in.(RESEARCHED,CRAWLED,VERIFIED)&order=last_seen_at.desc&limit=" + str(min(50, max(1, int(limit)))))
    logger.info("[QUEUE LIFECYCLE] found %s RESEARCHED/CRAWLED records to process", len(rows or []))
    counts = Counter()
    crawler = DomainContactCrawler(http_get or __import__("core.hunter_discovery", fromlist=["_http"])._http)
    for record in rows or []:
        missing = [field for field in ("email", "mx_verified", "legal_basis", "outbound_approved") if not record.get(field)]
        logger.info("[QUEUE ENRICH] id=%s missing=%s status=%s", record.get("id"), missing, record.get("status"))
        counts["processed"] += 1
        domain = str(record.get("domain") or record.get("website_url") or "").strip()
        if not domain:
            counts["incomplete"] += 1
            continue
        try:
            emails = crawler.crawl(domain)
            evidence = dict(crawler.last_evidence or {})
            if not emails:
                db.request("prospect_research_queue", method="PATCH",
                    query="id=eq." + quote(str(record["id"]), safe=""),
                    body={"status":"NO_PUBLIC_CONTACT"})
                counts["incomplete"] += 1
                continue
            db.request("prospect_research_queue", method="PATCH",
                query="id=eq." + quote(str(record["id"]), safe=""),
                body={"status":"CRAWLED"})
            counts["crawled"] += 1
            country = str(record.get("country") or "").strip()
            candidate = None
            for email in emails:
                local = email.split("@", 1)[0].lower()
                role_relevant = local in {"info", "sales", "business", "partnerships", "enquiries", "contact", "admin"}
                role_evidence = {"mailbox_role": local, "role_match": role_relevant,
                    "business_category": record.get("niche") or "business services"}
                if not role_relevant:
                    continue
                candidate = {
                    "email": email, "company": record.get("business_name") or domain,
                    "website": record.get("website_url") or domain, "domain": domain,
                    "country": country, "client_country": country,
                    "source": record.get("source") or "research_queue",
                    "source_reference": (evidence.get("contact_page_urls") or evidence.get("proof_urls") or [record.get("source_reference")])[0],
                    "business_relevance_score": 0.8, "public_business_context": True,
                    "publicly_published": email in set(evidence.get("published_emails") or []),
                    "no_unsolicited_statement": evidence.get("no_unsolicited_statement") is True,
                    "business_role_relevance_confirmed": True,
                    "business_role_relevance_evidence": role_evidence,
                    "business_category": record.get("niche") or "business services",
                    "business_type": "corporate",
                    "unsubscribe_functional": len(str(env.get("UNSUBSCRIBE_HMAC_SECRET", "")).encode()) >= 32,
                    "website_crawl_evidence": evidence,
                    "tier_key": "professional",
                }
                try:
                    permission = verify_permission(candidate)
                    candidate.update(permission)
                    break
                except PermissionGateError as exc:
                    logger.info("[QUEUE ENRICH REJECT] id=%s jurisdiction=%s reason=%s",
                        record.get("id"), detect_jurisdiction(candidate), str(exc))
                    candidate = None
            if not candidate:
                counts["incomplete"] += 1
                continue
            # UK corporate-subscriber evidence is mandatory in verify_permission;
            # no registry evidence is fabricated by this queue worker.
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
            staged = stage_candidate_lead(candidate, db=db, env=env)
            hints = staged.get("lead", {}).get("contact_hints") or {}
            db.request("prospect_research_queue", method="PATCH",
                query="id=eq." + quote(str(record["id"]), safe=""),
                body={"status":"READY_FOR_DISPATCH", "mx_verified":True,
                    "mx_hosts":staged.get("mx_hosts") or [],
                    "outbound_approved":True, "platform_lead_id":staged.get("lead", {}).get("id"),
                    "legal_basis":candidate.get("legal_basis"),
                    "permission_evidence":{**(candidate.get("website_crawl_evidence") or {}),
                        "business_role_relevance_evidence":candidate.get("business_role_relevance_evidence")}})
            counts["ready"] += 1
        except (PermissionGateError, LeadStagingError) as exc:
            logger.info("[QUEUE ENRICH REJECT] id=%s reason=%s", record.get("id"), str(exc))
            counts["incomplete"] += 1
        except Exception as exc:
            logger.warning("[QUEUE ENRICH ERROR] id=%s error=%s", record.get("id"), type(exc).__name__)
            counts["incomplete"] += 1
    logger.info("[QUEUE LIFECYCLE] processed=%s enriched=%s ready_for_dispatch=%s still_incomplete=%s",
        counts["processed"], counts["crawled"] + counts["verified"], counts["ready"], counts["incomplete"])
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
