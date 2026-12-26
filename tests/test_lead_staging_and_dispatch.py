from datetime import datetime, timezone
import hashlib

import dns.resolver
import pytest

from core.sales_orchestrator import LeadStagingError, stage_candidate_lead
from core.outbound_dispatcher import dispatch_batch, email_hash
from core import lead_gatekeeper


@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr(lead_gatekeeper, "check_dns_mx", lambda domain: True)


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        assert record_type == "MX"
        return [type("MX", (), {"exchange": "mx.example.test."})()]


class FakeDB:
    def __init__(self):
        self.leads = []
        self.ledger = []
        self.suppression = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return self.suppression
        if table == "public_contact_rate_limits":
            return []
        if table == "platform_leads" and method == "POST":
            row = {**body, "id": "lead-" + str(len(self.leads) + 1)}
            self.leads.append(row)
            return [row]
        if table == "outbound_delivery_ledger":
            if method == "POST":
                key = (body["campaign_key"], body["recipient_hash"])
                if any((r["campaign_key"], r["recipient_hash"]) == key for r in self.ledger):
                    from core.outbound_dispatcher import DispatchError
                    raise DispatchError("unique campaign/hash constraint")
                self.ledger.append(dict(body))
                return [body]
            if method == "PATCH":
                for row in self.ledger:
                    if row["recipient_hash"] in query:
                        row.update(body)
                return [body]
            if "status=in.(DELIVERED,HARD_BOUNCED)" in query:
                return []
            return []
        raise AssertionError(table)


def test_stages_mx_verified_priced_compliant_candidate():
    db = FakeDB()
    result = stage_candidate_lead(
        {"email": "info@pilot.example.test", "company": "Global Tech Pilot", "website": "https://pilot.example.test",
         "business_category": "software startup", "industry": "software startup", "employee_count": 8,
         "country": "US", "tier_key": "professional", "business_relevance_score": 0.9,
         "source_reference": "https://pilot.example.test/contact", "public_business_context": True,
         "corporate_subscriber_verified": True,
         "lia_purpose": "B2B software development services outreach",
         "lia_necessity": "Published business email is the available direct professional contact channel",
         "lia_balancing": "One personalized message, opt-out included, no sensitive data"},
        db=db, env={"UNSUBSCRIBE_HMAC_SECRET": "s" * 40}, resolver=FakeResolver(),
    )
    row = result["lead"]
    assert row["status"] == "READY_FOR_DISPATCH"
    assert row["contact_hints"]["mx_verified"] is True
    assert row["contact_hints"]["mx_hosts"] == ["mx.example.test"]
    assert result["base_usd"] == 1800 and result["sprint_usd"] == 2250
    assert result["recipient_hash"] == hashlib.sha256(b"info@pilot.example.test").hexdigest()
    assert "71-75 Shelton Street" in row["contact_hints"]["body_text"]
    assert "List" not in row["contact_hints"]["body_text"]
    assert "api/unsubscribe?token=" not in result["pitch"]["unsubscribe_url"]
    assert "token=" in result["pitch"]["unsubscribe_url"]


def test_suppression_blocks_staging_before_insert():
    db = FakeDB()
    digest = email_hash("info@pilot.example.test")
    db.suppression = [{"email_hash": digest}]
    with pytest.raises(LeadStagingError, match="SUPPRESSED"):
        stage_candidate_lead(
            {"email": "info@pilot.example.test", "company": "Global Tech Pilot", "website": "https://pilot.example.test", "business_category": "software startup", "industry": "software startup", "employee_count": 8, "country": "US",
             "business_relevance_score": 0.9},
            db=db, env={"UNSUBSCRIBE_HMAC_SECRET": "s" * 40}, resolver=FakeResolver(),
        )
    assert not db.leads


def test_missing_mx_fails_closed(monkeypatch):
    class NoMX:
        def resolve(self, *args, **kwargs):
            raise dns.resolver.NoAnswer
    with pytest.raises(LeadStagingError, match="MX_NOT_VERIFIED"):
        from core.sales_orchestrator import verify_domain_mx
        verify_domain_mx("info@pilot.example.test", resolver=NoMX())


