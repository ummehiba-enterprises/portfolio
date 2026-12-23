import logging

from core.hunter_discovery import HunterDiscoveryEngine
from core.lead_gatekeeper import validate_lead_compliance, canonicalize_email
from core.outbound_dispatcher import _emit_dispatch_telemetry
from core.outbound_scheduler import _log_queue_diagnostics


class FakeResponse:
    def __init__(self):
        self.read_called = False

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        self.read_called = True
        return b"ok"


def test_dispatch_telemetry_formats_rejection_reasons(monkeypatch):
    captured = {}
    response = FakeResponse()

    def fake_urlopen(request, timeout):
        captured["body"] = request.data.decode()
        captured["timeout"] = timeout
        return response

    monkeypatch.setattr("core.outbound_dispatcher.urlopen", fake_urlopen)
    ok = _emit_dispatch_telemetry({
        "replies_sent": 0, "cold_sent": 0, "skipped": 2, "bounce_rate": 0.0,
        "status": "OK", "staged_this_run": 0, "inspected": 2, "eligible": 0,
        "sent": 0, "resend_message_ids": [], "rejection_reasons": {"missing_permission": 2},
    }, {"DISCORD_BOSS_WEBHOOK_URL": "https://discord.example/webhook"})
    assert ok is True
    assert "missing_permission" in captured["body"]
    assert response.read_called is True


def test_dispatch_telemetry_reports_unconfigured_webhook():
    assert _emit_dispatch_telemetry({}, {}) is False


def test_queue_diagnostics_logs_breakdown_and_missing_dispatch_fields(caplog):
    class DB:
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            assert table == "prospect_research_queue"
            if query == "select=status&limit=1000":
                return [{"status": "RESEARCHED"}, {"status": "RESEARCHED"}, {"status": "NO_PUBLIC_CONTACT"}]
            if query == "select=*&limit=5":
                return [{"id": "row-1", "status": "RESEARCHED", "business_name": "Example Ltd", "website_url": "https://example.com"}]
            raise AssertionError(query)

    with caplog.at_level(logging.INFO):
        _log_queue_diagnostics(DB())
    assert "[QUEUE BREAKDOWN]" in caplog.text
    assert "RESEARCHED" in caplog.text
    assert "[QUEUE SAMPLE]" in caplog.text
    assert "email" in caplog.text
    assert "outbound_approved" in caplog.text


def test_ddg_stops_after_two_empty_results_and_uses_serpapi_fallback(monkeypatch):
    engine = HunterDiscoveryEngine(db=object(), env={"SERPAPI_KEY": "configured-test-key"})
    ddg_calls = []
    serp_calls = []

    def ddg(query):
        ddg_calls.append(query)
        return []

    def serp(query):
        serp_calls.append(query)
        return [{"url": "https://example.com", "title": "Example", "source": "serpapi"}]

    monkeypatch.setattr(engine, "_ddg", ddg)
    monkeypatch.setattr(engine, "_serp", serp)
    results = engine._sources()
    assert len(ddg_calls) == 2
    assert len(serp_calls) == 1
    assert results[0]["source"] == "serpapi"


def test_hunter_logs_missing_public_email(caplog):
    engine = HunterDiscoveryEngine(db=object(), env={})
    with caplog.at_level(logging.INFO):
        assert engine._extract({"url": "", "title": "Example", "source": "test"}) == []
    assert "reason=MISSING_EMAIL" in caplog.text


def test_gatekeeper_logs_suppression_reason(caplog):
    canonical, digest = canonicalize_email("contact@example.com")
    assert canonical
    with caplog.at_level(logging.INFO):
        ok, reason = validate_lead_compliance(
            {"email": "contact@example.com", "domain": "example.com"},
            {digest},
        )
    assert ok is False
    assert reason == "SUPPRESSED"
    assert "reason=SUPPRESSED_DOMAIN" in caplog.text
