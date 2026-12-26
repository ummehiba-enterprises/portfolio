from datetime import datetime, timedelta, timezone

import dns.resolver
import pytest

from core.hunter_discovery import OverpassDirectEmailExtractor
from core.outbound_dispatcher import email_hash
from core import outbound_dispatcher as dispatcher
from core import sales_orchestrator
from core import lead_gatekeeper


@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr(lead_gatekeeper, "check_dns_mx", lambda domain: True)


class FakeDB:
    def __init__(self):
        self.ledger = []
        self.leads = []
        self.patches = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "outbound_delivery_ledger":
            if method == "POST":
                row = {**body, "id": str(len(self.ledger) + 1)}
                self.ledger.append(row)
                return [row]
            if method == "PATCH":
                updated = []
                for row in self.ledger:
                    if "status=eq.CLAIMED" in query and row.get("status") != "CLAIMED":
                        continue
                    matches_id = bool(row.get("id")) and f"id=eq.{row['id']}" in query
                    matches_recipient = bool(row.get("recipient_hash")) and f"recipient_hash=eq.{row['recipient_hash']}" in query
                    matches_campaign = bool(row.get("campaign_key")) and f"campaign_key=eq.{row['campaign_key']}" in query
                    if matches_id or matches_recipient or matches_campaign:
                        row.update(body or {})
                        updated.append(dict(row))
                return updated
            if "recipient_hash=eq." in query:
                digest = query.split("recipient_hash=eq.", 1)[1].split("&", 1)[0]
                return [row for row in self.ledger if row.get("recipient_hash") == digest]
            if "status=eq.QUEUED" in query:
                return []
            return [row for row in self.ledger if row.get("status") in {
                "CLAIMED", "SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED"
            }] if "status=in." in query else []
        if table == "platform_leads":
            if method == "POST":
                row = {**body, "id": str(len(self.leads) + 1)}
                self.leads.append(row)
                return [row]
            if method == "PATCH":
                self.patches.append((query, body))
                return [{"updated": True}]
            return []
        if table == "public_contact_rate_limits":
            return []
        return []


class GoodResolver:
    def resolve(self, domain, record_type, lifetime):
        return [type("MX", (), {"exchange": "mx.example.net."})()]


class NoMxResolver:
    def resolve(self, domain, record_type, lifetime):
        raise dns.resolver.NoAnswer()


def test_overpass_metadata_parser_extracts_published_emails_without_html():
    payload = {"elements": [
        {"type": "node", "id": 123, "tags": {
            "name": "Example Dental", "amenity": "dentist",
            "contact:email": " INFO@Example-Dental.com ; sales@example-dental.com ",
            "website": "https://example-dental.com"
        }},
        {"type": "way", "id": 456, "tags": {
            "name": "Example Logistics", "office": "logistics",
            "email": "hello@example-logistics.com"
        }},
        {"type": "node", "id": 789, "tags": {"name": "No Email Clinic", "amenity": "clinic"}},
    ]}
    rows = OverpassDirectEmailExtractor.parse(payload, region="London", country="UK")
    assert {row["email"] for row in rows} == {
        "info@example-dental.com", "sales@example-dental.com", "hello@example-logistics.com"
    }
    assert rows[0]["source"] == "overpass_direct"
    assert all(row["source_reference"].startswith("https://www.openstreetmap.org/") for row in rows)
    query = OverpassDirectEmailExtractor.query_for(51.5, -0.1)
    assert '["contact:email"]' in query and '["email"]' in query
    assert "out center tags" in query


def test_gatekeeper_mx_and_canonical_hash_duplicate_suppression():
    db = FakeDB()
    digest = email_hash(" F.o.o+sales@gmail.com ")
    assert digest == email_hash("foo@gmail.com")
    assert sales_orchestrator.verify_domain_mx("contact@example.com", resolver=GoodResolver())
    try:
        sales_orchestrator.verify_domain_mx("contact@example.invalid", resolver=NoMxResolver())
        assert False, "No-MX address must fail closed"
    except sales_orchestrator.LeadStagingError as exc:
        assert str(exc) == "MX_NOT_VERIFIED"

    db.ledger.append({"recipient_hash": digest, "status": "SENT"})
    try:
        sales_orchestrator.stage_candidate_lead(
            {"email": "F.o.o+sales@gmail.com", "company": "Duplicate", "country": "US",
             "tier_key": "professional"},
            db=db, env={"UNSUBSCRIBE_HMAC_SECRET": "x" * 40}, resolver=GoodResolver()
        )
        assert False, "Previously contacted canonical recipient must be rejected"
    except sales_orchestrator.LeadStagingError as exc:
        assert str(exc) == "DUPLICATE"