def test_duplicate_hash_claim_blocks_second_send():
    db = FakeDB()
    lead = {"lead_id": "lead-1", "campaign_key": "same-campaign",
            "email": "info@pilot.example.test", "company": "Pilot Software Studio", "website": "https://pilot.example.test", "business_category": "software startup", "industry": "software startup", "employee_count": 8, "tier_label": "Autonomous AI Agent Suite",
            "target_budget": 2500, "country": "US", "source_reference": "https://example.test/contact",
            "public_business_context": True, "corporate_subscriber_verified": True,
            "legal_basis": "legitimate_interest",
            "lia_purpose": "B2B software development services outreach",
            "lia_necessity": "Published business email is the available direct professional contact channel",
            "lia_balancing": "One personalized message, opt-out included, no sensitive data",
            "subject": "A truthful B2B proposal", "text": "Relevant proposal.",
            "html": "<p>Relevant proposal.</p>", "mx_verified": True, "outbound_approved": True,
            "compliance": {"client_country": "US", "legal_basis": "legitimate_interest",
                           "corporate_subscriber_verified": True, "business_relevance_score": 0.9,
                           "subject_is_truthful": True}}
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "OUTBOUND_DISPATCHER_READY": "true",
           "PUBLIC_SITE_URL": "https://ummehiba-agency-hq.vercel.app",
           "UNSUBSCRIBE_HMAC_SECRET": "s" * 40,
           "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, London, WC2H 9JQ",
           "RESEND_API_KEY": "mock"}
    calls = []
    def transport(candidate, headers, environment):
        calls.append(candidate["email"])
        return "mock-message-1"
    result = dispatch_batch([lead, dict(lead)], db=db, env=env, mailer=transport,
                            sleep=lambda _: None, now=datetime.now(timezone.utc))
    assert result["sent"] == 1
    assert len(calls) == 1
    assert len(db.ledger) == 1
    assert db.ledger[0]["status"] == "SENT"
    assert "provider_message_id" in db.ledger[0]
    assert "resend_id" not in db.ledger[0]
    assert db.ledger[0]["recipient_hash"] == email_hash("info@pilot.example.test")




def test_provider_accepted_email_is_not_counted_as_skipped_when_ledger_finalize_fails():
    class FinalizeFailDB(FakeDB):
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "outbound_delivery_ledger" and method == "PATCH" and body and body.get("status") == "SENT":
                raise RuntimeError("simulated ledger finalization outage")
            return super().request(table, method=method, query=query, body=body, prefer=prefer)

    db = FinalizeFailDB()
    lead = {"lead_id": "lead-finalize", "campaign_key": "campaign-finalize",
            "email": "info@pilot.example.test", "company": "Pilot Software Studio", "website": "https://pilot.example.test", "business_category": "software startup", "industry": "software startup", "employee_count": 8, "tier_label": "Autonomous AI Agent Suite",
            "target_budget": 2500, "country": "US", "source_reference": "https://example.test/contact",
            "public_business_context": True, "corporate_subscriber_verified": True,
            "legal_basis": "legitimate_interest",
            "lia_purpose": "B2B software development services outreach",
            "lia_necessity": "Published business email is the available direct professional contact channel",
            "lia_balancing": "One personalized message, opt-out included, no sensitive data",
            "subject": "A truthful B2B proposal", "text": "Relevant proposal.",
            "html": "<p>Relevant proposal.</p>", "mx_verified": True, "outbound_approved": True,
            "compliance": {"client_country": "US", "legal_basis": "legitimate_interest",
                           "corporate_subscriber_verified": True, "business_relevance_score": 0.9,
                           "subject_is_truthful": True}}
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "OUTBOUND_DISPATCHER_READY": "true",
           "PUBLIC_SITE_URL": "https://ummehiba-agency-hq.vercel.app",
           "UNSUBSCRIBE_HMAC_SECRET": "s" * 40,
           "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, London, WC2H 9JQ",
           "RESEND_API_KEY": "mock"}
    result = dispatch_batch([lead], db=db, env=env,
                            mailer=lambda *_: "accepted-message-1",
                            sleep=lambda _: None, now=datetime.now(timezone.utc))
    assert result["sent"] == 1
    assert result["cold_sent"] == 1
    assert result["skipped"] == 0
    assert result["resend_message_ids"] == ["accepted-message-1"]
    assert "LEDGER_FINALIZATION_FAILED" in result["errors"]


