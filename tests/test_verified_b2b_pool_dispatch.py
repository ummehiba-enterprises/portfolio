from datetime import datetime, timezone

import pytest

@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda _domain: True)


from core.lead_gatekeeper import PermissionGateError, verify_permission
from core.outbound_dispatcher import dispatch_batch, email_hash
from core.sales_orchestrator import stage_candidate_lead


def permission(email="info@example.com"):
    return {
        "email": email, "company": "Example Commercial Ltd", "website": "https://example.com",
        "business_category": "software startup", "industry": "software startup", "employee_count": 8, "country": "US", "unsubscribe_functional": True,
        "source_reference": "https://example.com/contact",
        "public_business_context": True, "corporate_subscriber_verified": True,
        "business_relevance_score": 0.95,
        "legal_basis": "legitimate_interest",
        "lia_purpose": "B2B software development services outreach",
        "lia_necessity": "Published business email is the available direct professional contact channel",
        "lia_balancing": "One personalized message, opt-out included, no sensitive data",
    }


class FakeDB:
    def __init__(self, duplicate=False):
        self.rows = []
        self.duplicate = duplicate

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "public_contact_rate_limits":
            return []
        if table == "platform_leads":
            if method == "POST":
                self.rows.append(body)
                return [dict(body, id="lead-test-1")]
            if method == "PATCH":
                return [body]
            return []
        if table == "outbound_delivery_ledger":
            if method == "GET" and "recipient_hash=eq." in query:
                return [{"id": "old"}] if self.duplicate else []
            if method == "GET" and "status=in.(DELIVERED,HARD_BOUNCED)" in query:
                return []
            if method == "GET":
                return []
            if method == "POST":
                self.rows.append(body)
                return [body]
            if method == "PATCH":
                self.rows.append(body)
                return [body]
        raise AssertionError(table)


def candidate(email="info@example.com"):
    return {
        "email": email,
        "company": "Example Commercial Ltd",
        "country": "US",
        "tier_key": "professional",
        "business_relevance_score": 0.95,
        **permission(email),
    }


def dispatch_env():
    return {
        "ENABLE_AUTONOMOUS_OUTREACH": "true",
        "OUTBOUND_DISPATCHER_READY": "true",
        "PUBLIC_SITE_URL": "https://example.test",
        "UNSUBSCRIBE_HMAC_SECRET": "s" * 40,
        "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, UK",
        "RESEND_API_KEY": "re_test",
        "RESEND_FROM_EMAIL": "contact@ummehiba.agency",
    }


def dispatch_candidate(email="info@example.com"):
    return {
        "lead_id": "lead-1",
        "campaign_key": "lead-1",
        "email": email, "company": "Example Commercial Ltd", "website": "https://example.com",
        "business_category": "software startup", "industry": "software startup", "employee_count": 8,
        "tier_label": "Autonomous AI Agent Suite",
        "target_budget": 2200,
        "subject": "A relevant platform proposal",
        "text": "Authorized test message",
        "html": "<p>Authorized test message</p>",
        "mx_verified": True,
        "outbound_approved": True,
        "country": "US", "source_reference": "https://example.com/contact",
        "public_business_context": True, "corporate_subscriber_verified": True,
        "legal_basis": "legitimate_interest",
        "lia_purpose": "B2B software development services outreach",
        "lia_necessity": "Published business email is the available direct professional contact channel",
        "lia_balancing": "One personalized message, opt-out included, no sensitive data",
        "compliance": {
            "client_country": "US", "legal_basis": "legitimate_interest",
            "corporate_subscriber_verified": True,
            "business_relevance_score": 0.95, "subject_is_truthful": True,
        },
    }


def test_permission_gate_accepts_documented_lia_and_rejects_unverified_personal_mailbox():
    assert verify_permission(permission())["legal_basis"] == "can_spam_compliant"
    with pytest.raises(PermissionGateError, match="PERSONAL_EMAIL_PROVIDER"):
        verify_permission({"email": "owner@gmail.com", "country": "US", "unsubscribe_functional": True,
            "source_reference": "https://example.com/contact", "public_business_context": True})


