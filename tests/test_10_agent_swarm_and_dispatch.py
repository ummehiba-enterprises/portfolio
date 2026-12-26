from datetime import datetime, timedelta, timezone

import pytest

@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda _domain: True)


import dns.resolver

from core.agent_runtime import AGENT_ORDER
from core.deliverability_booster import DeliverabilityBooster
from core.queue_catalyst import QueueCatalyst
from core import outbound_dispatcher as dispatcher
from core.pricing_engine import quote
from core.sales_orchestrator import verify_domain_mx


class FakeDB:
    def __init__(self):
        self.ledger = []
        self.lead_patches = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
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
                    matches_campaign = bool(row.get("campaign_key")) and f"campaign_key=eq.{row['campaign_key']}" in query
                    matches_recipient = bool(row.get("recipient_hash")) and f"recipient_hash=eq.{row['recipient_hash']}" in query
                    if matches_campaign or matches_recipient:
                        row.update(body or {})
                        updated.append(dict(row))
                return updated
            if "status=eq.QUEUED" in query:
                return []
            if "status=in.(CLAIMED,SENT,DELIVERED,HARD_BOUNCED,COMPLAINED)" in query:
                return [r for r in self.ledger if r.get("status") in {"CLAIMED", "SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED"}]
            if "status=in.(DELIVERED,HARD_BOUNCED)" in query:
                return [r for r in self.ledger if r.get("status") in {"DELIVERED", "HARD_BOUNCED"}]
            if "recipient_hash=eq." in query:
                digest = query.split("recipient_hash=eq.", 1)[1].split("&", 1)[0]
                return [r for r in self.ledger if r.get("recipient_hash") == digest]
            return []
        if table in {"suppression_list", "public_contact_rate_limits"}:
            return []
        if table == "platform_leads" and method == "PATCH":
            self.lead_patches.append((query, body))
            return [{"updated": True}]
        return []


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        if domain.endswith(".invalid"):
            raise dns.resolver.NoAnswer()
        return [type("MX", (), {"exchange": "mx.mailhost.test."})()]


def test_ten_agent_registry_and_agent_9_preflight_execute():
    assert AGENT_ORDER == (
        "Scout", "Crawler", "Gatekeeper", "Strategist", "Copywriter",
        "Sentinel", "Closer", "Settlement", "Booster", "Catalyst",
    )
    sent = []
    booster = DeliverabilityBooster(
        env={"RESEND_API_KEY": "test-key", "RESEND_FROM_EMAIL": "contact@ummehiba.agency"},
        transport=lambda candidate, headers, env: sent.append(candidate["email"]) or "mock-message-id",
        health_probe=lambda _key: True,
    )
    message = booster.package_mime(
        {"email": "buyer@example.com", "subject": "Scope idea", "text": "Plain text", "html": "<p>Plain text</p>"},
        {"List-Unsubscribe": "<https://example.com/unsubscribe>"},
    )
    assert message.get_content_type() == "multipart/alternative"
    assert booster.health_check()["status"] == "OK"
    assert booster.validate_sender() == "contact@ummehiba.agency"


def test_queue_catalyst_primes_when_candidate_queue_is_empty():
    class Engine:
        deadline = None

        def _catalog_results(self):
            return [{"url": "https://public-directory.example", "source": "public-directory"}]

    staged = []
    result = QueueCatalyst().prime(
        Engine(),
        lambda rows: staged.extend(rows),
        staged_count=lambda: len(staged),
    )
    assert result["activated"] is True
    assert result["targets_seen"] >= 2
    assert result["staged"] >= 2
    assert staged[0]["source"] == "direct_official_site_feed"


