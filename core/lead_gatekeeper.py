"""Compliance and validation gatekeeper for outbound B2B leads.

Enforces email syntax, DNS MX, canonical SHA-256 suppression, auditable
permission metadata, and the USD 1,000 minimum pricing floor.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

import dns.resolver

# Legitimate interest is a separate legal basis, not a consent type. It must
# be assessed by the jurisdiction-specific compliance matrix, not this gate.
VALID_CONSENT_TYPES = frozenset({
    "explicit_opt_in",
    "direct_business_inquiry",
    "written_permission",
    "authorized_seed_test",
    "internal_authorized_test",
})


class PermissionGateError(ValueError):
    """Raised when permission evidence is missing or invalid."""


def sandbox_consent_metadata(reference: str = "pytest://sandbox/authorized-fixture") -> dict[str, Any]:
    """Synthetic consent metadata for isolated test fixtures only.

    This helper is deliberately unavailable to normal application/runtime
    processes. Production discovery must carry independently verifiable
    permission evidence and can never inherit this fixture.
    """
    import os

    if not os.environ.get("PYTEST_CURRENT_TEST"):
        raise PermissionGateError("SANDBOX_CONSENT_TEST_CONTEXT_REQUIRED")
    return {
        "is_permission_verified": True,
        "consent_type": "internal_authorized_test",
        "consent_source": "isolated pytest sandbox fixture",
        "consent_reference": reference,
        "consent_granted_at": "2026-01-01T00:00:00+00:00",
    }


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
    """Return true only when the domain publishes at least one MX record."""
    try:
        answers = dns.resolver.resolve(domain.rstrip("."), "MX", lifetime=3.5)
        return len(answers) > 0
    except Exception:
        return False


def verify_permission(candidate: dict[str, Any]) -> dict[str, str]:
    """Validate permission evidence and return normalized audit metadata."""
    if candidate.get("is_permission_verified") is not True:
        raise PermissionGateError("PERMISSION_NOT_VERIFIED")

    consent_type = str(candidate.get("consent_type") or "").strip().lower()
    if consent_type not in VALID_CONSENT_TYPES:
        raise PermissionGateError("INVALID_CONSENT_TYPE")

    source = str(candidate.get("consent_source") or "").strip()
    reference = str(candidate.get("consent_reference") or "").strip()
    granted_at = str(candidate.get("consent_granted_at") or "").strip()
    if not source or not reference or not granted_at:
        raise PermissionGateError("CONSENT_AUDIT_METADATA_INCOMPLETE")

    try:
        stamp = datetime.fromisoformat(granted_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("timezone required")
        if stamp > datetime.now(timezone.utc):
            raise ValueError("future timestamp")
    except ValueError as exc:
        raise PermissionGateError("INVALID_CONSENT_TIMESTAMP") from exc

    return {
        "consent_type": consent_type,
        "consent_source": source,
        "consent_reference": reference,
        "consent_granted_at": stamp.astimezone(timezone.utc).isoformat(),
    }


def validate_lead_compliance(
    lead: dict[str, Any], suppression_set: set[str]
) -> tuple[bool, str]:
    """Validate one lead; return (approved, stable reason code)."""
    email = str(lead.get("email") or "")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip()):
        return False, "INVALID_EMAIL_SYNTAX"

    canonical, recipient_hash = canonicalize_email(email)
    if not canonical:
        return False, "INVALID_EMAIL_SYNTAX"

    normalized_suppression = {str(item).strip().lower() for item in suppression_set}
    if recipient_hash.lower() in normalized_suppression or canonical in normalized_suppression:
        return False, "SUPPRESSED_RECIPIENT"

    domain = canonical.rsplit("@", 1)[1]
    if not check_dns_mx(domain):
        return False, "DNS_MX_FAILED"

    price = lead.get("target_budget")
    if price is None:
        price = lead.get("budget")
    try:
        if price is None or float(price) < 1000:
            return False, "SUB_FLOOR_PRICE"
    except (TypeError, ValueError):
        return False, "SUB_FLOOR_PRICE"

    try:
        verify_permission(lead)
    except PermissionGateError:
        return False, "CONSENT_UNVERIFIED"

    return True, "APPROVED"
