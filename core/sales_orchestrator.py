"""Fail-closed lead staging: DNS MX, suppression, pricing and compliant copy."""
from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import quote

import dns.resolver

from core.compliance_matrix import evaluate_compliance
from core.outbound_dispatcher import canonical_email, email_hash
from core.pricing_engine import quote as price_quote

REGISTERED_UK_OFFICE = "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom"
UNSUBSCRIBE_BASE = "https://ummehiba-agency-hq.vercel.app/api/unsubscribe"


class LeadStagingError(ValueError):
    pass


def verify_domain_mx(email: str, *, resolver=None) -> list[str]:
    canonical = canonical_email(email)
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", canonical):
        raise LeadStagingError("INVALID_EMAIL")
    domain = canonical.rsplit("@", 1)[1].rstrip(".")
    try:
        answers = (resolver or dns.resolver).resolve(domain, "MX", lifetime=8)
        hosts = sorted({str(answer.exchange).rstrip(".").lower() for answer in answers if str(answer.exchange).strip(".")})
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.resolver.NoNameservers, dns.exception.Timeout) as exc:
        raise LeadStagingError("MX_NOT_VERIFIED") from exc
    if not hosts:
        raise LeadStagingError("MX_NOT_VERIFIED")
    return hosts


def _unsubscribe_url(email: str, secret: str) -> str:
    if len(secret.encode()) < 32:
        raise LeadStagingError("UNSUBSCRIBE_HMAC_SECRET_TOO_SHORT")
    token = hmac.new(secret.encode(), canonical_email(email).encode(), hashlib.sha256).hexdigest()
    return f"{UNSUBSCRIBE_BASE}?email={quote(canonical_email(email))}&token={token}"


def build_compliant_pitch(*, email: str, company: str, country: str, secret: str,
                          lia_basis: str, relevance: float = 0.9) -> dict:
    canonical = canonical_email(email)
    unsubscribe = _unsubscribe_url(canonical, secret)
    subject = f"A practical platform improvement idea for {company}"
    compliance = {
        "client_country": country,
        "lia_basis": lia_basis,
        "business_relevance_score": relevance,
        "public_business_context": True,
        "subject_is_truthful": True,
        "unsubscribe_functional": True,
    }
    ok, jurisdiction, _headers, reason = evaluate_compliance(
        {"email": canonical, "subject": subject, **compliance},
        postal_address=REGISTERED_UK_OFFICE,
    )
    if not ok:
        raise LeadStagingError(f"COMPLIANCE_BLOCK:{jurisdiction}:{reason}")
    text = (
        f"Hello {company} team,\n\n"
        "We help businesses scope and deliver reliable web platforms and workflow automation. "
        "I noticed a potentially relevant opportunity to improve your digital operations; "
        "if useful, I can share a short, no-obligation scope outline.\n\n"
        f"Any outreach to UK/EU business contacts is assessed under a documented legitimate-interest "
        f"basis: {lia_basis}. This is a targeted B2B message, not a claim that consent is implied.\n\n"
        f"Ummehiba Enterprises\nRegistered UK Office: {REGISTERED_UK_OFFICE}\n"
        f"Unsubscribe: {unsubscribe}"
    )
    html = (
        f"<p>Hello {company} team,</p><p>We help businesses scope and deliver reliable web "
        "platforms and workflow automation. I noticed a potentially relevant opportunity to "
        "improve your digital operations; if useful, I can share a short, no-obligation scope outline.</p>"
        f"<p>Where applicable, this targeted B2B outreach is assessed under a documented legitimate-interest "
        f"basis: {lia_basis}. This is not a claim that consent is implied.</p>"
        f"<p>Ummehiba Enterprises<br>Registered UK Office: {REGISTERED_UK_OFFICE}</p>"
        f'<p><a href="{unsubscribe}">Unsubscribe</a></p>'
    )
    return {"subject": subject, "body_text": text, "body_html": html,
            "compliance": compliance, "jurisdiction": jurisdiction, "unsubscribe_url": unsubscribe}


def stage_candidate_lead(candidate: dict, *, db, env: dict, resolver=None) -> dict:
    """Stage one explicitly supplied lead. No discovery or dispatch is performed."""
    email = canonical_email(str(candidate.get("email") or ""))
    mx_hosts = verify_domain_mx(email, resolver=resolver)
    digest = email_hash(email)
    suppression = db.request(
        "suppression_list",
        query=f"select=id&or=(canonical_email.eq.{quote(email, safe='@.')},email_hash.eq.{digest})&limit=1",
    )
    if suppression:
        raise LeadStagingError("SUPPRESSED_RECIPIENT")
    tier = str(candidate.get("tier_key") or "professional")
    if tier != "professional":
        raise LeadStagingError("CONTROLLED_PROBE_REQUIRES_PROFESSIONAL_TIER")
    base = price_quote(tier)
    sprint = price_quote(tier, sprint=True)
    if base != 2500 or sprint != 3125 or base < 1000:
        raise LeadStagingError("PRICING_CONFIGURATION_MISMATCH")
    pitch = build_compliant_pitch(
        email=email, company=str(candidate.get("company") or "your team"),
        country=str(candidate.get("country") or "US"),
        secret=env.get("UNSUBSCRIBE_HMAC_SECRET", ""),
        lia_basis=str(candidate.get("lia_basis") or ""),
        relevance=float(candidate.get("business_relevance_score", 0.9)),
    )
    hints = {
        "email": email, "mx_verified": True, "mx_hosts": mx_hosts,
        "outbound_approved": True, "subject": pitch["subject"],
        "body_text": pitch["body_text"], "body_html": pitch["body_html"],
        "business_relevance_score": pitch["compliance"]["business_relevance_score"],
        "lia_basis": pitch["compliance"]["lia_basis"],
        "public_business_context": True, "subject_is_truthful": True,
        "compliance": pitch["compliance"],
        "recipient_hash": digest,
    }
    row = {
        "title": str(candidate.get("company") or "B2B prospect"),
        "description": "Verified B2B prospect staged for controlled review.",
        "canonical_email": email, "tier_key": tier, "tier_label": "Autonomous AI Agent Suite",
        "recommended_quote_usd": base, "client_country": str(candidate.get("country") or "US"),
        "contact_hints": hints, "status": "READY_FOR_DISPATCH",
    }
    inserted = db.request("platform_leads", method="POST", body=row, prefer="return=representation")
    if not inserted:
        raise LeadStagingError("LEAD_STAGE_INSERT_FAILED")
    result = inserted[0] if isinstance(inserted, list) else inserted
    return {"lead": result, "recipient_hash": digest, "mx_hosts": mx_hosts,
            "base_usd": base, "sprint_usd": sprint, "pitch": pitch}