def test_booster_dispatches_two_mock_resend_messages_with_120_second_gap(monkeypatch):
    db = FakeDB()
    env = {
        "ENABLE_AUTONOMOUS_OUTREACH": "true",
        "OUTBOUND_DISPATCHER_READY": "true",
        "PUBLIC_SITE_URL": "https://ummehiba.agency",
        "UNSUBSCRIBE_HMAC_SECRET": "x" * 40,
        "RESEND_API_KEY": "re_test",
        "RESEND_FROM_EMAIL": "contact@ummehiba.agency",
        "GITHUB_RUN_ID": "test-run",
        "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom",
    }
    monkeypatch.setattr(dispatcher, "evaluate_compliance", lambda *args, **kwargs: (True, "US", {}, ""))
    now = [datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(dispatcher, "_now", lambda: now[0])

    gaps = []
    def sleep(seconds):
        gaps.append(seconds)
        now[0] += timedelta(seconds=seconds)

    sent = []
    booster = DeliverabilityBooster(
        env=env,
        transport=lambda candidate, headers, _env: sent.append(candidate["email"]) or "resend-mock-id",
    )
    candidates = [
        {
            "lead_id": f"lead-{i}", "campaign_key": f"campaign-{i}",
            "email": f"info@buyer{i}.com", "tier_label": dispatcher.TIERS[0], "target_budget": 1500,
            "country": "US", "website": f"https://buyer{i}.com", "industry": "small agency", "business_category": "small agency", "employee_count": 5, "source_reference": f"https://buyer{i}.com/contact",
            "public_business_context": True, "corporate_subscriber_verified": True,
            "legal_basis": "legitimate_interest",
            "lia_purpose": "B2B software development services outreach",
            "lia_necessity": "Published business email is the available direct professional contact channel",
            "lia_balancing": "One personalized message, opt-out included, no sensitive data",
            "subject": "Relevant business platform idea", "text": "A short relevant note.",
            "html": "<p>A short relevant note.</p>", "mx_verified": True,
            "outbound_approved": True,
            "compliance": {
                "client_country": "US", "legal_basis": "legitimate_interest", "corporate_subscriber_verified": True, "business_relevance_score": 0.9,
                "lia_basis": "Publicly published business contact relevant to the service.",
                "public_business_context": True, "subject_is_truthful": True,
            },
        }
        for i in (1, 2)
    ]
    result = dispatcher.dispatch_batch(
        candidates, db=db, env=env, sleep=sleep, mailer=booster.send, now=now[0]
    )
    assert result["cold_sent"] == 2
    assert len(sent) == 2
    assert gaps == [120]
    assert all(row["status"] == "SENT" for row in db.ledger)
    assert len(db.lead_patches) == 2


def test_staged_scope_pricing_floor_and_dns_mx_validation():
    mx_hosts = verify_domain_mx("contact@commercial.example", resolver=FakeResolver())
    assert mx_hosts
    assert quote("professional") >= 1000
    assert quote("enterprise") >= 1000


def test_gmail_smtp_primary_is_healthy_booster_when_provider_accepts():
    from scripts.run_sales_engine import _build_agent_stage_telemetry
    agents, _stages = _build_agent_stage_telemetry({
        "discovered": 5, "staged": 2, "mx_verified": 2,
        "cold_sent": 2, "replies_sent": 0,
        "booster_status": "GMAIL_SMTP_PRIMARY",
    })
    assert agents["Booster"] == "OK"


def test_closer_health_reflects_gmail_inbox_connection_not_only_reply_volume():
    from scripts.run_sales_engine import _build_agent_stage_telemetry
    connected, _ = _build_agent_stage_telemetry({
        "discovered": 0, "staged": 0, "mx_verified": 0,
        "cold_sent": 0, "replies_sent": 0, "gmail_inbox_status": "CONNECTED",
    })
    failed, _ = _build_agent_stage_telemetry({
        "discovered": 0, "staged": 0, "mx_verified": 0,
        "cold_sent": 0, "replies_sent": 0, "gmail_inbox_status": "AUTH_FAILED",
    })
    assert connected["Closer"] == "OK"
    assert failed["Closer"] == "DEGRADED"
