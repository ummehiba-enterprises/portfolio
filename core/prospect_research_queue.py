"""Dual-queue prospect research persistence with junk-domain filtering and audit."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlparse

BLOCKED_DOMAINS = (
    "pinterest.com", "doubleclick.net", "googleadservices.com", "googletagmanager.com",
    "facebook.net", "fbcdn.net", "twitter.com", "instagram.com", "tiktok.com",
    "google-analytics.com", "hotjar.com", "cloudflare.com", "amazonaws.com",
    "akamai.net", "fastly.net", "gravatar.com", "wordpress.com", "wix.com",
    "squarespace.com", "shopify.com", "github.io", "youtube.com", "vimeo.com", "t.co",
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


def purge_junk_domains(db: Any) -> int:
    """Remove known tracking/platform domains from Queue A; return deleted rows."""
    deleted = 0
    for domain in BLOCKED_DOMAINS:
        rows = db.request("prospect_research_queue", method="DELETE",
                          query="or=(domain.eq." + quote(domain, safe=".-") + ",domain.like.*." + quote(domain, safe=".-") + ")")
        deleted += len(rows or []) if isinstance(rows, list) else 0
    return deleted


def record_gate_decision(db: Any, candidate: dict[str, Any], *,
                         legal_basis: str = "", jurisdiction: str = "",
                         email_type: str = "", lia_recorded: bool = False,
                         rejection_reason: str = "") -> bool:
    reference = str(candidate.get("source_reference") or "").strip()
    if not reference:
        return False
    digest = hashlib.sha256(reference.lower().encode("utf-8")).hexdigest()
    row = {
        "email": str(candidate.get("email") or "")[:320] or None,
        "legal_basis": legal_basis or None, "jurisdiction": jurisdiction or None,
        "email_type": email_type or None, "lia_recorded": bool(lia_recorded),
        "lia_purpose": str(candidate.get("lia_purpose") or "")[:1000] or None,
        "lia_necessity": str(candidate.get("lia_necessity") or "")[:1000] or None,
        "lia_balancing": str(candidate.get("lia_balancing") or "")[:1000] or None,
        "rejection_reason": rejection_reason or None,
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
        if not reference or not name or is_blocked_domain(domain):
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
