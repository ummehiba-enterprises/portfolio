"""Fail-closed B2B permission and lawful-basis gate.

Consent and legitimate-interest evidence are distinct. Public availability alone
never creates consent or proves a corporate subscriber / LIA.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from urllib.parse import urlparse
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen

import dns.resolver
from core.compliance_matrix import detect_country_code, detect_jurisdiction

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
NON_COMMERCIAL_ROLE_MAILBOXES = frozenset({
    "legal", "dpa", "privacy", "dataprotection", "dispute", "dispute-notice",
    "abuse", "security", "postmaster", "billing", "invoices", "accounts-payable",
    "noreply", "no-reply", "donotreply", "do-not-reply", "dpo", "dataprotectionofficer",
    "privacyoffice", "support", "help", "customer-service", "customerservice",
    "letters", "editorial", "newsroom", "dmca", "copyright", "press",
    "careers", "jobs", "hr", "recruitment", "investorrelations", "online", "sports",
    "sportsplus", "community", "feedback", "subscriptions", "advertising", "advert",
    "media", "editor", "news", "androidhelp", "ipadhelp", "kindlehelp",
})

NON_COMMERCIAL_ROLE_MAILBOXES = frozenset({
    "legal", "dpa", "privacy", "dataprotection", "dispute", "dispute-notice",
    "abuse", "security", "postmaster", "billing", "invoices", "accounts-payable",
    "noreply", "no-reply", "donotreply", "do-not-reply", "dpo", "dataprotectionofficer",
    "privacyoffice", "support", "help", "customer-service", "customerservice",
    "letters", "editorial", "newsroom", "dmca", "copyright", "press",
    "careers", "jobs", "hr", "recruitment", "investorrelations", "online", "sports",
    "sportsplus", "community", "feedback", "subscriptions", "advertising", "advert",
    "media", "editor", "news", "androidhelp", "ipadhelp", "kindlehelp",
})

OUTREACH_ALLOWED_ROLE_MAILBOXES = frozenset({"owner", "founder", "director", "info", "hello", "contact"})
OUTREACH_BLOCKED_DOMAINS = frozenset({"mail.asana.com"})
OUTREACH_BLOCKED_LOCAL_PREFIXES = ("no-reply", "noreply", "donotreply", "do-not-reply", "billing", "accounts", "invoice", "invoices", "remittance")


def is_eligible_outreach_mailbox(email: str) -> bool:
    raw = str(email or "").strip().lower()
    if raw.count("@") != 1:
        return False
    local, domain = raw.rsplit("@", 1)
    if domain in PERSONAL_EMAIL_DOMAINS:
        return False
    if domain in OUTREACH_BLOCKED_DOMAINS or any(local.startswith(prefix) for prefix in OUTREACH_BLOCKED_LOCAL_PREFIXES):
        return False
    return re.sub(r"\d+$", "", local) in OUTREACH_ALLOWED_ROLE_MAILBOXES

SOLE_TRADER_LABELS = frozenset({"sole_trader", "sole trader", "freelancer", "freelance", "self_employed", "self-employed", "individual"})


class PermissionGateError(ValueError):
    """Raised when permission or lawful-basis evidence is missing or invalid."""

logger = logging.getLogger(__name__)


def _gate_reason_code(reason: str) -> str:
    value = str(reason or "").upper()
    if "EU_CONSENT" in value or value.startswith("EU_"):
        return "EU_CONSENT_REQUIRED"
    if value.startswith("AU_"):
        return "AU_NO_INFERRED_CONSENT"
    if value.startswith("CASL_") or value.startswith("CA_"):
        return "CA_NO_IMPLIED_CONSENT"
    if "MX" in value:
        return "MISSING_MX"
    if "SUPPRESS" in value:
        return "SUPPRESSED_DOMAIN"
    if "LEGAL_BASIS" in value:
        return "NO_LEGAL_BASIS"
    return "MISSING_PERMISSION_EVIDENCE"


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

    evidence = candidate.get("website_crawl_evidence")
    if isinstance(evidence, dict):
        evidence_domain = str(evidence.get("domain") or "").lower().removeprefix("www.")
        website_url = str(candidate.get("website") or "").strip()
        website_domain = (urlparse(website_url).hostname or "").lower().removeprefix("www.")
        markers = {str(item).lower().strip() for item in (evidence.get("legal_entity_markers") or [])}
        registration_numbers = [str(item).strip().upper() for item in (evidence.get("registration_numbers") or []) if str(item).strip()]
        entity_name = str(evidence.get("legal_entity_name") or "").strip()
        normalized_entity_name = re.sub(r"[^a-z0-9]", "", entity_name.lower())
        domain_stem = evidence_domain.split(".", 1)[0]
        name_matches_domain = bool(domain_stem and domain_stem in normalized_entity_name)
        recognized_legal_form = any(
            re.search(r"\b(ltd\.?|limited|plc|llp|limited company|private limited|public limited company)\b", marker, re.I)
            for marker in markers
        )
        same_official_domain = bool(
            evidence_domain and website_domain == evidence_domain
            and (domain == evidence_domain or domain.endswith("." + evidence_domain))
        )
        if recognized_legal_form and registration_numbers and entity_name and name_matches_domain and same_official_domain:
            # A legal-form declaration plus registration number on the same
            # official domain is accepted as documented corporate-subscriber
            # evidence when the registry API is unavailable. It is not recorded
            # as a Companies House registry verification or proof of active status.
            candidate["corporate_subscriber_verified"] = True
            candidate["corporate_evidence_type"] = "official_website_legal_declaration"
            candidate["corporate_evidence_source_url"] = (
                (evidence.get("contact_page_urls") or evidence.get("about_page_urls") or [website_url])[0]
            )
            return True, "OFFICIAL_WEBSITE_LEGAL_ENTITY_DECLARATION"
        return False, "WEBSITE_BUSINESS_EVIDENCE_REQUIRES_ENTITY_REVIEW"
    local = email.rsplit("@", 1)[0].split("+", 1)[0].lower()
    if local in GENERIC_MAILBOXES:
        return False, "GENERIC_MAILBOX_IS_NOT_ENTITY_PROOF"
    if check_dns_mx(domain):
        return False, "MX_AND_PUBLIC_DOMAIN_REQUIRE_ENTITY_REVIEW"
    return False, "CORPORATE_SUBSCRIBER_NOT_VERIFIED"


# Target-market qualification is separate from legal permission. Only verified
# size/revenue/public-company evidence can hard-disqualify a prospect.
TARGET_HIGH_TERMS = (
    "restaurant", "cafe", "clinic", "dentist", "medical practice", "salon",
    "beauty", "local shop", "retail store", "real estate agent", "estate agent",
    "law firm", "solicitor", "gym", "fitness studio", "plumber", "electrician",
    "roofer", "tradesperson", "small agency", "marketing agency", "design agency",
    "medical_dental", "property_real_estate", "local_services", "professional_services",
    "hospitality", "healthcare", "real estate", "property management",
    "limo service", "limousine", "memorial center", "monument", "stone engraving",
)
TARGET_MEDIUM_TERMS = (
    "startup", "start-up", "ecommerce", "e-commerce", "shopify", "consultant",
    "consultancy", "professional services", "software startup",
    "b2b_saas", "saas", "ecommerce", "e-commerce", "logistics_supply_chain",
    "it_services", "software_development", "cybersecurity",
    "ip phone services", "voip provider", "software development company",
)
TARGET_LOW_TERMS = (
    "bank", "banking", "insurance", "insurer", "government", "council", "energy supplier", "energy provider", "utility company",
    "municipality", "media", "newspaper", "publisher", "university", "college",
    "large technology", "telecommunications", "investment fund",
)
TARGET_BLOCKED_NAME_TERMS = ("asana", "octopus energy", "myob")
TARGET_BLOCKED_DOMAINS = frozenset({
    "starlingbank.com", "nytimes.com", "nypost.com", "barclays.com",
    "hsbc.com", "lloydsbank.com", "natwest.com", "santander.co.uk",
    "jpmorganchase.com", "chase.com", "bankofamerica.com", "wellsfargo.com",
    "citigroup.com", "goldmansachs.com", "morganstanley.com",
    "allianz.com", "aviva.com", "prudential.com", "aig.com",
    "asana.com", "octopus.energy", "octopusenergy.com", "myob.com",
    "shell.com", "bp.com", "edfenergy.com", "eonenergy.com", "centrica.com",
    "salesforce.com", "microsoft.com", "google.com", "amazon.com", "apple.com",
    "meta.com", "oracle.com", "ibm.com", "adobe.com", "servicenow.com",
})

def evaluate_target_market(candidate: dict[str, Any]) -> dict[str, Any]:
    """Score likely client fit; never infer a small company from missing data."""
    name = str(candidate.get("company") or candidate.get("company_name") or candidate.get("title") or "unknown").strip()
    website = str(candidate.get("website") or candidate.get("url") or "").strip()
    host = (urlparse(website).hostname or "").lower().removeprefix("www.")
    category = str(candidate.get("business_category") or candidate.get("industry") or candidate.get("niche") or "").strip().lower()
    evidence_text = " ".join(str(candidate.get(k) or "") for k in ("title", "snippet", "description", "about_text")).lower()
    text_value = " ".join((name.lower(), category, evidence_text, host))
    employee_value = candidate.get("employee_count", candidate.get("employees"))
    if employee_value is None:
        match = re.search(r"\b(?:employees?|team(?:\s+of)?|staff)\s*[:~\-]?\s*(\d{1,6})\b|\b(\d{1,6})\s+(?:employees?|staff)\b", text_value, re.I)
        if match:
            employee_value = next((v for v in match.groups() if v), None)
    try:
        employees = int(str(employee_value).replace(",", "")) if employee_value is not None else None
        if employees is not None and employees < 0:
            employees = None
    except (TypeError, ValueError):
        employees = None
    revenue_value = candidate.get("annual_revenue_usd", candidate.get("revenue_usd"))
    if revenue_value is None:
        revenue_match = re.search(r"\b(?:annual\s+)?revenue\s*(?:of|is|:|~)?\s*[$£€]?\s*(\d+(?:\.\d+)?)\s*(m|million|bn|billion)?\b|\b[$£€]\s*(\d+(?:\.\d+)?)\s*(m|million|bn|billion)\s+(?:annual\s+)?revenue\b", text_value, re.I)
        if revenue_match:
            amount = float(revenue_match.group(1) or revenue_match.group(3))
            unit = (revenue_match.group(2) or revenue_match.group(4) or "").lower()
            revenue_value = amount * (1_000_000_000 if unit in {"bn", "billion"} else 1_000_000 if unit in {"m", "million"} else 1)
    try:
        revenue = float(revenue_value) if revenue_value is not None else None
    except (TypeError, ValueError):
        revenue = None
    sic = str(candidate.get("sic_code") or candidate.get("sic") or "").strip()
    public_company = candidate.get("publicly_traded") is True or candidate.get("public_company") is True or bool(candidate.get("stock_ticker"))
    blocked_domain = any(host == d or host.endswith("." + d) for d in TARGET_BLOCKED_DOMAINS)
    blocked_name = any(term in text_value for term in TARGET_BLOCKED_NAME_TERMS)
    regulated_or_excluded = any(term in text_value for term in TARGET_LOW_TERMS)
    high = any(term in text_value for term in TARGET_HIGH_TERMS)
    medium = any(term in text_value for term in TARGET_MEDIUM_TERMS)
    # SIC 55-56 accommodation/food, 86 human health, 93 sports,
    # 68 property, 69-75 professional services, 95-96 personal services.
    sic_prefix = sic[:2] if sic else ""
    if sic_prefix in {"55", "56", "68", "69", "70", "71", "73", "74", "75", "86", "93", "95", "96"}:
        high = True
    if sic_prefix in {"62", "63", "64", "65", "66", "78"}:
        medium = True
    reasons = []
    if blocked_domain or blocked_name:
        reasons.append("BLOCKLISTED_MAJOR_ENTERPRISE")
    if public_company:
        reasons.append("PUBLICLY_TRADED_COMPANY")
    if regulated_or_excluded:
        reasons.append("EXCLUDED_INDUSTRY")
    if employees is None:
        reasons.append("EMPLOYEE_COUNT_UNVERIFIED")
    elif employees < 1:
        reasons.append("EMPLOYEE_COUNT_OUTSIDE_TARGET_BAND")
    elif employees > 50:
        reasons.append("EMPLOYEES_OUTSIDE_TARGET_BAND" if employees < 100 else "EMPLOYEES_100_PLUS")
    if revenue is not None and revenue >= 5_000_000:
        reasons.append("REVENUE_5M_PLUS")
    # Unknown company size is a research uncertainty, not proof of a large
    # enterprise. Keep strong-fit prospects in the qualified pool while retaining
    # the explicit unknown marker. Verified out-of-band size/revenue remains a hard block.
    hard_reasons = [reason for reason in reasons if reason != "EMPLOYEE_COUNT_UNVERIFIED"]
    hard_block = bool(hard_reasons)
    score = "low" if hard_block or not (high or medium) else ("high" if high else "medium")
    if employees is None:
        size_status = "unknown"
    elif employees <= 50:
        size_status = "target"
    elif employees < 100:
        size_status = "outside_target_band"
    else:
        size_status = "disqualified"
    logger.info("[TARGET SCORE] company=%s employees=%s industry=%s score=%s size_status=%s revenue_usd=%s reasons=%s",
                name[:120], employees if employees is not None else "unknown",
                category or "unknown", score, size_status,
                revenue if revenue is not None else "unknown", ",".join(reasons) or "none")
    return {
        "target_score": score, "target_match": not hard_block and score != "low" and size_status in {"target", "unknown"},
        "target_hard_block": hard_block, "target_reasons": reasons,
        "employee_count": employees, "employee_size_status": size_status,
        "annual_revenue_usd": revenue, "industry": category or "unknown",
        "publicly_traded": public_company,
    }




def _has_evidence_backed_role_relevance(candidate: dict[str, Any]) -> bool:
    """Require persisted, same-site evidence; a legacy boolean or mailbox name is insufficient."""
    evidence = candidate.get("business_role_relevance_evidence")
    if not isinstance(evidence, dict):
        return False
    if not all(evidence.get(key) is True for key in (
        "category_match", "published_business_contact", "no_unsolicited_statement"
    )):
        return False
    source_url = str(evidence.get("source_url") or "").strip()
    website_url = str(candidate.get("website") or candidate.get("domain") or "").strip()
    if not source_url.startswith(("https://", "http://")):
        return False
    if website_url and "://" not in website_url:
        website_url = "https://" + website_url
    source_host = (urlparse(source_url).hostname or "").lower().removeprefix("www.")
    website_host = (urlparse(website_url).hostname or "").lower().removeprefix("www.")
    return bool(source_host and website_host and source_host == website_host)


def _valid_timestamp(value: str) -> str:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None or stamp > datetime.now(timezone.utc):
            raise ValueError("invalid timestamp")
        return stamp.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError) as exc:
        raise PermissionGateError("INVALID_CONSENT_TIMESTAMP") from exc


def verify_permission(candidate: dict[str, Any]) -> dict[str, str]:
    """Apply jurisdiction-specific permission rules and return a complete audit record."""
    email = str(candidate.get("email") or "").strip().lower()
    if email.count("@") == 1:
        local_part = email.rsplit("@", 1)[0].split("+", 1)[0].lower()
        role_parts = [part for part in re.split(r"[^a-z0-9]+", local_part) if part]
        if (
            local_part in NON_COMMERCIAL_ROLE_MAILBOXES
            or any(part in NON_COMMERCIAL_ROLE_MAILBOXES for part in role_parts)
            or local_part.endswith(("help", "support", "service"))
        ):
            raise PermissionGateError("NON_COMMERCIAL_ROLE_MAILBOX")
    email_type = classify_email_type(email, candidate.get("business_type") or candidate.get("entity_type"))
    jurisdiction_input = dict(candidate)
    if not jurisdiction_input.get("domain"):
        jurisdiction_input["domain"] = candidate.get("website") or (email.rsplit("@", 1)[-1] if "@" in email else "")
    jurisdiction = detect_jurisdiction(jurisdiction_input)
    source_url = str(candidate.get("source_reference") or candidate.get("public_source_url") or "").strip()
    if candidate.get("unsubscribe_functional") is not True:
        raise PermissionGateError("OPT_OUT_NOT_VERIFIED")
    email_domain = email.rsplit("@", 1)[-1] if "@" in email else ""
    if email_domain in PERSONAL_EMAIL_DOMAINS:
        raise PermissionGateError("PERSONAL_EMAIL_PROVIDER")
    if email_type == "sole_trader" and candidate.get("is_permission_verified") is not True:
        raise PermissionGateError("CONSENT_REQUIRED_SOLE_TRADER")

    # Explicit permission remains a separate, fully evidenced route.
    if candidate.get("is_permission_verified") is True:
        consent_type = str(candidate.get("consent_type") or "").strip().lower()
        source = str(candidate.get("consent_source") or "").strip()
        reference = str(candidate.get("consent_reference") or "").strip()
        granted_at = str(candidate.get("consent_granted_at") or "").strip()
        if consent_type not in VALID_CONSENT_TYPES:
            raise PermissionGateError("INVALID_CONSENT_TYPE")
        if not source or not reference or not granted_at:
            raise PermissionGateError("CONSENT_AUDIT_METADATA_INCOMPLETE")
        source_url = source_url or reference
        return {
            "legal_basis": "consent", "consent_type": consent_type,
            "consent_source": source, "consent_reference": reference,
            "consent_granted_at": _valid_timestamp(granted_at),
            "jurisdiction": jurisdiction, "email_type": email_type,
            "source_url": source_url, "opt_out_included": "true",
            "lia_recorded": "false", "transparency_notice_required": "false",
        }

    if not source_url.startswith(("https://", "http://")):
        raise PermissionGateError("PERMISSION_NOT_VERIFIED")
    if candidate.get("public_business_context") is not True:
        raise PermissionGateError("PERMISSION_NOT_VERIFIED")
    relevance = candidate.get("business_relevance_score") or (candidate.get("compliance") or {}).get("business_relevance_score") or 0
    try:
        relevant = float(relevance) >= 0.5
    except (TypeError, ValueError):
        relevant = False
    if not relevant:
        raise PermissionGateError("BUSINESS_RELEVANCE_TOO_LOW")

    if jurisdiction == "US":
        # CAN-SPAM has no opt-in requirement, including B2B. Geographic
        # jurisdiction must come from business evidence/country, not .com alone.
        if email.rsplit("@", 1)[-1] in PERSONAL_EMAIL_DOMAINS:
            raise PermissionGateError("PERSONAL_EMAIL_PROVIDER")
        return {
            "legal_basis": "can_spam_compliant", "consent_type": "not_required",
            "jurisdiction": "US", "email_type": email_type,
            "source_url": source_url, "opt_out_included": "true",
            "lia_recorded": "false", "transparency_notice_required": "false",
        }

    if jurisdiction == "UK":
        corporate_verified, corporate_reason = verify_corporate_subscriber(candidate)
        if not corporate_verified:
            raise PermissionGateError("CORPORATE_SUBSCRIBER_NOT_VERIFIED:" + corporate_reason)
        candidate["corporate_subscriber_verified"] = True
        # Populate a documented baseline assessment when none was supplied.
        # The assessment is still tied to the source, relevance and actual contact.
        purpose = str(candidate.get("lia_purpose") or "Relevant B2B software development services").strip()
        necessity = str(candidate.get("lia_necessity") or "The published business contact is the available direct professional channel for this relevant enquiry").strip()
        balancing = str(candidate.get("lia_balancing") or "Single relevant business message, sender identity and opt-out included; no sensitive personal data used").strip()
        lia_source = str(candidate.get("lia_source_url") or source_url).strip()
        if not lia_source.startswith(("https://", "http://")):
            raise PermissionGateError("LIA_DOCUMENTATION_INCOMPLETE")
        candidate.update({"lia_purpose": purpose, "lia_necessity": necessity, "lia_balancing": balancing})
        return {
            "legal_basis": "legitimate_interest_pecr", "consent_type": "not_required",
            "jurisdiction": "UK", "email_type": email_type,
            "lia_purpose": purpose[:1000], "lia_necessity": necessity[:1000],
            "lia_balancing": balancing[:1000], "lia_source_url": lia_source[:1000],
            "source_url": source_url, "opt_out_included": "true",
            "lia_recorded": "true",
            "transparency_notice_required": "true" if email_type == "corporate_personal" else "false",
        }

    if jurisdiction == "AU":
        if candidate.get("publicly_published") is not True or candidate.get("no_unsolicited_statement") is not True:
            raise PermissionGateError("AU_PUBLICATION_OR_NO_OBJECTION_EVIDENCE_MISSING")
        if candidate.get("business_role_relevance_confirmed") is not True or not _has_evidence_backed_role_relevance(candidate):
            raise PermissionGateError("AU_ROLE_RELEVANCE_NOT_CONFIRMED")
        return {
            "legal_basis": "inferred_consent_spam_act", "consent_type": "inferred",
            "jurisdiction": "AU", "email_type": email_type,
            "source_url": source_url, "consent_source": "public_business_publication",
            "consent_reference": source_url, "opt_out_included": "true",
            "lia_recorded": "false", "transparency_notice_required": "false",
        }

    if jurisdiction == "CA":
        if candidate.get("publicly_published") is not True or candidate.get("no_unsolicited_statement") is not True:
            raise PermissionGateError("CASL_CONSPICUOUS_PUBLICATION_OR_NO_OBJECTION_MISSING")
        if candidate.get("business_role_relevance_confirmed") is not True or not _has_evidence_backed_role_relevance(candidate):
            raise PermissionGateError("CASL_ROLE_RELEVANCE_NOT_CONFIRMED")
        return {
            "legal_basis": "implied_consent_casl", "consent_type": "implied",
            "jurisdiction": "CA", "email_type": email_type,
            "source_url": source_url, "consent_source": "conspicuous_publication",
            "consent_reference": source_url, "opt_out_included": "true",
            "lia_recorded": "false", "transparency_notice_required": "false",
        }

    if jurisdiction == "EU":
        country_code = detect_country_code(jurisdiction_input)
        if country_code in {"FR", "IT", "ES", "PL"}:
            raise PermissionGateError("EU_CONSENT_REQUIRED:" + country_code)
        if country_code == "DE":
            # UWG §7 presumed consent is fact-specific, not a blanket B2B
            # legitimate-interest exemption. Require a recorded, case-specific
            # assessment and evidence before this route can pass.
            evidence_url = str(candidate.get("eu_marketing_exception_evidence_url") or "").strip()
            if (candidate.get("eu_de_uwg7_presumed_consent_verified") is not True
                    or candidate.get("corporate_subscriber_verified") is not True
                    or candidate.get("business_role_relevance_confirmed") is not True
                    or not evidence_url.startswith(("https://", "http://"))):
                raise PermissionGateError("DE_UWG7_CASE_SPECIFIC_PRESUMED_CONSENT_NOT_DOCUMENTED")
            return {
                "legal_basis": "de_uwg7_case_specific_presumed_consent",
                "consent_type": "not_required", "jurisdiction": "EU",
                "country_code": "DE", "email_type": email_type,
                "source_url": source_url, "eu_exception_evidence_url": evidence_url,
                "opt_out_included": "true", "lia_recorded": "false",
                "transparency_notice_required": "true",
            }
        if country_code in {"NL", "SE", "DK", "FI", "IE"}:
            # These are not general cold-email exemptions. Permit only a
            # documented existing-customer soft-opt-in meeting local conditions.
            evidence_url = str(candidate.get("eu_soft_opt_in_evidence_url") or "").strip()
            if (candidate.get("eu_soft_opt_in_verified") is not True
                    or candidate.get("eu_existing_customer") is not True
                    or candidate.get("eu_similar_products_or_services") is not True
                    or not evidence_url.startswith(("https://", "http://"))):
                raise PermissionGateError("EU_SOFT_OPT_IN_CONDITIONS_NOT_DOCUMENTED:" + country_code)
            return {
                "legal_basis": "eu_existing_customer_soft_opt_in",
                "consent_type": "soft_opt_in", "jurisdiction": "EU",
                "country_code": country_code, "email_type": email_type,
                "source_url": source_url, "eu_exception_evidence_url": evidence_url,
                "opt_out_included": "true", "lia_recorded": "false",
                "transparency_notice_required": "true",
            }
        raise PermissionGateError("EU_COUNTRY_OR_RULE_REVIEW_REQUIRED:" + (country_code or "UNKNOWN"))
    if jurisdiction == "GLOBAL":
        raise PermissionGateError("UNKNOWN_JURISDICTION_REVIEW_REQUIRED")
    # Pakistan, India and other non-covered countries remain fail-closed until
    # a country-specific rule set has been reviewed and encoded.
    raise PermissionGateError("COUNTRY_SPECIFIC_REVIEW_REQUIRED:" + jurisdiction)


def validate_lead_compliance(lead: dict[str, Any], suppression_set: set[str]) -> tuple[bool, str]:
    email = str(lead.get("email") or "").strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return False, "INVALID_EMAIL_SYNTAX"
    canonical, recipient_hash = canonicalize_email(email)
    if not canonical:
        return False, "INVALID_EMAIL_SYNTAX"
    normalized = {str(item).strip().lower() for item in suppression_set}
    domain = canonical.rsplit("@", 1)[1]
    if recipient_hash in normalized or canonical in normalized:
        logger.info("[GATEKEEPER REJECT] domain=%s email_present=true jurisdiction=%s legal_basis=%s reason=SUPPRESSED_DOMAIN",
                    domain, detect_jurisdiction(lead), lead.get("legal_basis") or "NONE")
        return False, "SUPPRESSED"

    # Suppression always takes precedence over all other qualification reasons.
    if not is_eligible_outreach_mailbox(canonical):
        return False, "NON_COMMERCIAL_ROLE_MAILBOX"
    target = evaluate_target_market(lead)
    if target["target_hard_block"] or not target["target_match"]:
        return False, "TARGET_MARKET_DISQUALIFIED:" + ",".join(target["target_reasons"] or ["TARGET_INDUSTRY_LOW"])

    mx_hosts = lead.get("mx_hosts")
    mx_preverified = lead.get("mx_verified") is True and isinstance(mx_hosts, (list, tuple)) and bool(mx_hosts)
    if mx_preverified:
        logger.info("[GATEKEEPER] domain=%s MX pre-verified at staging hosts=%s", domain, list(mx_hosts))
    elif not check_dns_mx(domain):
        logger.info("[GATEKEEPER REJECT] domain=%s email_present=true jurisdiction=%s legal_basis=%s reason=MISSING_MX",
                    domain, detect_jurisdiction(lead), lead.get("legal_basis") or "NONE")
        return False, "INVALID_MX"
    else:
        logger.info("[GATEKEEPER] domain=%s MX verified during dispatch fallback", domain)
    price = lead.get("target_budget", lead.get("budget"))
    try:
        if price is None or float(price) < 1000:
            return False, "SUB_FLOOR_PRICE"
    except (TypeError, ValueError):
        return False, "SUB_FLOOR_PRICE"
    try:
        verify_permission(lead)
    except PermissionGateError as exc:
        reason = str(exc)
        domain = email.rsplit("@", 1)[-1] if "@" in email else str(lead.get("domain") or "")
        jurisdiction = detect_jurisdiction(lead)
        basis = str(lead.get("legal_basis") or "")
        logger.info("[GATEKEEPER REJECT] domain=%s email_present=%s jurisdiction=%s legal_basis=%s reason=%s detail=%s",
                    domain or "UNKNOWN", bool(email), jurisdiction, basis or "NONE",
                    _gate_reason_code(reason), reason)
        return False, reason
    return True, "APPROVED"
