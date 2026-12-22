"""Dual-queue prospect research persistence with junk-domain filtering and audit."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlparse
from core.compliance_matrix import detect_jurisdiction
from core.lead_gatekeeper import classify_email_type

BLOCKED_DOMAINS = (
    "pinterest.com", "doubleclick.net", "googleadservices.com", "googletagmanager.com",
    "facebook.net", "fbcdn.net", "twitter.com", "instagram.com", "tiktok.com",
    "google-analytics.com", "hotjar.com", "cloudflare.com", "amazonaws.com",
    "akamai.net", "fastly.net", "gravatar.com", "wordpress.com", "wix.com",
    "squarespace.com", "shopify.com", "github.io", "youtube.com", "vimeo.com", "t.co", "amazon-adsystem.com", "workable.com",
    "apps.apple.com", "yelp.com", "visualwebsiteoptimizer.com", "ctfassets.net", "linktr.ee",
)


def normalize_domain(value: str) -> str:
    raw = str(value or "").strip().lower()
    if "@" in raw and "://" not in raw:
        raw = raw.rsplit("@", 1)[-1]
    if "://" not in raw:
        raw = "https://" + raw
    return (urlparse(raw).hostname or "").removeprefix("www.").rstrip(".")


def is_blocked_domain(value: str) -> bool:
    domain = normalize_domain(value)
    return bool(domain) and any(domain == blocked or domain.endswith("." + blocked) for blocked in BLOCKED_DOMAINS)


def _source_reference(row: dict[str, Any]) -> str:
    value = str(row.get("source_reference") or row.get("url") or "").strip()
    return value[:1000] if value else ""


def _blocked_filter() -> str:
    clauses = []
    for domain in BLOCKED_DOMAINS:
        safe = quote(domain, safe=".-")
        clauses.extend(("domain.eq." + safe, "domain.like.*." + safe))
    return "or=(" + ",".join(clauses) + ")"


def record_junk_rejection(db: Any, row: dict[str, Any]) -> bool:
    reference = _source_reference(row)
    if not reference:
        return False
    domain = normalize_domain(str(row.get("website") or row.get("url") or reference))
    digest = hashlib.sha256(reference.lower().encode("utf-8")).hexdigest()
    try:
        db.request("prospect_rejection_audit", method="POST", body={
            "source_hash": digest, "source_reference": reference,
            "business_name": str(row.get("company") or row.get("title") or "")[:200] or None,
            "domain": domain or None, "email": str(row.get("email") or "")[:320] or None,
            "rejection_reason": "JUNK_DOMAIN",
        }, prefer="resolution=ignore-duplicates,return=minimal")
        return True
    except Exception:
        return False


def purge_junk_domains(db: Any) -> int:
    """Archive a durable rejection record, then remove blocked domains from Queue A."""
    filter_query = _blocked_filter()
    try:
        rows = db.request("prospect_research_queue",
                          query="select=source_hash,source_reference,business_name,domain,email&" + filter_query)
        for row in rows or []:
            record_junk_rejection(db, {
                "source_reference": row.get("source_reference"),
                "company": row.get("business_name"), "website": row.get("domain"),
                "email": row.get("email"),
            })
        deleted = db.request("prospect_research_queue", method="DELETE", query=filter_query)
        return len(deleted or []) if isinstance(deleted, list) else 0
    except Exception:
        return 0


def record_gate_decision(db: Any, candidate: dict[str, Any], *,
                         legal_basis: str = "", jurisdiction: str = "",
                         email_type: str = "", lia_recorded: bool = False,
                         rejection_reason: str = "", consent_type: str = "",\n                         source_url: str = "", opt_out_included: bool = False) -> bool:
    reference = str(candidate.get("source_reference") or "").strip()
    if not reference:
        return False
    digest = hashlib.sha256(reference.lower().encode("utf-8")).hexdigest()
    candidate_email = str(candidate.get("email") or "")
    if not email_type:
        email_type = classify_email_type(candidate_email, candidate.get("business_type") or candidate.get("entity_type"))
    if not jurisdiction:
        jurisdiction = detect_jurisdiction(candidate)
    row = {
        "email": candidate_email[:320] or None,
        "legal_basis": legal_basis or candidate.get("legal_basis") or None,
        "jurisdiction": jurisdiction or None,
        "email_type": email_type or None, "lia_recorded": bool(lia_recorded),
        "lia_purpose": str(candidate.get("lia_purpose") or "")[:1000] or None,
        "lia_necessity": str(candidate.get("lia_necessity") or "")[:1000] or None,
        "lia_balancing": str(candidate.get("lia_balancing") or "")[:1000] or None,
        "rejection_reason": rejection_reason or None,\n        "consent_type": consent_type or candidate.get("consent_type") or None,\n        "source_url": (source_url or candidate.get("source_reference") or candidate.get("public_source_url") or "")[:1000] or None,\n        "opt_out_included": bool(opt_out_included or candidate.get("unsubscribe_functional") is True),
        "last_seen_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        db.request("prospect_research_queue", method="PATCH",
                   query="source_hash=eq." + digest, body=row)
        return True
    except Exception:
        return False


def persist_research_prospects(db: Any, results: list[dict[str, Any]]) -> int:
    """Upsert grounded, non-blocked business research records into Queue A."""
    saved = 0
    now = datetime.now(timezone.utc).isoformat()
    for result in results:
        reference = _source_reference(result)
        name = str(result.get("company") or result.get("title") or "").strip()[:200]
        website = str(result.get("website") or result.get("url") or "").strip()[:1000]
        domain = normalize_domain(website or reference)
        if not reference or not name:
            continue
        if is_blocked_domain(domain):
            record_junk_rejection(db, result)
            continue
        digest = hashlib.sha256(reference.lower().encode("utf-8")).hexdigest()
        row = {
            "source_reference": reference, "source_hash": digest,
            "business_name": name, "website_url": website or None,
            "domain": domain or None,
            "source": str(result.get("source") or "unknown")[:80],
            "country": str(result.get("country") or "")[:80] or None,
            "region": str(result.get("region") or result.get("city") or "")[:120] or None,
            "niche": str(result.get("niche") or "")[:120] or None,
            "status": "RESEARCHED", "last_seen_at": now,
        }
        existing = db.request("prospect_research_queue",
                              query="select=id&source_hash=eq." + digest + "&limit=1")
        if existing:
            db.request("prospect_research_queue", method="PATCH",
                       query="id=eq." + quote(str(existing[0]["id"]), safe=""), body=row)
        else:
            db.request("prospect_research_queue", method="POST", body=row,
                       prefer="return=representation")
        saved += 1
    return saved
