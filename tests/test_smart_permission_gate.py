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
        "email": email, "country": "UK", "source_reference": "https://example.co.uk/contact", "unsubscribe_functional": True,
        "public_business_context": True, "corporate_subscriber_verified": True,
        "corporate_registry_verified": True,
        "corporate_registry_url": "https://find-and-update.company-information.service.gov.uk/company/12345678",
        "corporate_registry_id": "12345678", "corporate_registry_name": "Example Limited",
        "corporate_registry_entity_type": "limited_company",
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
    with pytest.raises(PermissionGateError, match="CASL_CONSPICUOUS_PUBLICATION"):
        verify_permission(corporate_lia("info@example.ca", country="CA",
            source_reference="https://example.ca/contact"))


def test_unverified_public_source_or_corporate_status_fails_closed():
    row = corporate_lia(corporate_subscriber_verified=False, corporate_registry_verified=False,
                        corporate_registry_url="", corporate_registry_id="", corporate_registry_name="")
    with pytest.raises(PermissionGateError, match="CORPORATE_SUBSCRIBER_NOT_VERIFIED"):
        verify_permission(row)


def test_explicit_consent_is_independent_from_lia():
    row = {
        "email": "person@gmail.com", "is_permission_verified": True, "unsubscribe_functional": True,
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
    unverified = corporate_lia(source_reference="", corporate_registry_verified=False)
    assert validate_lead_compliance(unverified, set()) == (False, "PERMISSION_NOT_VERIFIED")


def test_generic_role_mailbox_and_mx_do_not_prove_corporate_subscriber():
    row = corporate_lia()
    row.update(corporate_registry_verified=False, corporate_registry_url="",
               corporate_registry_id="", corporate_registry_name="")
    with pytest.raises(PermissionGateError, match="CORPORATE_SUBSCRIBER_NOT_VERIFIED"):
        verify_permission(row)


def test_website_business_content_requires_entity_review_without_registry():
    row = corporate_lia()
    row.update(corporate_registry_verified=False, corporate_registry_url="",
               corporate_registry_id="", corporate_registry_name="",
               website_crawl_evidence={"business_content_verified": True, "proof_urls": ["https://example.co.uk/about"]})
    with pytest.raises(PermissionGateError, match="CORPORATE_SUBSCRIBER_NOT_VERIFIED"):
        verify_permission(row)


def test_personal_email_provider_never_counts_as_corporate_subscriber():
    row = corporate_lia("person@gmail.com")
    row.update(corporate_registry_verified=True)
    with pytest.raises(PermissionGateError, match="CONSENT_REQUIRED_SOLE_TRADER"):
        verify_permission(row)


def test_official_company_registry_evidence_verifies_corporate_subscriber():
    from core.lead_gatekeeper import verify_corporate_subscriber
    ok, reason = verify_corporate_subscriber(corporate_lia())
    assert ok is True
    assert reason == "OFFICIAL_CORPORATE_REGISTRY_VERIFIED"



def test_companies_house_api_verifies_active_limited_company(monkeypatch):
    import json
    from io import BytesIO
    from core import lead_gatekeeper

    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "company_status": "active",
                "type": "ltd",
                "company_name": "Example Limited",
            }).encode()

    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-api-key")
    monkeypatch.setattr(lead_gatekeeper, "urlopen", lambda _request, timeout: Response())
    row = corporate_lia()
    row.update(corporate_registry_verified=False,
               corporate_registry_id="12345678",
               corporate_registry_url="",
               corporate_registry_entity_type="")
    ok, reason = lead_gatekeeper.verify_corporate_subscriber(row)
    assert ok is True
    assert reason == "COMPANIES_HOUSE_ACTIVE_ENTITY_VERIFIED"
    assert row["corporate_subscriber_verified"] is True


def test_companies_house_inactive_entity_does_not_pass(monkeypatch):
    import json
    from core import lead_gatekeeper

    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({"company_status": "dissolved", "type": "ltd"}).encode()

    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-api-key")
    monkeypatch.setattr(lead_gatekeeper, "urlopen", lambda _request, timeout: Response())
    row = corporate_lia(corporate_registry_verified=False,
                        corporate_registry_id="12345678",
                        corporate_registry_url="")
    ok, _reason = lead_gatekeeper.verify_corporate_subscriber(row)
    assert ok is False



def test_us_business_lia_does_not_require_uk_corporate_subscriber_registry():
    row = corporate_lia("info@example.com", country="US")
    row.update(corporate_registry_verified=False, corporate_registry_url="",
               corporate_registry_id="", corporate_registry_name="")
    audit = verify_permission(row)
    assert audit["legal_basis"] == "can_spam_compliant"
    assert audit["jurisdiction"] == "US"



def test_us_can_spam_route_needs_us_business_context_not_domain_tld():
    row = corporate_lia("info@us-example.com", country="US")
    row.update(corporate_registry_verified=False, corporate_registry_url="",
               corporate_registry_id="", corporate_registry_name="")
    audit = verify_permission(row)
    assert audit["legal_basis"] == "can_spam_compliant"
    assert audit["consent_type"] == "not_required"
    assert audit["jurisdiction"] == "US"


def test_dot_com_alone_does_not_establish_us_jurisdiction():
    row = corporate_lia("info@us-example.com", country="UNKNOWN", client_country="UNKNOWN")
    row.update(country="UNKNOWN", client_country="UNKNOWN")
    with pytest.raises(PermissionGateError, match="UNKNOWN_JURISDICTION"):
        verify_permission(row)


def test_uk_lia_template_is_populated_and_audited():
    row = corporate_lia(lia_purpose="", lia_necessity="", lia_balancing="")
    audit = verify_permission(row)
    assert audit["legal_basis"] == "legitimate_interest_pecr"
    assert audit["lia_purpose"]
    assert audit["lia_necessity"]
    assert audit["lia_balancing"]
    assert audit["opt_out_included"] == "true"


def test_australia_publication_requires_no_objection_and_role_relevance():
    row = corporate_lia("sales@example.com.au", country="AU")
    row.update(publicly_published=True, no_unsolicited_statement=True,
               business_role_relevance_confirmed=True)
    audit = verify_permission(row)
    assert audit["legal_basis"] == "inferred_consent_spam_act"
    assert audit["consent_type"] == "inferred"


def test_australia_public_email_alone_does_not_pass():
    row = corporate_lia("sales@example.com.au", country="AU", publicly_published=True)
    with pytest.raises(PermissionGateError, match="AU_PUBLICATION_OR_NO_OBJECTION"):
        verify_permission(row)


def test_canada_conspicuous_publication_requires_no_objection_and_role_relevance():
    row = corporate_lia("sales@example.ca", country="CA")
    row.update(publicly_published=True, no_unsolicited_statement=True,
               business_role_relevance_confirmed=True)
    audit = verify_permission(row)
    assert audit["legal_basis"] == "implied_consent_casl"
    assert audit["consent_type"] == "implied"


def test_unknown_jurisdiction_fails_closed():
    row = corporate_lia("info@example.unknown", country="UNKNOWN", client_country="UNKNOWN")
    with pytest.raises(PermissionGateError, match="UNKNOWN_JURISDICTION"):
        verify_permission(row)
