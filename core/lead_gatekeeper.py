"""Fail-closed B2B permission and lawful-basis gate.

Consent and legitimate-interest evidence are distinct. Public availability alone
never creates consent or proves a corporate subscriber / LIA.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from urllib.parse import urlparse
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen

import dns.resolver
from core.compliance_matrix import detect_jurisdiction

VALID_CONSENT_TYPES = frozenset({
    "explicit_opt_in", "written_permission",
})
PERSONAL_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "proton.me", "protonmail.com",
    "aol.com", "mail.com", "gmx.com", "yandex.com", "msn.com", "me.com",
})
OFFICIAL_CORPORATE_REGISTRY_HOSTS = frozenset({
    "find-and-update.company-information.service.gov.uk",
    "companieshouse.gov.uk",
    "sec.gov",
})
GENERIC_MAILBOXES = frozenset({"info", "hello", "contact", "sales", "team", "enquiries", "support", "office", "admin"})
SOLE_TRADER_LABELS = frozenset({"sole_trader", "sole trader", "freelancer", "freelance", "self_employed", "self-employed", "individual"})


class PermissionGateError(ValueError):
    """Raised when permission or lawful-basis evidence is missing or invalid."""


def classify_email_type(email: str, business_type: str | None = None) -> str:
    declared_type = str(business_type or "").strip().lower().replace("-", "_")
    if declared_type in SOLE_TRADER_LABELS or declared_type.replace("_", " ") in SOLE_TRADER_LABELS:
        return "sole_trader"
    raw = str(email or "").strip().lower()
    if raw.count("@") != 1:
        return "unknown"
    local, domain = raw.rsplit("@", 1)
    if domain in PERSONAL_EMAIL_DOMAINS:
        return "sole_trader"
    if local.split("+", 1)[0] in GENERIC_MAILBOXES:
        return "corporate_generic"
    return "corporate_personal"


def canonicalize_email(email: str) -> tuple[str, str]:
    """Return a stable canonical address and its SHA-256 recipient digest."""
    raw = str(email or "").strip().lower()
    if raw.count("@") != 1:
        return "", ""
    local_part, domain = raw.rsplit("@", 1)
    if not local_part or not domain:
        return "", ""
    if domain in {"gmail.com", "googlemail.com"}:
        local_part = local_part.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    else:
        local_part = local_part.split("+", 1)[0]
    if not local_part:
        return "", ""
    canonical = f"{local_part}@{domain}"
    return canonical, hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_dns_mx(domain: str) -> bool:
    try:
        answers = dns.resolver.resolve(domain.rstrip("."), "MX", lifetime=3.5)
        return len(answers) > 0
    except Exception:
        return False


def _companies_house_lookup(company_number: str, api_key: str) -> dict[str, Any]:
    """Query the official UK Companies House API using a supplied API key."""
    if not re.fullmatch(r"[A-Z0-9]{6,10}", company_number.upper()):
        return {}
    token = base64.b64encode((api_key + ":").encode("utf-8")).decode("ascii")
    request = Request(
        "https://api.company-information.service.gov.uk/company/" + company_number.upper(),
        headers={"Authorization": "Basic " + token, "Accept": "application/json",
                 "User-Agent": "UmmehibaCorporateVerification/1.0"},
    )
    try:
        with urlopen(request, timeout=4.0) as response:
            if response.status != 200:
                return {}
            payload = json.loads(response.read(200000).decode("utf-8", "replace"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def verify_corporate_subscriber(candidate: dict[str, Any]) -> tuple[bool, str]:
    """Verify corporate legal form from official registry evidence, not MX/mailbox syntax.

    A business website crawl is retained as evidence of business activity, but a
    sole trader can own a domain and publish a contact page. It therefore routes
    the record to entity review rather than granting automatic corporate status.
    """
    email = str(candidate.get("email") or "").strip().lower()
    if email.count("@") != 1:
        return False, "INVALID_EMAIL"
    domain = email.rsplit("@", 1)[-1]
    if domain in PERSONAL_EMAIL_DOMAINS:
        return False, "PERSONAL_EMAIL_PROVIDER"
    declared_type = str(candidate.get("business_type") or candidate.get("entity_type") or "").strip().lower()
    if declared_type.replace("-", "_") in {"sole_trader", "sole trader", "freelancer", "self_employed", "individual"}:
        return False, "SOLE_TRADER_OR_INDIVIDUAL"

    registry_url = str(candidate.get("corporate_registry_url") or "").strip()
    registry_host = (urlparse(registry_url).hostname or "").lower()
    registry_id = str(candidate.get("corporate_registry_id") or "").strip().upper()
    registry_name = str(candidate.get("corporate_registry_name") or "").strip()
    registry_entity_type = str(candidate.get("corporate_registry_entity_type") or "").strip().lower()
    if (candidate.get("corporate_registry_verified") is True
            and registry_host in OFFICIAL_CORPORATE_REGISTRY_HOSTS
            and bool(registry_id and registry_name)
            and registry_entity_type in {"limited_company", "company", "llc", "corporation", "plc", "llp", "incorporated"}):
        return True, "OFFICIAL_CORPORATE_REGISTRY_VERIFIED"

    # When a UK company number is visible on the official business site, verify
    # its current legal status against Companies House. Missing API credentials
    # or failed lookups never cause an automatic pass.
    api_key = str(os.getenv("COMPANIES_HOUSE_API_KEY", "")).strip()
    country = str(candidate.get("country") or candidate.get("client_country") or "").strip().upper()
    if api_key and country in {"UK", "GB", "UNITED KINGDOM"} and registry_id:
        record = _companies_house_lookup(registry_id, api_key)
        company_type = str(record.get("type") or "").lower()
        if record.get("company_status") == "active" and company_type in {"ltd", "plc", "llp", "private-unlimited"}:
            candidate["corporate_registry_verified"] = True
            candidate["corporate_registry_url"] = "https://find-and-update.company-information.service.gov.uk/company/" + registry_id
            candidate["corporate_registry_name"] = str(record.get("company_name") or registry_name)
            candidate["corporate_registry_entity_type"] = company_type
            candidate["corporate_subscriber_verified"] = True
            return True, "COMPANIES_HOUSE_ACTIVE_ENTITY_VERIFIED"

    if candidate.get("website_crawl_evidence"):
        return False, "WEBSITE_BUSINESS_EVIDENCE_REQUIRES_ENTITY_REVIEW"
    local = email.rsplit("@", 1)[0].split("+", 1)[0].lower()
    if local in GENERIC_MAILBOXES:
        return False, "GENERIC_MAILBOX_IS_NOT_ENTITY_PROOF"
    if check_dns_mx(domain):
        return False, "MX_AND_PUBLIC_DOMAIN_REQUIRE_ENTITY_REVIEW"
    return False, "CORPORATE_SUBSCRIBER_NOT_VERIFIED"

def _valid_timestamp(value: str) -> str:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None or stamp > datetime.now(timezone.utc):
            raise ValueError("invalid timestamp")
        return stamp.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError) as exc:
        raise PermissionGateError("INVALID_CONSENT_TIMESTAMP") from exc


def verify_permission(candidate: dict[str, Any]) -> dict[str, str]:
    """Return audited consent or jurisdiction-eligible LIA metadata; otherwise reject."""
    email = str(candidate.get("email") or "").strip().lower()
    email_type = classify_email_type(email, candidate.get("business_type") or candidate.get("entity_type"))
    jurisdiction_input = dict(candidate)
    if not jurisdiction_input.get("domain"):
        jurisdiction_input["domain"] = candidate.get("website") or (email.rsplit("@", 1)[-1] if "@" in email else "")
    jurisdiction = detect_jurisdiction(jurisdiction_input)

    # Explicit, auditable consent is an independent route.
    if candidate.get("is_permission_verified") is True:
        consent_type = str(candidate.get("consent_type") or "").strip().lower()
        source = str(candidate.get("consent_source") or "").strip()
        reference = str(candidate.get("consent_reference") or "").strip()
        granted_at = str(candidate.get("consent_granted_at") or "").strip()
        if consent_type not in VALID_CONSENT_TYPES:
            raise PermissionGateError("INVALID_CONSENT_TYPE")
        if not source or not reference or not granted_at:
            raise PermissionGateError("CONSENT_AUDIT_METADATA_INCOMPLETE")
        return {
            "legal_basis": "consent", "consent_type": consent_type,
            "consent_source": source, "consent_reference": reference,
            "consent_granted_at": _valid_timestamp(granted_at),
            "jurisdiction": jurisdiction, "email_type": email_type,
            "lia_recorded": "false", "transparency_notice_required": "false",
        }

    if email_type == "sole_trader":
        raise PermissionGateError("CONSENT_REQUIRED_SOLE_TRADER")

    source_url = str(candidate.get("source_reference") or candidate.get("public_source_url") or "").strip()
    if not source_url.startswith(("https://", "http://")):
        raise PermissionGateError("PERMISSION_NOT_VERIFIED")
    if candidate.get("public_business_context") is not True:
        raise PermissionGateError("PERMISSION_NOT_VERIFIED")
    # Canada (CASL), Australia, and EU ePrivacy rules are not equivalent to
    # CAN-SPAM / UK PECR. No blanket global LIA permission is inferred here.
    if jurisdiction == "CA":
        raise PermissionGateError("CONSENT_REQUIRED_CASL")
    if jurisdiction == "AU":
        raise PermissionGateError("CONSENT_REQUIRED_SPAM_ACT")
    if jurisdiction == "EU":
        raise PermissionGateError("EU_EPRIVACY_REVIEW_REQUIRED")
    if jurisdiction not in {"UK", "US"}:
        raise PermissionGateError("JURISDICTION_REVIEW_REQUIRED")

    # UK PECR distinguishes corporate from individual subscribers. The US
    # CAN-SPAM regime has no equivalent corporate-subscriber test, so do not
    # impose a UK registry requirement on US business contacts.
    if jurisdiction == "UK":
        corporate_verified, corporate_reason = verify_corporate_subscriber(candidate)
        if not corporate_verified:
            raise PermissionGateError("CORPORATE_SUBSCRIBER_NOT_VERIFIED:" + corporate_reason)
        candidate["corporate_subscriber_verified"] = True

    purpose = str(candidate.get("lia_purpose") or "").strip()
    necessity = str(candidate.get("lia_necessity") or "").strip()
    balancing = str(candidate.get("lia_balancing") or "").strip()
    lia_source = str(candidate.get("lia_source_url") or source_url).strip()
    if not purpose or not necessity or not balancing or not lia_source.startswith(("https://", "http://")):
        raise PermissionGateError("LIA_DOCUMENTATION_INCOMPLETE")
    if float(candidate.get("business_relevance_score") or (candidate.get("compliance") or {}).get("business_relevance_score") or 0) < 0.5:
        raise PermissionGateError("BUSINESS_RELEVANCE_TOO_LOW")
    return {
        "legal_basis": "legitimate_interest", "jurisdiction": jurisdiction,
        "email_type": email_type, "lia_purpose": purpose[:1000],
        "lia_necessity": necessity[:1000], "lia_balancing": balancing[:1000],
        "lia_source_url": lia_source[:1000], "lia_recorded": "true",
        "transparency_notice_required": "true" if email_type == "corporate_personal" else "false",
    }


def validate_lead_compliance(lead: dict[str, Any], suppression_set: set[str]) -> tuple[bool, str]:
    email = str(lead.get("email") or "")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip()):
        return False, "INVALID_EMAIL_SYNTAX"
    canonical, recipient_hash = canonicalize_email(email)
    if not canonical:
        return False, "INVALID_EMAIL_SYNTAX"
    normalized = {str(item).strip().lower() for item in suppression_set}
    if recipient_hash in normalized or canonical in normalized:
        return False, "SUPPRESSED"
    domain = canonical.rsplit("@", 1)[1]
    if not check_dns_mx(domain):
        return False, "INVALID_MX"
    price = lead.get("target_budget", lead.get("budget"))
    try:
        if price is None or float(price) < 1000:
            return False, "SUB_FLOOR_PRICE"
    except (TypeError, ValueError):
        return False, "SUB_FLOOR_PRICE"
    try:
        verify_permission(lead)
    except PermissionGateError as exc:
        return False, str(exc)
    return True, "APPROVED"
