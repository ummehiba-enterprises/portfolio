import base64
import json
from pathlib import Path

import pytest

from core.payment_gate import issue_token, verify_token

SECRET = "approval-route-test-secret-with-at-least-32-bytes"


def payload_from(token):
    body = token.split(".", 1)[0]
    body += "=" * (-len(body) % 4)
    return json.loads(base64.urlsafe_b64decode(body))


def test_valid_approval_token_contains_authenticated_deal_fields():
    token = issue_token({
        "deal_id": "deal-test-001",
        "company": "Example Ltd",
        "tier": "Growth Suite",
        "amount": 499,
    }, SECRET, ttl_seconds=600, now=1_900_000_000)
    assert verify_token(token, SECRET, now=1_900_000_001) == "deal-test-001"
    claims = payload_from(token)
    assert claims["company"] == "Example Ltd"
    assert claims["tier"] == "Growth Suite"
    assert claims["amount"] == 499
    assert claims["exp"] == 1_900_000_600


def test_expired_approval_token_is_rejected():
    token = issue_token({"deal_id": "expired", "company": "X", "tier": "Y", "amount": 100},
                        SECRET, ttl_seconds=60, now=1_900_000_000)
    assert verify_token(token, SECRET, now=1_900_000_060) is None


def test_tampered_approval_token_is_rejected():
    token = issue_token({"deal_id": "tamper", "company": "X", "tier": "Y", "amount": 100},
                        SECRET, ttl_seconds=60, now=1_900_000_000)
    body, signature = token.split(".", 1)
    changed = ("A" if body[0] != "A" else "B") + body[1:] + "." + signature
    assert verify_token(changed, SECRET, now=1_900_000_001) is None


def test_route_get_and_post_contract_and_crawler_safety():
    source = Path("app/api/approve-deal/route.ts").read_text()
    get_handler = source.split("export async function GET", 1)[1].split(
        "export async function POST", 1
    )[0]
    post_handler = source.split("export async function POST", 1)[1]
    assert "searchParams.get(\"token\")" in get_handler
    assert "403" in get_handler and "400" in get_handler
    assert "Approve &amp; Generate Invoice" in get_handler
    assert 'method:"POST"' in get_handler
    assert "fetch(" in get_handler  # browser-only explicit POST action
    assert "round_trip" not in get_handler and "portfolio_deal_status_events" not in get_handler
    assert "timingSafeEqual" in source
    assert "createHmac" in source
    assert "request.json()" in post_handler
    assert "PAYMENT_PENDING" in post_handler
    assert "invoice_url" in post_handler
    assert "NOWPAYMENTS_API_KEY" in post_handler
    assert "closer_deals" in post_handler


def test_route_has_no_get_side_effect_and_requires_supabase_write():
    source = Path("app/api/approve-deal/route.ts").read_text()
    get_handler = source.split("export async function GET", 1)[1].split(
        "export async function POST", 1
    )[0]
    assert "SUPABASE_SERVICE_ROLE_KEY" not in get_handler
    assert 'status: 503' in source
    assert 'status: 502' in source
