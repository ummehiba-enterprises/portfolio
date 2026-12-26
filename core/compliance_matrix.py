"""Deterministic jurisdiction compliance gates for outbound lead review.

This module is an operational screening aid, not legal advice. Jurisdiction rules
and restricted-region lists must be reviewed by qualified counsel before use.
"""
from __future__ import annotations

import os
import re
from typing import Any, Mapping

SENDER_EMAIL = "ummehiba290@gmail.com"
SENDER_DOMAIN = "contact@ummehiba.agency"

EU_COUNTRIES = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE",
    "GR", "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT",
    "RO", "SK", "SI", "ES", "SE",
}
COUNTRY_ALIASES = {
    "UNITED STATES": "US", "UNITED STATES OF AMERICA": "US", "USA": "US",
    "UNITED KINGDOM": "UK", "GREAT BRITAIN": "UK", "ENGLAND": "UK",
    "SCOTLAND": "UK", "WALES": "UK", "NORTHERN IRELAND": "UK",
    "CANADA": "CA", "AUSTRALIA": "AU", "GERMANY": "DE",
    "NETHERLANDS": "NL", "SWEDEN": "SE", "DENMARK": "DK",
    "FINLAND": "FI", "IRELAND": "IE", "FRANCE": "FR",
    "ITALY": "IT", "SPAIN": "ES", "POLAND": "PL",
    "AUSTRIA": "AT", "BELGIUM": "BE", "BULGARIA": "BG",
    "CROATIA": "HR", "CYPRUS": "CY", "CZECHIA": "CZ",
    "CZECH REPUBLIC": "CZ", "ESTONIA": "EE", "GREECE": "GR",
    "HUNGARY": "HU", "LATVIA": "LV", "LITHUANIA": "LT",
    "LUXEMBOURG": "LU", "MALTA": "MT", "PORTUGAL": "PT",
    "ROMANIA": "RO", "SLOVAKIA": "SK", "SLOVENIA": "SI",
}
# Operational default blocklist; maintain against current official sanctions lists.
DEFAULT_RESTRICTED = {
    "CU", "IR", "KP", "SY", "RU", "BY",
    "CUBA", "IRAN", "NORTH KOREA", "DEMOCRATIC PEOPLE'S REPUBLIC OF KOREA",
    "SYRIA", "RUSSIA", "BELARUS", "CRIMEA", "DONETSK", "LUHANSK",
}

def _country(value: Any) -> str:
    text = str(value or "").strip().upper()
    return COUNTRY_ALIASES.get(text, text)

def _domain(lead: Mapping[str, Any]) -> str:
    candidates = [lead.get("domain"), lead.get("website"), lead.get("url"), lead.get("email")]
    for raw in candidates:
        value = str(raw or "").strip().lower()
        if not value:
            continue
        if "@" in value and "://" not in value:
            value = value.rsplit("@", 1)[-1]
        value = re.sub(r"^https?://", "", value).split("/", 1)[0].split(":", 1)[0]
        value = value.lstrip(".")
        if value:
            return value
    return ""

def detect_country_code(lead: Mapping[str, Any]) -> str:
    """Resolve a country from explicit seed/address metadata and country-code TLDs.

    Conflicting explicit country metadata and a country-code domain fail closed.
    UK is always distinct from EU, including .co.uk and .uk domains.
    """
    domain = _domain(lead)
    tld_country = {
        ".co.uk": "UK", ".uk": "UK", ".au": "AU", ".ca": "CA", ".de": "DE", ".nl": "NL",
        ".se": "SE", ".dk": "DK", ".fi": "FI", ".ie": "IE",
        ".fr": "FR", ".it": "IT", ".es": "ES", ".pl": "PL",
        ".at": "AT", ".be": "BE", ".bg": "BG", ".hr": "HR",
        ".cy": "CY", ".cz": "CZ", ".ee": "EE", ".gr": "GR",
        ".hu": "HU", ".lv": "LV", ".lt": "LT", ".lu": "LU",
        ".mt": "MT", ".pt": "PT", ".ro": "RO", ".sk": "SK",
        ".si": "SI",
    }
    tld_match = next((code for suffix, code in sorted(tld_country.items(), key=lambda item: -len(item[0])) if domain.endswith(suffix)), "")
    declared = ""
    for value in (lead.get("client_country"), lead.get("country"), lead.get("website_country"), lead.get("address_country")):
        candidate_country = _country(value)
        if candidate_country not in {"", "GLOBAL", "UNKNOWN"}:
            declared = candidate_country
            break
    geo = lead.get("geographic_metadata") or lead.get("geo") or {}
    if isinstance(geo, Mapping):
        geo_country = _country(geo.get("country_code") or geo.get("country"))
        if geo_country not in {"", "GLOBAL", "UNKNOWN"}:
            declared = geo_country
    if tld_match and declared and declared != tld_match:
        return "UNKNOWN"
    return tld_match or declared


