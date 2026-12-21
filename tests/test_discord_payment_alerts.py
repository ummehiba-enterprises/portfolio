import hashlib
import hmac
import json
import pytest

from core.discord_notifier import ROOM_APPROVAL, build_message, build_verified_payment_message


def test_deal_lock_alert_never_mentions_everyone():
    payload = build_message(ROOM_APPROVAL, {"quote_usd": 1500, "lead": "Acme", "scope": "SaaS"})
    assert payload["content"] == ""
    assert "allowed_mentions" not in payload
    assert "Deal locked" in payload["embeds"][0]["title"]


def test_deal_lock_requires_minimum_quote():
    with pytest.raises(ValueError):
        build_message(ROOM_APPROVAL, {"quote_usd": 999})


def _signed(payload, secret):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hmac.new(secret.encode(), canonical, hashlib.sha512).hexdigest()


def test_verified_payment_alert_requires_signed_ipn_and_matching_database_row():
    secret = "a-strong-test-ipn-secret-with-adequate-length"
    payload = {"payment_id": "tx-123", "payment_status": "finished"}
    raw = json.dumps(payload).encode()
    message = build_verified_payment_message(raw, _signed(payload, secret), secret, {
        "provider_payment_id": "tx-123", "status": "PAID_CONFIRMED", "amount_usd": 1200,
    })
    assert message["content"] == "@everyone"
    assert message["allowed_mentions"] == {"parse": ["everyone"]}
    assert message["embeds"][0]["color"] == 15158332


def test_unsigned_or_mismatched_payment_never_alerts():
    secret = "a-strong-test-ipn-secret-with-adequate-length"
    payload = {"payment_id": "tx-123", "payment_status": "finished"}
    raw = json.dumps(payload).encode()
    with pytest.raises(ValueError, match="signature"):
        build_verified_payment_message(raw, "0" * 128, secret, {
            "provider_payment_id": "tx-123", "status": "PAID_CONFIRMED", "amount_usd": 1200,
        })
    with pytest.raises(ValueError, match="database"):
        build_verified_payment_message(raw, _signed(payload, secret), secret, {
            "provider_payment_id": "tx-other", "status": "PAID_CONFIRMED", "amount_usd": 1200,
        })


def test_pending_database_payment_never_alerts():
    secret = "a-strong-test-ipn-secret-with-adequate-length"
    payload = {"payment_id": "tx-123", "payment_status": "finished"}
    with pytest.raises(ValueError, match="database"):
        build_verified_payment_message(json.dumps(payload).encode(), _signed(payload, secret), secret, {
            "provider_payment_id": "tx-123", "status": "PENDING", "amount_usd": 1200,
        })
