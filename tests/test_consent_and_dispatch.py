"""Focused regression tests for consent-aware outbound lead compliance."""

import hashlib

import pytest

from core import lead_gatekeeper
from core.lead_gatekeeper import canonicalize_email, validate_lead_compliance


@pytest.fixture(autouse=True)
def mock_dns_mx(monkeypatch):
    """Keep compliance tests deterministic and independent of public DNS."""
    monkeypatch.setattr(lead_gatekeeper, "check_dns_mx", lambda domain: True)


def authorized_lead(**overrides):
    lead = {
        "email": "contact@example.com",
        "company": "Example Software Studio", "website": "https://example.com",
        "business_category": "software startup", "industry": "software startup", "employee_count": 8,
        "budget": 1500,
        "is_permission_verified": True,
        "consent_type": "explicit_opt_in",
        "consent_source": "unit-test",
        "consent_reference": "fixture://consent/001",
        "consent_granted_at": "2026-01-01T00:00:00Z",
        "unsubscribe_functional": True,
    }
    lead.update(overrides)
    return lead


def test_canonicalize_email():
    canon, digest = canonicalize_email("Test.User+promo@gmail.com")
    assert canon == "testuser@gmail.com"
    assert digest == hashlib.sha256(canon.encode("utf-8")).hexdigest()
    assert len(digest) == 64


def test_reject_unverified_consent():
    lead = authorized_lead(is_permission_verified=False, consent_type="")
    approved, reason = validate_lead_compliance(lead, set())
    assert approved is False
    assert reason == "PERMISSION_NOT_VERIFIED"


def test_reject_sub_floor_pricing():
    lead = authorized_lead(budget=500)
    approved, reason = validate_lead_compliance(lead, set())
    assert approved is False
    assert reason == "SUB_FLOOR_PRICE"


def test_approve_valid_consent_lead():
    approved, reason = validate_lead_compliance(authorized_lead(), set())
    assert approved is True
    assert reason == "APPROVED"


def test_reject_missing_consent_audit_fields():
    lead = authorized_lead(consent_reference="")
    approved, reason = validate_lead_compliance(lead, set())
    assert approved is False
    assert reason == "CONSENT_AUDIT_METADATA_INCOMPLETE"


def test_reject_suppressed_canonical_recipient():
    lead = authorized_lead(email="Test.User+promo@gmail.com")
    digest = hashlib.sha256(b"testuser@gmail.com").hexdigest()
    approved, reason = validate_lead_compliance(lead, {digest})
    assert approved is False
    assert reason == "SUPPRESSED"
