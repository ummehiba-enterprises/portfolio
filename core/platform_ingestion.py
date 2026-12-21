"""Offline-first platform lead parsing, classification, and deduplication.

No network clients are created here. Callers inject feeds and CRM/suppression snapshots.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from email.utils import parsedate_to_datetime
from hashlib import sha256
from typing import Any, Iterable, Mapping
import json
import re
import xml.etree.ElementTree as ET

from core.email_normalizer import normalize_email, canonical_email_hash

MINIMUM_QUOTE_USD = 1000
TIER_DEFINITIONS = {
    "mvp_prototype": {"label": "MVP / Prototype", "minimum": 1000, "maximum": 1500},
    "full_stack_saas": {"label": "Full-Stack SaaS", "minimum": 2000, "maximum": 3500},
    "autonomous_ai_agent": {"label": "Autonomous AI Agent", "minimum": 1800, "maximum": 3000},
    "enterprise_workflow_automation": {"label": "Enterprise Workflow Automation", "minimum": 2500, "maximum": 4500},
    "multi_agent_orchestration": {"label": "Multi-Agent Orchestration", "minimum": 4000, "maximum": 7000},
    "custom_enterprise_solution": {"label": "Custom Enterprise Solution", "minimum": 5000, "maximum": None},
}
EMAIL_RE = re.compile(r"(?i)(?<![\\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}(?![\\w.-])")
BUDGET_RE = re.compile(r"(?i)(?:budget|fixed[- ]price|project cost|up to|between)?\\s*[$€£]?\\s*([0-9][0-9,]*(?:\\.[0-9]+)?)\\s*(k|m)?\\s*(?:usd|dollars?)?")
RANGE_RE = re.compile(r"(?i)[$€£]?\\s*([0-9][0-9,]*(?:\\.[0-9]+)?)\\s*(k|m)?\\s*(?:-|to)\\s*[$€£]?\\s*([0-9][0-9,]*(?:\\.[0-9]+)?)\\s*(k|m)?")

def _amount(number: str, suffix: str | None) -> int:
    value = float(number.replace(",", ""))
    multiplier = {"k": 1000, "m": 1000000}.get((suffix or "").lower(), 1)
    return int(value * multiplier)

def extract_budget(text: str, explicit: Any = None) -> int | None:
    if explicit is not None:
        if isinstance(explicit, (int, float)) and explicit >= 0:
            return int(explicit)
        if isinstance(explicit, str):
            match = re.search(r"([0-9][0-9,]*(?:\\.[0-9]+)?)\\s*(k|m)?", explicit, re.I)
            if match:
                return _amount(match.group(1), match.group(2))
    source = str(text or "")
    range_match = RANGE_RE.search(source)
    if range_match:
        low = _amount(range_match.group(1), range_match.group(2))
        high = _amount(range_match.group(3), range_match.group(4))
        return int((low + high) / 2)
    matches = list(BUDGET_RE.finditer(source))
    if not matches:
        return None
    # Prefer a value explicitly adjacent to a budget cue; otherwise use the first amount.
    chosen = next((m for m in matches if any(x in m.group(0).lower() for x in ("budget", "fixed", "up to", "project cost"))), matches[0])
    return _amount(chosen.group(1), chosen.group(2))

def classify_scope(title: str, description: str, budget: int | None) -> dict[str, Any]:
    text = f"{title} {description}".casefold()
    if budget is not None and budget < MINIMUM_QUOTE_USD:
        return {"tier_key": None, "tier_label": None, "minimum_quote_usd": MINIMUM_QUOTE_USD,
                "recommended_quote_usd": MINIMUM_QUOTE_USD, "status": "SUB_FLOOR_REQUIRES_CALIBRATION"}
    if any(k in text for k in ("multi-agent", "multi agent", "agent orchestration", "orchestration platform")):
        key = "multi_agent_orchestration"
    elif "custom" in text and "enterprise" in text:
        key = "custom_enterprise_solution"
    elif any(k in text for k in ("enterprise", "workflow automation", "erp integration", "business process automation")):
        key = "enterprise_workflow_automation"
        key = "enterprise_workflow_automation"
    elif any(k in text for k in ("ai agent", "autonomous agent", "llm agent", "agentic")):
        key = "autonomous_ai_agent"
    elif any(k in text for k in ("saas", "full stack", "full-stack", "subscription platform", "web application")):
        key = "full_stack_saas"
    elif any(k in text for k in ("prototype", "mvp", "proof of concept", "poc", "minimum viable")):
        key = "mvp_prototype"
    elif budget is not None and budget >= 5000:
        key = "custom_enterprise_solution"
    elif budget is not None and budget >= 4000:
        key = "multi_agent_orchestration"
    elif budget is not None and budget >= 2500:
        key = "enterprise_workflow_automation"
    elif budget is not None and budget >= 1800:
        key = "autonomous_ai_agent"
    else:
        key = "mvp_prototype"
    tier = TIER_DEFINITIONS[key]
    floor = tier["minimum"]
    quote = max(MINIMUM_QUOTE_USD, floor, budget or floor)
    if tier["maximum"] is not None:
        quote = min(quote, tier["maximum"])
    return {"tier_key": key, "tier_label": tier["label"], "minimum_quote_usd": floor,
            "recommended_quote_usd": quote, "status": "READY"}

@dataclass(frozen=True)
class ParsedPlatformLead:
    platform: str
    job_id: str
    title: str
    description: str
    client_country: str | None
    payment_verified: bool | None
    extracted_budget: int | None
    contact_hints: tuple[str, ...]
    canonical_email: str | None
    contact_hash: str
    tier_key: str | None
    tier_label: str | None
    recommended_quote_usd: int
    status: str

def _bool_or_none(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"true", "yes", "1", "verified", "payment_verified"}

def _rss_items(payload: str) -> list[dict[str, Any]]:
    root = ET.fromstring(payload)
    rows = []
    for item in root.findall(".//item") + root.findall(".//{http://www.w3.org/2005/Atom}entry"):
        def child(*names: str) -> str:
            for name in names:
                node = item.find(name)
                if node is None:
                    node = item.find("{http://www.w3.org/2005/Atom}" + name)
                if node is not None and node.text:
                    return node.text.strip()
            return ""
        rows.append({"job_id": child("guid", "id", "link"), "title": child("title"),
                     "description": child("description", "summary", "content"),
                     "published": child("pubDate", "published")})
    return rows

def parse_platform_feed(payload: Any, *, platform: str = "generic", source_type: str = "auto") -> list[ParsedPlatformLead]:
    """Parse structured records, JSON webhook envelopes, or RSS/Atom XML strings."""
    if isinstance(payload, str) and (source_type == "rss" or payload.lstrip().startswith("<")):
        records = _rss_items(payload)
    else:
        if isinstance(payload, str):
            payload = json.loads(payload)
        if isinstance(payload, Mapping):
            if source_type == "webhook" and isinstance(payload.get("data"), Mapping):
                payload = payload["data"]
            records = payload.get("jobs", payload.get("items", payload.get("leads", [payload])))
        else:
            records = payload
    if not isinstance(records, list):
        records = [records]
    parsed = []
    for index, raw in enumerate(records):
        if not isinstance(raw, Mapping):
            continue
        job_id = str(raw.get("job_id") or raw.get("id") or raw.get("guid") or "").strip()
        if not job_id:
            continue
        title = str(raw.get("title") or raw.get("name") or "").strip()[:300]
        description = str(raw.get("description") or raw.get("body") or raw.get("summary") or "").strip()[:12000]
        contacts = set(EMAIL_RE.findall(" ".join([description, str(raw.get("contact") or ""), str(raw.get("client_email") or "")])))
        normalized = []
        for candidate in sorted(contacts):
            try:
                normalized.append(normalize_email(candidate))
            except ValueError:
                continue
        canonical = normalized[0] if normalized else None
        contact_hash = canonical_email_hash(canonical) if canonical else sha256(f"{platform}:{job_id}".encode()).hexdigest()
        budget = extract_budget(description, raw.get("budget") or raw.get("budget_amount"))
        scope = classify_scope(title, description, budget)
        parsed.append(ParsedPlatformLead(
            platform=str(platform).strip().lower()[:80], job_id=job_id[:240], title=title,
            description=description, client_country=(str(raw.get("client_country") or raw.get("country") or "").strip() or None),
            payment_verified=_bool_or_none(raw.get("payment_verified") if "payment_verified" in raw else raw.get("paymentVerified")),
            extracted_budget=budget, contact_hints=tuple(normalized), canonical_email=canonical,
            contact_hash=contact_hash, tier_key=scope["tier_key"], tier_label=scope["tier_label"],
            recommended_quote_usd=scope["recommended_quote_usd"], status=scope["status"]))
    return parsed

def deduplicate_lead(lead: ParsedPlatformLead, *, existing_crm_emails: Iterable[str] = (),
                     existing_contact_hashes: Iterable[str] = (), suppressed_emails: Iterable[str] = (),
                     suppressed_hashes: Iterable[str] = ()) -> dict[str, Any]:
    """Pure pre-CRM gate; the caller supplies authoritative CRM/suppression snapshots."""
    crm = set()
    suppressed = set()
    for value in existing_crm_emails:
        try: crm.add(normalize_email(value))
        except ValueError: continue
    for value in suppressed_emails:
        try: suppressed.add(normalize_email(value))
        except ValueError: continue
    duplicate = lead.contact_hash in set(existing_contact_hashes) or lead.contact_hash in set(suppressed_hashes)
    if lead.canonical_email and (lead.canonical_email in crm or lead.canonical_email in suppressed):
        duplicate = True
    return {"status": "SKIPPED_DUPLICATE" if duplicate else lead.status,
            "canonical_email": lead.canonical_email, "contact_hash": lead.contact_hash,
            "stage": not duplicate and lead.status == "READY"}

def stage_platform_leads(payload: Any, *, platform: str, source_type: str = "auto",
                         existing_crm_emails: Iterable[str] = (), existing_contact_hashes: Iterable[str] = (),
                         suppressed_emails: Iterable[str] = (), suppressed_hashes: Iterable[str] = ()) -> list[dict[str, Any]]:
    staged = []
    for lead in parse_platform_feed(payload, platform=platform, source_type=source_type):
        gate = deduplicate_lead(lead, existing_crm_emails=existing_crm_emails,
            existing_contact_hashes=existing_contact_hashes, suppressed_emails=suppressed_emails,
            suppressed_hashes=suppressed_hashes)
        staged.append({**asdict(lead), **gate})
    return staged
