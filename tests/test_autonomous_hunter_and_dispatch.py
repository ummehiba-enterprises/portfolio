from datetime import datetime, timedelta, timezone

import dns.resolver
import pytest

@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda _domain: True)


from core import hunter_discovery, outbound_dispatcher
from core.closer_engine import process_inbound_reply
from core.outbound_dispatcher import email_hash, load_candidates, dispatch_batch
from core.sales_orchestrator import LeadStagingError, verify_domain_mx


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        if domain == "invalid-non-existent-domain-xyz123.com":
            raise dns.resolver.NXDOMAIN()
        return [type("MX", (), {"exchange": "mx.example.test."})()]


class FakeSuppression:
    def __init__(self):
        self.suppressed = []

    def suppress_recipient(self, email):
        self.suppressed.append(email)


class FakeDB:
    def __init__(self):
        self.leads = []
        self.ledger = []
        self.events = []
        self.deal_updates = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list" or table == "public_contact_rate_limits":
            return []
        if table == "platform_leads":
            if method == "POST":
                row = {**body, "id": str(len(self.leads) + 1)}
                self.leads.append(row)
                return [row]
            return [row for row in self.leads if row.get("status") == "READY_FOR_DISPATCH"]
        if table == "outbound_delivery_ledger":
            if "recipient_hash=eq." in query and method == "GET":
                digest = query.split("recipient_hash=eq.",1)[1].split("&",1)[0]
                return [row for row in self.ledger if row.get("recipient_hash") == digest]
            if method == "POST":
                row = {**body, "id": str(len(self.ledger) + 1)}
                self.ledger.append(row)
                return [row]
            if method == "PATCH":
                matched = []
                for row in self.ledger:
                    selectors = ("id", "recipient_hash", "campaign_key")
                    if not any(row.get(key) and f"{key}=eq.{row[key]}" in query for key in selectors):
                        continue
                    if "status=eq.CLAIMED" in query and row.get("status") != "CLAIMED":
                        continue
                    row.update(body or {})
                    matched.append(dict(row))
                return matched
            if "status=eq.QUEUED" in query:
                return [row for row in self.ledger if row.get("status") == "QUEUED"]
            return [row for row in self.ledger if row.get("status") in {"CLAIMED", "SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED"}]
        if table == "closer_deals" and method == "PATCH":
            self.deal_updates.append({"query": query, "body": body})
            return [{"id": "deal-1", **(body or {})}]
        if table == "closer_reply_events":
            if method == "POST":
                self.events.append(body)
                return [body]
            return []
        return []


def test_hunter_email_regex_and_founder_address():
    db = FakeDB()
    sample = "Contact contact@smallclinic.co.uk; founder founder@gmail.com; assets logo@2x.png and style@3x.jpg"
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env={}, http_get=lambda _url: sample)
    assert hunter_discovery.DomainContactCrawler.extract_emails(sample) == ["contact@smallclinic.co.uk"]
    rows = engine._extract({"url": "https://smallclinic.co.uk", "title": "Small Clinic", "source": "serpapi", "business_category": "medical_dental", "industry": "medical_dental", "employee_count": 10})
    found = {row["email"] for row in rows}
    assert "contact@smallclinic.co.uk" in found
    assert "founder@gmail.com" not in found
    assert "logo@2x.png" not in found
    assert "style@3x.jpg" not in found
    no_site = engine._extract({"url": "", "email": "owner@localcafe.ae", "title": "Local Cafe",
        "source": "overpass", "public_listing": True, "commercial_without_website": True, "country": "AE", "employee_count": 10})
    assert no_site[0]["tier_key"] == "starter"
    assert no_site[0]["pitch_variant"] == "custom_web_platform_mvp"
    assert no_site[0]["price_range_usd"] == [1000, 1500]
    assert len(hunter_discovery.GLOBAL_COMMERCIAL_HUBS) == 14


def test_hunter_mx_validation_and_rejection():
    assert verify_domain_mx("contact@example.com", resolver=FakeResolver())
    with pytest.raises(LeadStagingError, match="MX_NOT_VERIFIED"):
        verify_domain_mx("owner@invalid-non-existent-domain-xyz123.com", resolver=FakeResolver())


