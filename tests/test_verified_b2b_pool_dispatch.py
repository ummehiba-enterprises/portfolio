from datetime import datetime, timezone

import pytest

from core.lead_gatekeeper import PermissionGateError, verify_permission
from core.outbound_dispatcher import dispatch_batch, email_hash
from core.sales_orchestrator import stage_candidate_lead


def permission():
    return {
        "is_permission_verified": True,
        "consent_type": "authorized_seed_test",
        "consent_source": "isolated-unit-test",
        "consent_reference": "fixture://authorized-test/001",
        "consent_granted_at": "2026-01-01T00:00:00+00:00",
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


def candidate(email="buyer@example.com"):
    return {
        "email": email,
        "company": "Example Commercial Ltd",
        "country": "US",
        "tier_key": "professional",
        "business_relevance_score": 0.95,
        "lia_basis": "Documented permission for this test fixture",
        **permission(),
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


def dispatch_candidate(email="buyer@example.com"):
    return {
        "lead_id": "lead-1",
        "campaign_key": "lead-1",
        "email": email,
        "tier_label": "Autonomous AI Agent Suite",
        "target_budget": 2200,
        "subject": "A relevant platform proposal",
        "text": "Authorized test message",
        "html": "<p>Authorized test message</p>",
        "mx_verified": True,
        "outbound_approved": True,
        "compliance": {
            "client_country": "US",
            "business_relevance_score": 0.95,
            "subject_is_truthful": True,
        },
        **permission(),
    }


def test_permission_gate_requires_valid_auditable_consent():
    assert verify_permission(permission())["consent_type"] == "authorized_seed_test"
    with pytest.raises(PermissionGateError):
        verify_permission({"is_permission_verified": True, "consent_type": "public_listing"})


def test_catalyst_staging_enforces_mx_and_1000_floor(monkeypatch):
    import core.sales_orchestrator as staging
    monkeypatch.setattr(staging, "verify_domain_mx", lambda email, resolver=None: ["mx.example.com"])
    db = FakeDB()
    result = stage_candidate_lead(candidate(), db=db, env={"UNSUBSCRIBE_HMAC_SECRET": "s" * 40})
    assert result["base_usd"] >= 1000
    assert db.rows[0]["status"] == "READY_FOR_DISPATCH"
    assert db.rows[0]["contact_hints"]["is_permission_verified"] is True
    assert db.rows[0]["contact_hints"]["consent_reference"] == "fixture://authorized-test/001"


def test_dispatcher_sends_only_permission_verified_and_waits_120_seconds():
    db = FakeDB()
    waits = []
    sent = []
    result = dispatch_batch(
        [dispatch_candidate("one@example.com"), dispatch_candidate("two@example.com")],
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