def test_provider_accepted_email_with_empty_ledger_patch_response_stays_claimed_and_is_not_retried():
    class EmptyFinalizeDB(FakeDB):
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "outbound_delivery_ledger" and method == "PATCH" and body and body.get("status") == "SENT":
                return []
            return super().request(table, method=method, query=query, body=body, prefer=prefer)

    db = EmptyFinalizeDB()
    lead = {"lead_id": "lead-empty-finalize", "campaign_key": "campaign-empty-finalize",
            "email": "info@pilot.example.test", "company": "Pilot Software Studio", "website": "https://pilot.example.test", "business_category": "software startup", "industry": "software startup", "employee_count": 8, "tier_label": "Autonomous AI Agent Suite",
            "target_budget": 2500, "country": "US", "source_reference": "https://example.test/contact",
            "public_business_context": True, "corporate_subscriber_verified": True,
            "legal_basis": "legitimate_interest",
            "lia_purpose": "B2B software development services outreach",
            "lia_necessity": "Published business email is the available direct professional contact channel",
            "lia_balancing": "One personalized message, opt-out included, no sensitive data",
            "subject": "A truthful B2B proposal", "text": "Relevant proposal.",
            "html": "<p>Relevant proposal.</p>", "mx_verified": True, "outbound_approved": True,
            "compliance": {"client_country": "US", "legal_basis": "legitimate_interest",
                           "corporate_subscriber_verified": True, "business_relevance_score": 0.9,
                           "subject_is_truthful": True}}
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "OUTBOUND_DISPATCHER_READY": "true",
           "PUBLIC_SITE_URL": "https://ummehiba-agency-hq.vercel.app",
           "UNSUBSCRIBE_HMAC_SECRET": "s" * 40,
           "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, London, WC2H 9JQ",
           "RESEND_API_KEY": "mock"}
    sends = []
    result = dispatch_batch([lead], db=db, env=env,
                            mailer=lambda *_: sends.append("accepted") or "accepted-message-empty-row",
                            sleep=lambda _: None, now=datetime.now(timezone.utc))
    assert sends == ["accepted"]
    assert result["sent"] == 1
    assert result["cold_sent"] == 1
    assert result["skipped"] == 0
    assert "LEDGER_FINALIZATION_FAILED" in result["errors"]
    assert db.ledger[0]["status"] == "CLAIMED"
    assert "provider_message_id" not in db.ledger[0]


def test_service_aware_copy_variants_include_specific_need_and_opt_out():
    from core.sales_orchestrator import build_compliant_pitch
    variants = {
        "custom_web_platform_mvp": "booking platform",
        "full_stack_saas": "customer portal",
        "ai_agent_suite": "AI-agent workflow",
        "ecommerce_solution": "ecommerce storefront",
        "startup_mvp": "lean MVP scope",
        "enterprise_architecture": "enterprise platform",
    }
    for variant, phrase in variants.items():
        pitch = build_compliant_pitch(
            email="founder@example.com", company="Example Co", country="US",
            secret="s" * 40, lia_basis="", relevance=0.9,
            pitch_variant=variant, legal_basis="can_spam_compliant",
            public_business_context=True,
        )
        assert phrase.lower() in pitch["body_text"].lower()
        assert "Registered UK Office" in pitch["body_text"]
        assert "Unsubscribe:" in pitch["body_text"]
        assert "unsubscribe" in pitch["body_html"].lower()


def test_hunter_queries_cover_expanded_audience_profiles():
    from core.hunter_discovery import QUERIES
    joined = " ".join(QUERIES).lower()
    for phrase in ("no website", "freelance developer", "startup looking",
                   "shopify developer", "saas platform", "workflow automation"):
        assert phrase in joined


def test_pitch_includes_portfolio_truthful_audit_context_and_scope_price():
    from core.sales_orchestrator import build_compliant_pitch
    pitch = build_compliant_pitch(
        email="contact@example.com", company="Example Services", country="US",
        secret="s" * 40, lia_basis="Relevant B2B software services",
        pitch_variant="custom_web_platform_mvp", legal_basis="can_spam_compliant",
        public_business_context=True, website="https://example.com",
        website_crawl_evidence={
            "pages_crawled": 3, "business_content_verified": True,
            "contact_page_urls": ["https://example.com/contact"],
            "about_page_urls": ["https://example.com/about"],
        },
        base_price_usd=1000, sprint_price_usd=1250,
    )
    body = pitch["body_text"]
    assert "https://ummehiba-agency-hq.vercel.app" in body
    assert "https://example.com/contact" in body
    assert "limited public-page review" in body
    assert "$1,000" in body and "$1,250" in body
    assert "not a full performance, security or conversion audit" in body
    assert "Unsubscribe:" in body
    assert "Ummehiba Enterprises" in pitch["body_html"]
    assert "href=\"https://ummehiba-agency-hq.vercel.app\"" in pitch["body_html"]