def test_hunter_auto_stage_empty_queue(monkeypatch):
    db = FakeDB()
    monkeypatch.setenv("ENABLE_AUTONOMOUS_OUTREACH", "true")
    monkeypatch.setattr(hunter_discovery.HunterDiscoveryEngine, "_sources",
                        lambda self: [{"url": "https://smallclinic.co.uk", "title": "Domain Co", "source": "duckduckgo"}])
    monkeypatch.setattr(hunter_discovery.HunterDiscoveryEngine, "_overpass", lambda self, _query: [])
    monkeypatch.setattr(hunter_discovery.HunterDiscoveryEngine, "_extract",
                        lambda self, result: [{"email": "contact@smallclinic.co.uk", "company": "Domain Co",
                            "website": "https://smallclinic.co.uk", "country": "US", "tier_key": "professional",
                            "industry": "medical_dental", "business_category": "medical_dental", "employee_count": 10,
                            "business_relevance_score": 0.9, "source_reference": "https://smallclinic.co.uk/contact",
                            "public_business_context": True, "unsubscribe_functional": True, "source": "serpapi"}])

    def stage(candidate, *, db, env):
        row = {"id": "lead-1", "title": candidate["company"], "canonical_email": candidate["email"],
               "tier_key": "professional", "tier_label": "Autonomous AI Agent Suite", "client_country": "US",
               "recommended_quote_usd": 2500, "status": "READY_FOR_DISPATCH",
               "contact_hints": {"email": candidate["email"], "mx_verified": True, "outbound_approved": True,
                   "subject": "A relevant platform idea", "body_text": "Hello", "body_html": "<p>Hello</p>",
                   "source_reference": "https://smallclinic.co.uk/contact", "legal_basis": "legitimate_interest",
                   "jurisdiction": "US", "email_type": "corporate_generic", "lia_recorded": True,
                   "lia_source_url": "https://smallclinic.co.uk/contact", "lia_purpose": "B2B software development services outreach",
                   "lia_necessity": "Published business email is the available direct professional contact channel",
                   "lia_balancing": "One personalized message, opt-out included, no sensitive data",
                   "corporate_subscriber_verified": True, "corporate_registry_verified": True,
                   "corporate_registry_url": "https://find-and-update.company-information.service.gov.uk/company/12345678",
                   "corporate_registry_id": "12345678", "corporate_registry_name": "Domain Co Ltd",
                   "corporate_registry_entity_type": "limited_company",
                   "public_business_context": True, "business_relevance_score": 0.9, "unsubscribe_functional": True,
                   "compliance": {"client_country": "US", "legal_basis": "legitimate_interest",
                       "corporate_subscriber_verified": True, "business_relevance_score": 0.9,
                       "unsubscribe_functional": True}}}
        db.leads.append(row)
        return {"lead": row}

    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)
    candidates = load_candidates(db)
    assert candidates
    assert db.leads[0]["status"] == "READY_FOR_DISPATCH"
    assert db.leads[0]["recommended_quote_usd"] >= 1000
    assert candidates[0]["email"] == "contact@smallclinic.co.uk"


def test_closer_payment_intent_discord_escalation():
    from core.closer_engine import classify_reply_intent
    db, suppression, alerts = FakeDB(), FakeSuppression(), []
    result = process_inbound_reply(
        "Please send invoice and payment link", provider_event_id="evt-123",
        email="buyer@domain.com", lead={"id": "lead-123", "company": "Buyer Co", "tier_key": "starter",
        "website": "https://smallclinic.co.uk"}, db=db, suppression=suppression,
        secret="test-hmac-secret-that-is-at-least-32-bytes-long",
        public_url="https://ummehiba-agency-hq.vercel.app",
        discord_transport=alerts.append, now=1_800_000_000,
    )
    assert classify_reply_intent("Please send invoice and payment link") == "PAYMENT_INTENT"
    assert result["intent"] == "PAYMENT_INTENT"
    assert result["deal_status"] == "PAYMENT_DISCUSSED"
    assert db.events[0]["outcome"] == "PAYMENT_DISCUSSED"
    assert db.deal_updates[0]["query"] == "lead_id=eq.lead-123"
    assert db.deal_updates[0]["body"]["status"] == "PAYMENT_DISCUSSED"
    assert "payment_intent_detected_at" in db.deal_updates[0]["body"]
    assert alerts[0]["embeds"][0]["title"] == "🚨 [HIGH-PRIORITY BOSS ALERT] Client Requesting Payment / Invoice"
    assert alerts[0]["embeds"][0]["color"] == 15158332


def test_sandbox_dispatch_ledger_assertions(monkeypatch):
    db = FakeDB()
    current = [datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)]

    def advancing_clock():
        current[0] += timedelta(seconds=121)
        return current[0]

    monkeypatch.setattr(outbound_dispatcher, "_now", advancing_clock)
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "OUTBOUND_DISPATCHER_READY": "true",
           "PUBLIC_SITE_URL": "https://ummehiba-agency-hq.vercel.app",
           "UNSUBSCRIBE_HMAC_SECRET": "test-hmac-secret-that-is-at-least-32-bytes-long",
           "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom"}
    candidates = []
    for index in range(2):
        candidates.append({"email": f"info@buyer{index}.com", "tier_label": "Custom Web Platform MVP",
            "target_budget": 1500, "country": "US", "website": f"https://buyer{index}.com", "business_category": "small agency", "industry": "small agency", "employee_count": 10,
            "source_reference": "https://buyer0.com/contact",
            "public_business_context": True, "corporate_subscriber_verified": True,
            "corporate_registry_verified": True,
            "corporate_registry_url": "https://find-and-update.company-information.service.gov.uk/company/12345678",
            "corporate_registry_id": "12345678", "corporate_registry_name": "Buyer Example Ltd",
            "corporate_registry_entity_type": "limited_company",
            "legal_basis": "legitimate_interest",
            "lia_purpose": "B2B software development services outreach",
            "lia_necessity": "Published business email is the available direct professional contact channel",
            "lia_balancing": "One personalized message, opt-out included, no sensitive data",
            "subject": "A relevant platform improvement idea", "text": "Hello, relevant business offer.",
            "html": "<p>Hello, relevant business offer.</p>", "mx_verified": True, "outbound_approved": True,
            "unsubscribe_functional": True,
            "campaign_key": f"campaign-{index}", "client_country": "US",
            "compliance": {"client_country": "US", "legal_basis": "legitimate_interest", "corporate_subscriber_verified": True, "business_relevance_score": 0.9,
                "unsubscribe_functional": True, "subject_is_truthful": True}})
    sent_calls = []
    result = dispatch_batch(candidates, db=db, env=env, sleep=lambda _seconds: None,
                            mailer=lambda candidate, headers, sender_env: sent_calls.append(candidate["email"]) or "sandbox-id",
                            now=current[0])
    assert result["sent"] == 2
    assert len(sent_calls) == 2
    assert len(db.ledger) == 2
    assert all(row["status"] in {"QUEUED", "SENT"} for row in db.ledger)