def test_staging_enforces_scope_tier_and_minimum_price(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(sales_orchestrator, "evaluate_compliance",
                        lambda *args, **kwargs: (True, "US", {}, ""))
    result = sales_orchestrator.stage_candidate_lead(
        {"email": "hello@example.com", "company": "Example Co", "country": "US",
         "tier_key": "professional", "source": "overpass_direct",
         "source_reference": "https://www.openstreetmap.org/node/123",
         "source_reference": "https://www.openstreetmap.org/node/123",
         "public_business_context": True, "corporate_subscriber_verified": True,
         "business_relevance_score": 0.9,
         "lia_purpose": "B2B software development services outreach",
         "lia_necessity": "Published business email is the available direct professional contact channel",
         "lia_balancing": "One personalized message, opt-out included, no sensitive data"},
        db=db,
        env={"UNSUBSCRIBE_HMAC_SECRET": "x" * 40},
        resolver=GoodResolver(),
    )
    assert result["base_usd"] >= 1000
    assert db.leads[0]["status"] == "READY_FOR_DISPATCH"
    assert db.leads[0]["tier_label"]
    assert db.leads[0]["contact_hints"]["mx_verified"] is True


def test_dispatcher_sends_two_mocked_resend_messages_with_120_second_gap(monkeypatch):
    db = FakeDB()
    env = {
        "ENABLE_AUTONOMOUS_OUTREACH": "true",
        "OUTBOUND_DISPATCHER_READY": "true",
        "PUBLIC_SITE_URL": "https://example.com",
        "UNSUBSCRIBE_HMAC_SECRET": "x" * 40,
        "RESEND_API_KEY": "re_test",
        "RESEND_FROM_EMAIL": "contact@ummehiba.agency",
        "GITHUB_RUN_ID": "test-run",
        "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom",
    }
    monkeypatch.setattr(dispatcher, "evaluate_compliance",
                        lambda *args, **kwargs: (True, "US", {}, ""))
    now = [datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(dispatcher, "_now", lambda: now[0])
    gaps, sent = [], []

    def sleep(seconds):
        gaps.append(seconds)
        now[0] += timedelta(seconds=seconds)

    candidates = [{
        "lead_id": f"lead-{n}", "campaign_key": f"campaign-{n}",
        "email": f"info@business{n}.example.com", "company": f"Example Software Studio {n}", "website": f"https://business{n}.example.com", "business_category": "software startup", "industry": "software startup", "employee_count": 8, "tier_label": dispatcher.TIERS[0], "target_budget": 1500,
        "country": "US", "source_reference": "https://example.com/contact",
        "public_business_context": True, "corporate_subscriber_verified": True,
        "legal_basis": "legitimate_interest",
        "lia_purpose": "B2B software development services outreach",
        "lia_necessity": "Published business email is the available direct professional contact channel",
        "lia_balancing": "One personalized message, opt-out included, no sensitive data",
        "subject": "Relevant business platform idea",
        "text": "A concise business-relevant note with an unsubscribe option.",
        "html": "<p>A concise business-relevant note.</p>",
        "mx_verified": True, "outbound_approved": True,
        "compliance": {
            "client_country": "US", "legal_basis": "legitimate_interest", "corporate_subscriber_verified": True,
            "business_relevance_score": 0.9,
            "lia_basis": "B2B software development services outreach",
            "public_business_context": True, "subject_is_truthful": True,
        },
    } for n in (1, 2)]

    def mock_resend(candidate, headers, _env):
        assert "List-Unsubscribe" in headers
        sent.append(candidate["email"])
        return "resend-mock-" + str(len(sent))

    result = dispatcher.dispatch_batch(
        candidates, db=db, env=env, sleep=sleep, mailer=mock_resend, now=now[0]
    )
    assert result["cold_sent"] == 2
    assert len(sent) == 2
    assert gaps == [120]
    assert len([row for row in db.ledger if row.get("status") == "SENT"]) == 2
    assert len(db.patches) == 2
