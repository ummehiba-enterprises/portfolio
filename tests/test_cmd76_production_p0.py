from datetime import datetime, timezone

from core.cmd67_pipeline import process_researched_queue
from core.outbound_dispatcher import DispatchError, _provider_error_details
from scripts.run_sales_engine import _persist_telemetry


class TelemetryDB:
    def __init__(self):
        self.calls = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        self.calls.append((table, method, query, body, prefer))
        if table == "outbound_delivery_ledger":
            return [{"status": "SENT"}, {"status": "HARD_BOUNCED"}]
        return [{"run_id": body["run_id"]}]


def test_sales_run_telemetry_upsert_uses_run_id_conflict_target():
    db = TelemetryDB()
    payload = {
        "run_id": "run-123", "discovered": 10, "staged": 2, "rejected": 8,
        "mx_verified": 2, "cold_sent": 1, "replies_sent": 0, "status": "PARTIAL",
        "bounces": 1, "duration_ms": 12345, "gmail_inbox_status": "CONNECTED",
    }
    assert _persist_telemetry(db, payload) is True
    table, method, query, body, prefer = next(call for call in db.calls if call[0] == "sales_engine_runs")
    assert table == "sales_engine_runs" and method == "POST"
    assert query == "on_conflict=run_id"
    assert body["discovered_count"] == 10
    assert body["rejected_count"] == 8
    assert body["bounces_count"] == 1
    assert body["gmail_inbox_status"] == "CONNECTED"
    assert body["duration_ms"] == 12345
    assert "resolution=merge-duplicates" in prefer


def test_provider_failure_details_are_actionable_and_redacted():
    exc = DispatchError(
        "Resend rejected contact@example.com using secret-resend-key",
        http_status=403, provider_code="domain_not_verified",
    )
    details = _provider_error_details(exc, {"RESEND_API_KEY": "secret-resend-key"})
    assert details["error_type"] == "DispatchError"
    assert details["http_status"] == 403
    assert details["provider_code"] == "domain_not_verified"
    assert "secret-resend-key" not in details["error_message"]
    assert "contact@example.com" not in details["error_message"]


class RotationDB:
    def __init__(self):
        self.patches = []
        self.query = ""

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if method == "GET":
            self.query = query
            return [{
                "id": "queue-1", "status": "RESEARCHED", "domain": None,
                "last_processed_at": None, "created_at": "2026-01-01T00:00:00Z",
            }]
        self.patches.append((query, body))
        return [body]


def test_queue_rotation_orders_oldest_attempt_first_and_checkpoints_every_outcome():
    db = RotationDB()
    result = process_researched_queue(db, {}, limit=1)
    assert result["processed"] == 1
    assert "order=last_processed_at.asc.nullsfirst,created_at.asc" in db.query
    assert len(db.patches) == 3  # atomic claim, terminal status, final attempt checkpoint
    assert "last_processed_at" in db.patches[0][1]
    assert db.patches[0][1]["last_processed_at"] != db.patches[2][1]["last_processed_at"]
    assert db.patches[1][1]["status"] == "NO_WEBSITE"
    assert "last_processed_at" in db.patches[2][1]


def test_payment_invoice_and_ipn_share_the_same_persisted_contract():
    root = __import__("pathlib").Path(__file__).resolve().parents[1]
    migration = (root / "supabase/migrations/202612240002_cmd76_production_p0_integrity.sql").read_text()
    approval = (root / "app/api/approve-deal/route.ts").read_text()
    ipn = (root / "app/api/nowpayments-ipn/route.ts").read_text()
    assert "provider_invoice_id text not null unique" in migration
    assert "provider_payment_id text unique" in migration
    assert "/api/nowpayments-ipn" in approval
    assert "client_orders?on_conflict=order_id" in approval
    assert "provider_invoice_id=eq." in ipn
    assert "provider_payment_id:paymentId" in ipn



def test_sales_telemetry_counts_casl_as_a_distinct_lawful_basis():
    import json
    from scripts.run_sales_engine import _counts_from_output

    output = json.dumps({
        "discovery": {
            "staged": 2,
            "staged_leads": [
                {"email": "partnerships@example.ca", "legal_basis": "implied_consent_casl"},
                {"email": "info@example.co.uk", "legal_basis": "legitimate_interest_pecr"},
            ],
            "passed_casl": 1,
            "passed_legitimate_interest": 1,
        },
        "dispatch": {"cold_sent": 0, "replies_sent": 0},
    })
    counts = _counts_from_output(output)
    assert counts["passed_casl"] == 1
    assert counts["passed_legitimate_interest"] == 1


def test_sales_telemetry_preserves_dispatch_inspected_and_eligible_counts():
    import json
    from scripts.run_sales_engine import _counts_from_output

    counts = _counts_from_output(json.dumps({
        "discovery": {"discovered": 18, "staged": 0},
        "dispatch": {"inspected": 20, "eligible": 2, "sent": 1,
                     "cold_sent": 1, "replies_sent": 0},
    }))
    assert counts["inspected"] == 20
    assert counts["eligible"] == 2
    assert counts["cold_sent"] == 1
