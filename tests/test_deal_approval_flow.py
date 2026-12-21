import hashlib
import re
from pathlib import Path

from core.closer_engine import generate_deal_approval_token, verify_approval_token
from core.payment_gate import issue_token

SECRET = "stage4-test-secret-with-at-least-32-bytes"


class FakeTable:
    def __init__(self, db, name):
        self.db, self.name = db, name
    def upsert(self, record, on_conflict=None):
        self.db.rows.setdefault(self.name, []).append(dict(record))
        return self
    def execute(self):
        return {"data": self.db.rows[self.name]}


class FakeDB:
    def __init__(self):
        self.rows = {}
    def table(self, name):
        return FakeTable(self, name)


def test_valid_hmac_synthetic_probe_returns_confirmation_contract():
    token = issue_token({"deal_id": "STAGE4-SYNTHETIC-ACME-PILOT",
                         "company": "Acme Pilot Corp", "tier": "Pilot",
                         "amount": 2500}, SECRET, ttl_seconds=3600, now=1000)
    assert verify_approval_token(token, SECRET, now=1001)["deal_id"].startswith("STAGE4-SYNTHETIC-")
    source = Path("app/api/approve-deal/route.ts").read_text()
    assert "PILOT PROBE VERIFIED" in source
    assert "Synthetic Crypto Invoice Generated" in source
    assert "https://nowpayments.io/payment/?iid=STAGE4-SYNTHETIC-INVOICE" in source


def test_real_deal_uuid_is_persisted_with_payment_discussed_status():
    db = FakeDB()
    result = generate_deal_approval_token(
        db=db, lead={"company": "Example Buyer", "email": "buyer@example.com"},
        tier_key="starter", secret=SECRET, public_url="https://example.test", now=1000)
    row = db.rows["closer_deals"][0]
    assert re.fullmatch(r"[0-9a-f-]{36}", row["id"])
    assert row["id"] == result["deal_id"]
    assert row["status"] == "PAYMENT_DISCUSSED"
    assert row["locked_price"] >= 1000
    assert row["tier"] == "Custom Web Platform MVP"
    assert row["payment_intent_detected_at"]
    token = result["approval_url"].split("token=", 1)[1]
    assert row["approval_token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    source = Path("app/api/approve-deal/route.ts").read_text()
    assert 'status: "PAYMENT_PENDING"' in source
    assert "approved_at: approvedAt" in source
    assert "NOWPAYMENTS_API_KEY" in source
    assert "https://api.nowpayments.io/v1/invoice" in source
    assert "invoice_url: invoiceUrl" in source


def test_tampered_hmac_signature_is_rejected_with_403_contract():
    token = issue_token({"deal_id": "deal-1", "company": "Buyer", "tier": "MVP",
                         "amount": 1000}, SECRET, ttl_seconds=3600, now=1000)
    body, signature = token.split(".")
    tampered = body + "." + ("A" if signature[0] != "A" else "B") + signature[1:]
    assert verify_approval_token(tampered, SECRET, now=1001) is None
    source = Path("app/api/approve-deal/route.ts").read_text()
    assert 'Tampered or Expired Token' in source
    assert ', 403)' in source
    assert "Tampered or Expired Token" in source


def test_expired_hmac_token_is_rejected_with_403_contract():
    token = issue_token({"deal_id": "deal-expired", "company": "Buyer",
                         "tier": "MVP", "amount": 1000},
                        SECRET, ttl_seconds=60, now=1000)
    assert verify_approval_token(token, SECRET, now=1060) is None
    source = Path("app/api/approve-deal/route.ts").read_text()
    assert "Tampered or Expired Token" in source