def test_catalyst_staging_enforces_mx_and_1000_floor(monkeypatch):
    import core.sales_orchestrator as staging
    monkeypatch.setattr(staging, "verify_domain_mx", lambda email, resolver=None: ["mx.example.com"])
    db = FakeDB()
    result = stage_candidate_lead(candidate(), db=db, env={"UNSUBSCRIBE_HMAC_SECRET": "s" * 40})
    assert result["base_usd"] >= 1000
    assert db.rows[0]["status"] == "READY_FOR_DISPATCH"
    assert db.rows[0]["contact_hints"]["legal_basis"] == "can_spam_compliant"
    assert db.rows[0]["contact_hints"]["lia_recorded"] == "false"
    assert "is_permission_verified" not in db.rows[0]["contact_hints"]


def test_dispatcher_sends_only_permission_verified_and_waits_120_seconds():
    db = FakeDB()
    waits = []
    sent = []
    result = dispatch_batch(
        [dispatch_candidate("info@one.example.com"), dispatch_candidate("info@two.example.com")],
        db=db,
        env=dispatch_env(),
        mailer=lambda lead, headers, env: (sent.append(lead["email"]) or "resend-test-id"),
        sleep=waits.append,
    )
    assert result["sent"] == 2
    assert len(sent) == 2
    assert waits == [120]


def test_duplicate_recipient_in_delivery_ledger_is_dropped():
    db = FakeDB(duplicate=True)
    sent = []
    result = dispatch_batch(
        [dispatch_candidate()],
        db=db,
        env=dispatch_env(),
        mailer=lambda *args: (sent.append(args) or "should-not-send"),
    )
    assert result["sent"] == 0
    assert "ALREADY_DISPATCHED_IN_LEDGER" in result["errors"]
    assert not sent


def test_load_candidates_preserves_business_context_for_target_gate():
    from core.outbound_dispatcher import load_candidates
    from core.lead_gatekeeper import validate_lead_compliance

    class QueueDB:
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "platform_leads":
                return [{
                    "id": "lead-limo-1", "title": "Manhattan VIP Limo",
                    "canonical_email": "info@manhattanviplimo.com",
                    "tier_key": "professional", "tier_label": "Autonomous AI Agent Suite",
                    "recommended_quote_usd": 2500, "client_country": "US",
                    "contact_hints": {
                        "email": "info@manhattanviplimo.com",
                        "website": "https://manhattanviplimo.com",
                        "source_reference": "https://manhattanviplimo.com/contact",
                        "source_url": "https://manhattanviplimo.com/contact",
                        "mx_verified": True, "mx_hosts": ["mx.example.test"],
                        "outbound_approved": True, "unsubscribe_functional": True,
                        "subject": "A relevant business proposal",
                        "body_text": "A short relevant proposal.",
                        "body_html": "<p>A short relevant proposal.</p>",
                        "legal_basis": "can_spam_compliant", "jurisdiction": "US",
                        "public_business_context": True, "publicly_published": True,
                        "no_unsolicited_statement": True, "business_relevance_score": 0.8,
                        "business_category": "business services",
                        "website_crawl_evidence": {"page_evidence": [
                            {"kind": "home", "text": "NYC limousine service and transportation company."},
                            {"kind": "about", "text": "Manhattan VIP Limo provides airport limo service and corporate transportation."},
                        ]},
                    },
                }]
            if table == "outbound_delivery_ledger":
                return []
            if table == "suppression_list":
                return []
            return []

    candidates = load_candidates(QueueDB(), discover=False)
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["company"] == "Manhattan VIP Limo"
    assert "limousine service" in candidate["about_text"].lower()
    ok, reason = validate_lead_compliance(candidate, set())
    assert ok, reason
