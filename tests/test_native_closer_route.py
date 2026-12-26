"""Contract/integration checks for the native Next.js closer route.

The route itself is exercised by Next.js build/type checking; these Python tests
cross-check the shared pricing contract and the inbound-to-native route wiring.
No external service is contacted.
"""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
CLOSER = ROOT / "app/api/closer/route.ts"
INBOUND = ROOT / "app/api/webhooks/inbound-reply/route.ts"


def test_native_closer_route_is_app_router_node_runtime():
    source = CLOSER.read_text()
    assert 'export const runtime = "nodejs"' in source
    assert "export async function POST" in source
    assert "timingSafeEqual" in source
    assert "DEAL_APPROVAL_HMAC_SECRET" in source
    assert "X-Ummehiba-Signature" not in source  # header is validated by signed digest, not trusted as data


def test_native_route_implements_all_intents_and_tier_floor():
    source = CLOSER.read_text()
    for intent in ("INTERESTED", "TECHNICAL_OBJECTION", "PRICING_NEGOTIATION", "SCOPE_REQUEST", "PAYMENT_INTENT", "OPT_OUT"):
        assert intent in source
    assert "const MIN_USD = 1000" in source
    assert "const SPRINT_MULTIPLIER = 1.25" in source
    assert "const MAX_DISCOUNT = 10" in source
    assert "Custom Web Platform MVP" in source
    assert "Custom Enterprise Architecture" in source


def test_stop_path_persists_suppression_and_returns_before_deal_creation():
    source = CLOSER.read_text()
    stop = source.index('if (intent === "OPT_OUT")')
    next_deal = source.index('const dealId = stableUuid(eventId)', stop)
    stop_block = source[stop:next_deal]
    assert 'supabase("suppression_list", "POST"' in stop_block
    assert 'status: "SUPPRESSED"' in stop_block
    assert "return json(200" in stop_block
    assert 'supabase("closer_deals", "POST"' not in stop_block


def test_sprint_negotiation_persists_deal_and_response_queue_and_notifies_discord():
    source = CLOSER.read_text()
    assert 'const baseAmount = Number.isFinite(recommendedQuote)' in source
    assert 'Math.round(baseAmount * SPRINT_MULTIPLIER * 100) / 100' in source
    assert 'supabase("closer_deals", "POST"' in source
    assert 'supabase("outbound_delivery_ledger", "POST"' in source
    assert "DISCORD_DEAL_WEBHOOK_URL" in source
    assert '"/api/approve-deal?token="' in source


def test_inbound_webhook_defaults_to_local_native_route_with_internal_signature():
    source = INBOUND.read_text()
    assert 'new URL("/api/closer", origin).toString()' in source
    assert "DEAL_APPROVAL_HMAC_SECRET" in source
    assert "X-Ummehiba-Timestamp" in source
    assert "X-Ummehiba-Signature" in source


def test_payment_intent_triggers_boss_red_alert_and_48h_approval():
    source = CLOSER.read_text()
    assert '"PAYMENT_INTENT"' in source
    assert "invoice" in source and "PAYMENT_INTENT" in source
    assert "DISCORD_BOSS_WEBHOOK_URL" in source
    assert "15158332" in source
    assert "PAYMENT_DISCUSSED" in source
    assert "approval_expires_at" in source
    assert "findLeadByEmail" in source
    assert "Payment approval signing is not configured." in source
    assert "Boss payment alert webhook is not configured." in source

def test_price_contract_for_requested_sprint_quote():
    source = CLOSER.read_text()
    professional = re.search(r'\{ key: "professional", label: "Autonomous AI Agent Suite", price: (\d+) \}', source)
    assert professional
    base = int(professional.group(1))
    assert base == 2500
    assert base * 1.25 == 3125


def test_native_closer_is_idempotent_for_retried_inbound_events():
    source = CLOSER.read_text()
    assert "function stableUuid(value: string)" in source
    assert 'const campaignKey = "closer:" + eventId' in source
    assert 'status: "ALREADY_QUEUED"' in source
    assert '"resolution=ignore-duplicates,return=representation"' in source
    assert '"?on_conflict=id"' in source


def test_native_closer_only_creates_approval_lock_for_payment_intent():
    source = CLOSER.read_text()
    assert 'const dealLock = intent === "PAYMENT_INTENT";' in source
    assert "Boolean(leadContext.deal_lock)" not in source
