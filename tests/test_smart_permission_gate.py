import hashlib

import pytest

from core import lead_gatekeeper
from core.lead_gatekeeper import (
    PermissionGateError, classify_email_type, verify_permission,
    validate_lead_compliance,
)
from core.prospect_research_queue import is_blocked_domain, persist_research_prospects


@pytest.fixture(autouse=True)
def mock_mx(monkeypatch):
    monkeypatch.setattr(lead_gatekeeper, "check_dns_mx", lambda _domain: True)


def corporate_lia(email="info@example.co.uk", **overrides):
    row = {
        "email": email, "country": "UK", "source_reference": "https://example.co.uk/contact",
        "public_business_context": True, "corporate_subscriber_verified": True,
        "business_relevance_score": 0.9,
        "lia_purpose": "B2B software development services outreach",
        "lia_necessity": "The published business email is the available direct professional contact channel",
        "lia_balancing": "One personalized email, clear opt-out, no sensitive data",
        "budget": 1500,
    }
    row.update(overrides)
    return row


def test_classifies_generic_and_personal_corporate_mailboxes():
    assert classify_email_type("info@example.co.uk") == "corporate_generic"
    assert classify_email_type("jane.doe@example.co.uk") == "corporate_personal"
    assert classify_email_type("owner@gmail.com") == "sole_trader"


def test_legitimate_interest_requires_public_corporate_evidence_and_lia():
    audit = verify_permission(corporate_lia())
    assert audit["legal_basis"] == "legitimate_interest"
    assert audit["jurisdiction"] == "UK"
    assert audit["email_type"] == "corporate_generic"
    assert audit["lia_recorded"] == "true"


def test_named_corporate_email_requires_transparency_notice_in_audit():
    audit = verify_permission(corporate_lia("jane.doe@example.co.uk"))
    assert audit["email_type"] == "corporate_personal"
    assert audit["transparency_notice_required"] == "true"


def test_personal_mailbox_requires_explicit_consent():
    with pytest.raises(PermissionGateError, match="CONSENT_REQUIRED_SOLE_TRADER"):
        verify_permission(corporate_lia("owner@gmail.com"))


def test_declared_freelancer_with_business_domain_still_requires_consent():
    row = corporate_lia("owner@smallbusiness.co.uk", business_type="freelancer")
    with pytest.raises(PermissionGateError, match="CONSENT_REQUIRED_SOLE_TRADER"):
        verify_permission(row)


def test_canada_does_not_get_blanket_legitimate_interest_route():
    with pytest.raises(PermissionGateError, match="CONSENT_REQUIRED_CASL"):
        verify_permission(corporate_lia("info@example.ca", country="CA",
            source_reference="https://example.ca/contact"))


def test_unverified_public_source_or_corporate_status_fails_closed():
    with pytest.raises(PermissionGateError, match="CORPORATE_SUBSCRIBER_NOT_VERIFIED"):
        verify_permission(corporate_lia(corporate_subscriber_verified=False))


def test_explicit_consent_is_independent_from_lia():
    row = {
        "email": "person@gmail.com", "is_permission_verified": True,
        "consent_type": "explicit_opt_in", "consent_source": "signed opt-in form",
        "consent_reference": "https://example.test/consent/1",
        "consent_granted_at": "2026-01-01T00:00:00Z",
    }
    audit = verify_permission(row)
    assert audit["legal_basis"] == "consent"
    assert audit["email_type"] == "sole_trader"
    assert audit["lia_recorded"] == "false"


def test_blocklist_matches_root_and_subdomains_but_not_lookalikes():
    assert is_blocked_domain("doubleclick.net")
    assert is_blocked_domain("stats.doubleclick.net")
    assert is_blocked_domain("www.google-analytics.com")
    assert not is_blocked_domain("notdoubleclick.net")
    assert not is_blocked_domain("realbusiness.com")


def test_research_queue_does_not_persist_blocked_domains():
    class DB:
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            return []
    db = DB()
    assert persist_research_prospects(db, [{
        "title": "Tracking host", "url": "https://stats.doubleclick.net",
        "source": "seed_catalog",
    }]) == 0


def test_validation_returns_exact_suppression_and_permission_codes():
    row = corporate_lia()
    digest = hashlib.sha256(b"info@example.co.uk").hexdigest()
    assert validate_lead_compliance(row, {digest}) == (False, "SUPPRESSED")
    unverified = corporate_lia(source_reference="")
    assert validate_lead_compliance(unverified, set()) == (False, "PERMISSION_NOT_VERIFIED")
