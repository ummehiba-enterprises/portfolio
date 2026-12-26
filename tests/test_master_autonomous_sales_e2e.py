"""Mock-only master lifecycle test: no network, email, or Discord side effects."""

import pytest

@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda _domain: True)
import hashlib
import hmac
import json
from datetime import datetime, timezone

from core.closer_engine import process_inbound_reply
from core.discord_notifier import build_verified_payment_message
from core.outbound_dispatcher import dispatch_batch, email_hash
from core.suppression_manager import SuppressionManager


class MemoryDB:
    def __init__(self):
        self.rows = {"outbound_delivery_ledger": [], "closer_reply_events": [], "closer_deals": []}
    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        rows = self.rows.setdefault(table, [])
        if method == "POST":
            rows.append(dict(body or {}))
            return [dict(body or {})]
        if method == "PATCH":
            return rows
        if table == "outbound_delivery_ledger" and "status=in.(DELIVERED,HARD_BOUNCED)" in query:
            return [r for r in rows if r.get("status") in {"DELIVERED", "HARD_BOUNCED"}]
        if table == "outbound_delivery_ledger":
            return [r for r in rows if r.get("status") in {"CLAIMED", "SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED"}]
        return rows


def test_master_autonomous_sales_lifecycle_is_fully_mocked():
    db = MemoryDB()
    suppression = SuppressionManager()
    external_calls = {"mail": [], "response": [], "discord": []}

    # 1. Synthetic global lead discovery and ingestion.
    lead = {
        "id": "a0c2b4d6-8e10-4f12-9a34-bc56de789012",
        "company": "Acme Pilot Corp",
        "email": "info@example.com", "website": "https://example.com", "business_category": "software startup", "industry": "software startup", "employee_count": 8,
        "tier_key": "professional",
        "mx_verified": True,
        "outbound_approved": True,
        "deal_lock": True,
        "compliance": {
            "client_country": "US",
            "business_relevance_score": 0.95, "legal_basis": "legitimate_interest", "corporate_subscriber_verified": True,
            "subject_is_truthful": True,
        },
    }

    # 2. Suppression and preflight; the mock mailer records but never sends.
    candidate = {
        "lead_id": "pilot-lead-1",
        "campaign_key": "pilot-campaign-1",
        "email": lead["email"], "company": lead["company"], "website": lead["website"], "business_category": lead["business_category"], "industry": lead["industry"], "employee_count": lead["employee_count"],
        "tier_label": "Autonomous AI Agent Suite", "target_budget": 2500, "country": "US",
        "source_reference": "https://example.com/contact", "public_business_context": True,
        "corporate_subscriber_verified": True, "legal_basis": "legitimate_interest",
        "lia_purpose": "B2B software development services outreach",
        "lia_necessity": "Published business email is the available direct professional contact channel",
        "lia_balancing": "One personalized message, opt-out included, no sensitive data",
        "subject": "Relevant project proposal",
        "text": "A tailored proposal for your business.",
        "html": "<p>A tailored proposal for your business.</p>",
        "mx_verified": True,
        "outbound_approved": True,
        "compliance": {**lead["compliance"], "legal_basis": "legitimate_interest", "corporate_subscriber_verified": True},
    }
    environment = {
        "ENABLE_AUTONOMOUS_OUTREACH": "true",
        "OUTBOUND_DISPATCHER_READY": "true",
        "PUBLIC_SITE_URL": "https://example.invalid",
        "UNSUBSCRIBE_HMAC_SECRET": "u" * 40,
        "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, London, WC2H 9JQ",
        "RESEND_API_KEY": "mock-key",
        "RESEND_FROM_EMAIL": "contact@ummehiba.agency",
    }
    dispatched = dispatch_batch(
        [candidate], db=db, env=environment,
        mailer=lambda item, headers, env: external_calls["mail"].append(item["email"]) or "mock-message-1",
        sleep=lambda _: None,
        now=datetime(2026, 12, 21, tzinfo=timezone.utc),
    )
    assert dispatched["sent"] == 1
    assert external_calls["mail"] == [lead["email"]]
    assert any(row.get("recipient_hash") == email_hash(lead["email"]) for row in db.rows["outbound_delivery_ledger"])

    # 3–5. Inbound pricing negotiation, sprint quote, deal lock and ordinary Discord alert.
    result = process_inbound_reply(
        "Interested, but what is your sprint delivery pricing?",
        provider_event_id="mock-inbound-evt-1",
        email=lead["email"],
        lead=lead,
        db=db,
        suppression=suppression,
        secret="d" * 40,
        public_url="https://example.invalid",
        queue_response=lambda message: external_calls["response"].append(message),
        discord_transport=lambda payload: external_calls["discord"].append(payload),
        send_discord=False,
        now=1000,
    )
    assert result["intent"] == "PRICING_NEGOTIATION"
    assert result["proposal"]["base_amount_usd"] == 1800
    assert result["proposal"]["amount_usd"] == 2250
    assert result["response_queued"] is True
    assert result["deal"] is None
    assert db.rows["closer_deals"] == []  # no approval or deal lock before payment intent
    assert external_calls["response"][0]["proposal"]["amount_usd"] == 2250
    assert external_calls["discord"] == []  # no Boss RED alert before payment intent

    payment_result = process_inbound_reply(
        "We accept the $2,250 sprint proposal and are ready to pay the invoice.",
        provider_event_id="mock-inbound-payment-evt-2",
        email=lead["email"], lead=lead, db=db, suppression=suppression,
        secret="d" * 40, public_url="https://example.invalid",
        queue_response=lambda message: external_calls["response"].append(message),
        discord_transport=lambda payload: external_calls["discord"].append(payload),
        send_discord=False, now=1000,
    )
    assert payment_result["intent"] == "PAYMENT_INTENT"
    assert payment_result["deal"]["record"]["status"] == "PAYMENT_DISCUSSED"
    assert payment_result["deal"]["expires_at"]
    assert payment_result["deal"]["pricing"]["final_amount_usd"] == 2250
    assert external_calls["discord"][0]["embeds"][0]["color"] == 15158332
    assert "HIGH-PRIORITY BOSS ALERT" in external_calls["discord"][0]["embeds"][0]["title"]

    # 6. Signed NOWPayments sandbox IPN and matching PAID_CONFIRMED database state.
    secret = "n" * 40
    ipn = {"payment_id": "mock-tx-123", "payment_status": "finished", "price_amount": 2250, "price_currency": "usd"}
    raw = json.dumps(ipn, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    signature = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
    payment_row = {"provider_payment_id": "mock-tx-123", "status": "PAID_CONFIRMED", "amount_usd": 2250}
    alert = build_verified_payment_message(raw, signature, secret, payment_row)
    assert alert["content"] == "@everyone"
    assert alert["allowed_mentions"] == {"parse": ["everyone"]}
    assert alert["embeds"][0]["title"] == "RED — VERIFIED PAYMENT CONFIRMED"

    # No real mailer, HTTP, Supabase, or Discord client is invoked in this test.
    assert external_calls["mail"] == [lead["email"]]
    assert len(external_calls["response"]) == 2
    assert len(external_calls["discord"]) == 1