def test_publisher_domains_are_excluded_and_experience_businesses_get_booking_copy():
    from core.hunter_discovery import MEDIA_NEWS_DOMAIN_SET
    from core.sales_orchestrator import build_compliant_pitch
    assert "nypost.com" in MEDIA_NEWS_DOMAIN_SET
    pitch = build_compliant_pitch(
        email="info@example.com", company="HorseXperiences", country="US",
        secret="s" * 40, lia_basis="Relevant business services",
        pitch_variant="experience_booking_platform", legal_basis="can_spam_compliant",
        public_business_context=True,
    )
    assert "online booking experience" in pitch["subject"].lower()
    assert "availability enquiries" in pitch["body_text"].lower()
    assert "15-minute call" in pitch["body_text"]
    assert "https://ummehiba-agency-hq.vercel.app" in pitch["body_text"]


def test_pitch_uses_named_greeting_verified_site_observations_and_root_portfolio():
    from core.sales_orchestrator import build_compliant_pitch
    pitch = build_compliant_pitch(
        email="info@example.com", company="Reliable Heating & Air", contact_name="Mr. Reliable",
        country="US", secret="s" * 40, lia_basis="Relevant B2B software services",
        pitch_variant="custom_web_platform_mvp", legal_basis="can_spam_compliant",
        public_business_context=True,
        website_crawl_evidence={
            "pages_crawled": 2, "business_content_verified": True,
            "verified_observations": ["the homepage source did not expose a standard mobile viewport tag"],
            "contact_page_urls": ["https://example.com/contact"],
        },
        base_price_usd=1000, sprint_price_usd=1250,
    )
    assert pitch["body_text"].startswith("Hello Mr. Reliable,")
    assert "mobile viewport tag" in pitch["body_text"]
    assert "https://ummehiba-agency-hq.vercel.app" in pitch["body_text"]
    assert "/Ummehiba" not in pitch["body_text"]
    assert "AI receptionist" in pitch["body_text"]
    assert "Hello Mr. Reliable," in pitch["body_html"]


def test_publisher_domains_are_blocked_again_at_dispatch_time():
    db = FakeDB()
    lead = {
        "lead_id": "legacy-publisher-row", "campaign_key": "legacy-publisher-row",
        "email": "editor@nypost.com", "website": "https://nypost.com",
        "source_reference": "https://nypost.com/contact",
        "tier_label": "Autonomous AI Agent Suite", "target_budget": 2500,
        "country": "US", "subject": "A truthful B2B proposal",
        "text": "Relevant proposal.", "html": "<p>Relevant proposal.</p>",
        "mx_verified": True, "outbound_approved": True,
        "compliance": {"client_country": "US", "legal_basis": "can_spam_compliant",
                       "business_relevance_score": 0.9, "subject_is_truthful": True},
    }
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "OUTBOUND_DISPATCHER_READY": "true",
           "PUBLIC_SITE_URL": "https://ummehiba-agency-hq.vercel.app",
           "UNSUBSCRIBE_HMAC_SECRET": "s" * 40,
           "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, London, WC2H 9JQ",
           "RESEND_API_KEY": "mock"}
    calls = []
    result = dispatch_batch([lead], db=db, env=env,
                            mailer=lambda *args: calls.append(args) or "must-not-send",
                            sleep=lambda _: None, now=datetime.now(timezone.utc))
    assert result["sent"] == 0
    assert result["eligible"] == 0
    assert result["rejection_reasons"]["non_prospect_publisher_domain"] == 1
    assert calls == []


def test_delivery_status_does_not_equate_provider_acceptance_with_delivery():
    from core.outbound_scheduler import _delivery_status_label
    assert _delivery_status_label([]) == "ACCEPTED_BY_PROVIDER_LEDGER_UNRECONCILED"
    assert _delivery_status_label([{"status": "SENT"}]) == "ACCEPTED_BY_PROVIDER"
    assert _delivery_status_label([{"status": "DELIVERED"}]) == "DELIVERED"