def detect_jurisdiction(lead: Mapping[str, Any]) -> str:
    country = detect_country_code(lead)
    if country in {"US", "UK", "CA", "AU"}:
        return country
    if country in EU_COUNTRIES:
        return "EU"
    return "GLOBAL"

def _private_mailbox(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
    return domain in {
        "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk",
        "outlook.com", "hotmail.com", "live.com", "icloud.com", "proton.me",
        "protonmail.com", "aol.com",
    }

def evaluate_compliance(
    lead_dict: Mapping[str, Any],
    *,
    postal_address: str | None = None,
    restricted_regions: set[str] | None = None,
) -> tuple[bool, str, dict[str, str], str]:
    """Return (compliant, jurisdiction, required_headers, rejection_reason)."""
    lead = dict(lead_dict or {})
    country_hint = _country(lead.get("client_country") or lead.get("country"))
    geo = lead.get("geographic_metadata") or lead.get("geo") or {}
    geo_country = _country(geo.get("country_code") or geo.get("country")) if isinstance(geo, Mapping) else ""
    domain = _domain(lead)
    restricted = {_country(item) for item in (restricted_regions or DEFAULT_RESTRICTED)}
    region_values = {country_hint, geo_country, _country(lead.get("region"))}
    if region_values & restricted or any(x in str(lead.get("region", "")).upper() for x in {"CRIMEA", "DONETSK", "LUHANSK"}):
        return False, "RESTRICTED", {}, "SUPPRESS_COMPLIANCE_BLOCKED"

    jurisdiction = detect_jurisdiction(lead)
    if lead.get("right_to_be_forgotten") or lead.get("do_not_contact") or lead.get("suppressed"):
        return False, jurisdiction, {}, "SUPPRESS_COMPLIANCE_BLOCKED: privacy or suppression request"

    headers: dict[str, str] = {
        "From": f"{SENDER_EMAIL} ({SENDER_DOMAIN})",
        "List-Unsubscribe": "<mailto:unsubscribe@ummehiba.agency>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
    if jurisdiction == "US":
        address = (postal_address or os.getenv("BUSINESS_POSTAL_ADDRESS", "")).strip()
        if not address:
            return False, jurisdiction, headers, "BUSINESS_POSTAL_ADDRESS is required for US commercial email"
        headers["Business-Postal-Address"] = address
        subject = str(lead.get("subject", "")).strip().lower()
        if not subject or any(term in subject for term in ("re:", "fwd:", "urgent action", "account suspended", "invoice overdue")) and not lead.get("subject_is_truthful", False):
            return False, jurisdiction, headers, "Subject line is missing or potentially deceptive"
        if not lead.get("unsubscribe_functional", True):
            return False, jurisdiction, headers, "Functional unsubscribe mechanism is required"
        return True, jurisdiction, headers, ""

    if jurisdiction in {"UK", "EU"}:
        if lead.get("right_to_be_forgotten"):
            return False, jurisdiction, headers, "SUPPRESS_COMPLIANCE_BLOCKED: right to be forgotten"
        legal_basis = str(lead.get("legal_basis") or "").strip().lower()
        if jurisdiction == "EU":
            country_code = detect_country_code(lead)
            evidence_url = str(lead.get("eu_exception_evidence_url") or lead.get("eu_marketing_exception_evidence_url") or lead.get("eu_soft_opt_in_evidence_url") or "").strip()
            if country_code == "DE" and legal_basis == "de_uwg7_case_specific_presumed_consent":
                if (lead.get("eu_de_uwg7_presumed_consent_verified") is not True
                        or lead.get("corporate_subscriber_verified") is not True
                        or lead.get("business_role_relevance_confirmed") is not True
                        or not evidence_url.startswith(("https://", "http://"))):
                    return False, jurisdiction, headers, "Germany UWG §7 case-specific evidence is incomplete"
                try:
                    if float(lead.get("business_relevance_score", 0)) < 0.5:
                        return False, jurisdiction, headers, "Business relevance score must be at least 0.5"
                except (TypeError, ValueError):
                    return False, jurisdiction, headers, "Business relevance score must be at least 0.5"
                if not lead.get("unsubscribe_functional", False):
                    return False, jurisdiction, headers, "Functional unsubscribe mechanism is required"
                return True, jurisdiction, headers, ""
            if country_code in {"NL", "SE", "DK", "FI", "IE"} and legal_basis == "eu_existing_customer_soft_opt_in":
                if (lead.get("eu_soft_opt_in_verified") is not True
                        or lead.get("eu_existing_customer") is not True
                        or lead.get("eu_similar_products_or_services") is not True
                        or not evidence_url.startswith(("https://", "http://"))):
                    return False, jurisdiction, headers, "Existing-customer soft-opt-in evidence is incomplete"
                try:
                    if float(lead.get("business_relevance_score", 0)) < 0.5:
                        return False, jurisdiction, headers, "Business relevance score must be at least 0.5"
                except (TypeError, ValueError):
                    return False, jurisdiction, headers, "Business relevance score must be at least 0.5"
                if not lead.get("unsubscribe_functional", False):
                    return False, jurisdiction, headers, "Functional unsubscribe mechanism is required"
                return True, jurisdiction, headers, ""
            if country_code in {"FR", "IT", "ES", "PL"} and legal_basis != "consent":
                return False, jurisdiction, headers, "Explicit consent is required for this EU country"
            if country_code not in {"DE", "NL", "SE", "DK", "FI", "IE", "FR", "IT", "ES", "PL"} and legal_basis != "consent":
                return False, jurisdiction, headers, "EU country-specific review is required"
        if legal_basis != "consent":
            lia = str(lead.get("lia_basis") or lead.get("lia_documentation") or "").strip()
            if not lia:
                return False, jurisdiction, headers, "Documented B2B Legitimate Interest Assessment (LIA) is required"
            if lead.get("corporate_subscriber_verified") is not True:
                return False, jurisdiction, headers, "Verified corporate subscriber evidence is required for LIA outreach"
        email = str(lead.get("email") or "").strip().lower()
        founder_context = bool(lead.get("public_founder_context") or lead.get("public_business_context"))
        if email and _private_mailbox(email) and not founder_context and legal_basis != "consent":
            return False, jurisdiction, headers, "Private consumer mailbox lacks documented public founder/business context"
        if not lead.get("business_relevance_score") or float(lead.get("business_relevance_score", 0)) < 0.5:
            return False, jurisdiction, headers, "Business relevance score must be at least 0.5"
        if not lead.get("unsubscribe_functional", True):
            return False, jurisdiction, headers, "Functional unsubscribe mechanism is required"
        return True, jurisdiction, headers, ""

    if jurisdiction in {"CA", "AU"}:
        sender = str(lead.get("sender_identity") or f"{SENDER_EMAIL} / {SENDER_DOMAIN}")
        if SENDER_EMAIL not in sender or SENDER_DOMAIN not in sender:
            return False, jurisdiction, headers, "Required sender identification is missing"
        if not lead.get("unsubscribe_functional", False):
            return False, jurisdiction, headers, "Functional unsubscribe mechanism is required"
        legal_basis = str(lead.get("legal_basis") or "").strip().lower()
        if legal_basis != "consent":
            required_basis = "implied_consent_casl" if jurisdiction == "CA" else "inferred_consent_spam_act"
            if legal_basis != required_basis:
                return False, jurisdiction, headers, "Recorded jurisdiction-specific consent basis is missing"
            if lead.get("publicly_published") is not True or lead.get("no_unsolicited_statement") is not True:
                return False, jurisdiction, headers, "Publication and no-objection evidence must be recorded before dispatch"
            role_evidence = lead.get("business_role_relevance_evidence")
            if lead.get("business_role_relevance_confirmed") is not True or not role_evidence:
                return False, jurisdiction, headers, "Role relevance evidence must be recorded before dispatch"
        try:
            relevance = float(lead.get("business_relevance_score", 0))
        except (TypeError, ValueError):
            relevance = 0
        if relevance < 0.5:
            return False, jurisdiction, headers, "Business relevance score must be at least 0.5"
        headers["From"] = sender
        return True, jurisdiction, headers, ""

    # Unknown / unmapped jurisdictions must never inherit a permissive global rule.
    if jurisdiction == "GLOBAL":
        return False, jurisdiction, headers, "UNKNOWN_JURISDICTION_REVIEW_REQUIRED"
    if not lead.get("unsubscribe_functional", False):
        return False, jurisdiction, headers, "Country-specific review requires a functional unsubscribe mechanism"
    try:
        relevance = float(lead.get("business_relevance_score", 0))
    except (TypeError, ValueError):
        relevance = 0
    if relevance < 0.5:
        return False, jurisdiction, headers, "Global default requires documented business relevance >= 0.5"
    return True, jurisdiction, headers, ""

def write_compliance_audit(store: Any, *, lead_id: str, jurisdiction: str,
                           compliant: bool, lia_basis: str = "",
                           headers: Mapping[str, str] | None = None) -> None:
    """Persist a minimal audit snapshot through an injected database adapter."""
    record = {
        "lead_id": str(lead_id),
        "jurisdiction": str(jurisdiction),
        "compliance_status": "COMPLIANT" if compliant else "REJECTED",
        "lia_basis": str(lia_basis or "")[:4000],
        "headers_snapshot": dict(headers or {}),
    }
    store.table("compliance_audit_logs").insert(record).execute()
