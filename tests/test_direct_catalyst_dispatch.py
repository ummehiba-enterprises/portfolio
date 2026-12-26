from datetime import datetime, timedelta, timezone
from pathlib import Path

import dns.resolver

from core import hunter_discovery, outbound_dispatcher as dispatcher
from core.hunter_discovery import HunterDiscoveryEngine
from core.queue_catalyst import QueueCatalyst
from core.sales_orchestrator import stage_candidate_lead, verify_domain_mx
from core.pricing_engine import quote


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        assert record_type == "MX"
        if domain.endswith(".invalid"):
            raise dns.resolver.NoAnswer()
        return [type("MX", (), {"exchange": "mx.example.test."})()]


class StagingDB:
    def __init__(self):
        self.leads = []
        self.ledger = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table in {"suppression_list", "public_contact_rate_limits"}:
            return []
        if table == "outbound_delivery_ledger":
            if method == "POST":
                row = {**body, "id": str(len(self.ledger) + 1)}
                self.ledger.append(row)
                return [row]
            if method == "PATCH":
                for row in self.ledger:
                    if row.get("recipient_hash") in query or row.get("campaign_key") in query:
                        row.update(body or {})
                return [{"updated": True}]
            if "recipient_hash=eq." in query:
                digest = query.split("recipient_hash=eq.", 1)[1].split("&", 1)[0]
                return [row for row in self.ledger if row.get("recipient_hash") == digest]
            if "status=eq.QUEUED" in query:
                return []
            return [row for row in self.ledger if row.get("status") in {"CLAIMED", "SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED"}]
        if table == "platform_leads":
            if method == "POST":
                row = {**body, "id": str(len(self.leads) + 1)}
                self.leads.append(row)
                return [row]
            if method == "PATCH":
                return [{"updated": True}]
            if "status=eq.READY_FOR_DISPATCH" in query:
                return sorted([row for row in self.leads if row["status"] == "READY_FOR_DISPATCH"],
                              key=lambda row: row["recommended_quote_usd"], reverse=True)[:2]
        return []


def test_direct_feed_stages_two_after_primary_crawler_returns_zero(monkeypatch):
    db = StagingDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "s" * 40}
    engine = HunterDiscoveryEngine(db=db, env=env)
    monkeypatch.setattr(engine, "_sources", lambda: [])
    monkeypatch.setattr(engine, "_extract", lambda target: [{
        "email": "contact@" + target["url"].split("//", 1)[1],
        "company": target["company"],
        "website": target["url"],
        "country": target["country"],
        "tier_key": "professional",
        "source": target["source"],
        "lia_basis": "Publicly listed business contact on the official company website.",
        "business_relevance_score": 0.9,
    }])
    def stage(candidate, *, db, env):
        row = {
            "canonical_email": candidate["email"],
            "status": "READY_FOR_DISPATCH",
            "recommended_quote_usd": 1500,
            "contact_hints": {"mx_verified": True, "outbound_approved": True},
        }
        db.leads.append(row)
        return {"lead": row}
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)
    result = engine.discover_and_stage_candidates(target_count=2)
    assert result["staged"] >= 2
    assert result["catalyst"]["activated"] is True
    assert len(QueueCatalyst.DIRECT_B2B_FEED) >= 50
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads[:2])


def test_direct_feed_targets_are_mx_checked_and_priced_at_or_above_floor(monkeypatch):
    db = StagingDB()
    monkeypatch.setattr("core.sales_orchestrator.evaluate_compliance",
                        lambda *args, **kwargs: (True, "UK", {}, ""))
    candidate = {
        "email": "contact@verified-business.example",
        "company": "Verified Business",
        "country": "UK",
        "tier_key": "professional",
        "lia_basis": "Publicly published business contact relevant to the offered service.",
        "business_relevance_score": 0.9,
        "source": "direct_official_site_feed",
        "website": "https://verified-business.example",
    }
    candidate.update({
        "source_reference": "https://verified-business.example/contact",
        "public_business_context": True,
        "corporate_subscriber_verified": True,
        "corporate_registry_verified": True,
        "corporate_registry_url": "https://find-and-update.company-information.service.gov.uk/company/12345678",
        "corporate_registry_id": "12345678",
        "corporate_registry_name": "Verified Business Ltd",
        "corporate_registry_entity_type": "limited_company",
        "lia_purpose": "B2B software services relevant to the published business offering",
        "lia_necessity": "The published business email is the available direct professional contact channel",
        "lia_balancing": "One relevant personalized message, clear sender identity, opt-out, and no sensitive data",
    })
    result = stage_candidate_lead(candidate, db=db,
        env={"UNSUBSCRIBE_HMAC_SECRET": "s" * 40}, resolver=FakeResolver())
    assert result["mx_hosts"] == ["mx.example.test"]
    assert result["base_usd"] >= 1000
    assert db.leads[0]["status"] == "READY_FOR_DISPATCH"
    assert db.leads[0]["recommended_quote_usd"] >= 1000
    assert db.leads[0]["contact_hints"]["recipient_hash"]


