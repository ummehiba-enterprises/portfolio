"""Dual-queue prospect research persistence.

Research records may lack a website or email. They are never automatically
promoted to outbound-ready status; promotion still requires independently
verifiable authorization and the existing compliance gates.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote


def _source_reference(row: dict[str, Any]) -> str:
    value = str(row.get("source_reference") or row.get("url") or "").strip()
    if not value:
        return ""
    return value[:1000]


def persist_research_prospects(db: Any, results: list[dict[str, Any]]) -> int:
    """Upsert grounded public-source business records into Queue A."""
    saved = 0
    now = datetime.now(timezone.utc).isoformat()
    for result in results:
        reference = _source_reference(result)
        name = str(result.get("company") or result.get("title") or "").strip()[:200]
        website = str(result.get("website") or result.get("url") or "").strip()[:1000]
        if not reference or not name:
            continue
        digest = hashlib.sha256(reference.lower().encode("utf-8")).hexdigest()
        row = {
            "source_reference": reference,
            "source_hash": digest,
            "business_name": name,
            "website_url": website or None,
            "source": str(result.get("source") or "unknown")[:80],
            "country": str(result.get("country") or "")[:80] or None,
            "region": str(result.get("region") or result.get("city") or "")[:120] or None,
            "niche": str(result.get("niche") or "")[:120] or None,
            "status": "RESEARCHED",
            "last_seen_at": now,
        }
        existing = db.request(
            "prospect_research_queue",
            query="select=id&source_hash=eq." + digest + "&limit=1",
        )
        if existing:
            db.request(
                "prospect_research_queue",
                method="PATCH",
                query="id=eq." + quote(str(existing[0]["id"]), safe=""),
                body=row,
            )
        else:
            db.request(
                "prospect_research_queue",
                method="POST",
                body=row,
                prefer="return=representation",
            )
        saved += 1
    return saved