def test_dispatch_loads_two_ready_leads_sends_with_120_second_gap_and_records_hash(monkeypatch):
    # The .example recipients are synthetic; mock DNS only inside this test.
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda domain: True)
    db = StagingDB()
    env = {
        "ENABLE_AUTONOMOUS_OUTREACH": "true",
        "OUTBOUND_DISPATCHER_READY": "true",
        "PUBLIC_SITE_URL": "https://ummehiba-agency-hq.vercel.app",
        "UNSUBSCRIBE_HMAC_SECRET": "s" * 40,
        "RESEND_API_KEY": "re_test",
        "RESEND_FROM_EMAIL": "contact@ummehiba.agency",
        "GITHUB_RUN_ID": "direct-feed-test",
        "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom",
    }
    for i in (1, 2):
        email = f"info@business{i}.example"
        db.leads.append({
            "id": f"lead-{i}", "canonical_email": email, "tier_key": "professional", "client_country": "US",
            "tier_label": dispatcher.TIERS[2], "recommended_quote_usd": 1500 + i,
            "title": "Software startup", "description": "B2B software startup with a small team.",
            "website": f"https://business{i}.example", "employee_count": 8, "business_category": "software startup", "industry": "software startup",
            "client_country": "US", "status": "READY_FOR_DISPATCH",
            "contact_hints": {
                "email": email, "mx_verified": True, "outbound_approved": True,
                "website": f"https://business{i}.example", "employee_count": 8,
                "business_category": "software startup", "industry": "software startup",
                "subject": "Relevant software scope idea", "body_text": "A relevant business note.",
                "body_html": "<p>A relevant business note.</p>",
                "business_relevance_score": 0.9,
                "lia_basis": "Publicly listed business contact relevant to our service.",
                "public_business_context": True, "subject_is_truthful": True, "unsubscribe_functional": True,
                "compliance": {"client_country": "US", "business_relevance_score": 0.9,
                    "lia_basis": "Publicly listed business contact relevant to our service.",
                    "public_business_context": True, "subject_is_truthful": True},
                "legal_basis": "legitimate_interest", "email_type": "corporate_personal",
                "jurisdiction": "US", "lia_recorded": True,
                "source_reference": "https://example.com/contact", "public_business_context": True,
                "corporate_subscriber_verified": True, "lia_source_url": "https://example.com/contact",
                "lia_purpose": "B2B software development services outreach",
                "lia_necessity": "Published business email is the available direct professional contact channel",
                "lia_balancing": "One personalized message, opt-out included, no sensitive data",
                "business_relevance_score": 0.9,
            },
        })
    monkeypatch.setattr(dispatcher, "evaluate_compliance",
                        lambda *args, **kwargs: (True, "US", {}, ""))
    now = [datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(dispatcher, "_now", lambda: now[0])
    gaps, sent = [], []
    def sleep(seconds):
        gaps.append(seconds)
        now[0] += timedelta(seconds=seconds)
    def mailer(candidate, headers, environment):
        sent.append(candidate["email"])
        return "resend-message-" + str(len(sent))
    candidates = dispatcher.load_candidates(db, discover=False)
    result = dispatcher.dispatch_batch(candidates, db=db, env=env,
                                        sleep=sleep, mailer=mailer, now=now[0])
    assert len(candidates) == 2
    assert result["cold_sent"] == 2
    assert len(sent) == 2
    assert gaps == [120]
    assert all(row["status"] == "SENT" for row in db.ledger)
    assert {row["recipient_hash"] for row in db.ledger} == {
        dispatcher.email_hash("info@business1.example"),
        dispatcher.email_hash("info@business2.example"),
    }


def test_approve_deal_route_handles_synthetic_and_missing_tokens_without_uuid_lookup():
    source = Path("app/api/approve-deal/route.ts").read_text()
    assert 'if (!token) return htmlPage("Approval link required"' in source
    assert 'if (!token) return NextResponse.json({ ok: false, error: "Approval token is required." }' in source
    synthetic = 'deal.deal_id.startsWith("STAGE4-SYNTHETIC-")'
    assert source.count(synthetic) >= 2
    get_branch = source.index(synthetic)
    supabase_lookup = source.index('fetch(`${baseUrl}/rest/v1/closer_deals')
    assert get_branch < supabase_lookup
    assert "Synthetic verification only. No customer deal or payment was created." in source
