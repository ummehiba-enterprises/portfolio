import json
import pytest

from core.payment_gate import verify_token
from scripts.run_live_pilot import (
    APPROVAL_BASE, EmailKillSwitch, SupabaseProbe, build_approval_url,
    build_discord_payload, resolve_alias, run,
)

SECRET = "test-only-secret-that-is-at-least-32-bytes"


def test_alias_resolution_prefers_url_names_and_supports_legacy_names():
    assert resolve_alias({"DISCORD_BOSS_WEBHOOK_URL": "new", "DISCORD_BOSS_WEBHOOK": "old"},
                         "DISCORD_BOSS_WEBHOOK_URL", "DISCORD_BOSS_WEBHOOK") == "new"
    assert resolve_alias({"DISCORD_DEAL_WEBHOOK": "legacy"},
                         "DISCORD_DEAL_WEBHOOK_URL", "DEAL_LOCK_WEBHOOK", "DISCORD_DEAL_WEBHOOK") == "legacy"


def test_email_kill_switch_never_sends():
    mailer = EmailKillSwitch()
    assert mailer.blocked is True
    assert mailer.send(to="synthetic@example.invalid")["sent"] is False


def test_dry_run_builds_signed_full_payload_and_asserts_zero_email():
    logs = []
    result = run(["--dry-run"], environ={"DEAL_APPROVAL_HMAC_SECRET": SECRET}, logger=logs.append)
    assert result["mode"] == "dry-run"
    assert result["email_dispatched"] == 0
    assert result["email_kill_switch"] == "verified"
    assert result["supabase"] == result["discord"] == result["dns"] == "skipped"
    url = result["approval_url"]
    assert url.startswith(APPROVAL_BASE + "?token=")
    token = url.split("token=", 1)[1]
    assert verify_token(token, SECRET) == "STAGE4-SYNTHETIC-ACME-PILOT"
    payload = result["synthetic_payload"]
    assert payload["content"].startswith("🚨")
    fields = payload["embeds"][0]["fields"]
    assert fields[0]["value"] == "Acme Pilot Corp"
    assert fields[2]["value"] == "$2,500 / $3,125"
    assert fields[3]["value"] == url
    assert payload["allowed_mentions"] == {"parse": []}
    assert any("APPROVAL URL:" in line for line in logs)


def test_dry_run_uses_deterministic_fallback_when_hmac_secret_is_missing():
    result = run(["--dry-run"], environ={}, logger=lambda _: None)
    assert result["mode"] == "dry-run"
    assert result["email_dispatched"] == 0
    token = result["approval_url"].split("token=", 1)[1]
    assert verify_token(token, "dry_run_test_hmac_secret_32bytes_minimum_len") == "STAGE4-SYNTHETIC-ACME-PILOT"


def test_dry_run_rejects_explicit_short_hmac_secret():
    with pytest.raises(RuntimeError, match="at least 32 bytes"):
        run(["--dry-run"], environ={"DEAL_APPROVAL_HMAC_SECRET": "short"})


def test_live_mode_fails_closed_without_database_credentials():
    with pytest.raises(RuntimeError, match="Supabase"):
        run(["--live-discord"], environ={"DEAL_APPROVAL_HMAC_SECRET": SECRET})


def test_live_mode_requires_valid_readback_before_discord():
    class DB:
        def round_trip(self):
            return {"ok": False}
    called = []
    env = {"DEAL_APPROVAL_HMAC_SECRET": SECRET,
           "SUPABASE_URL": "https://miunbukzbfzhjpbtzmxa.supabase.co",
           "SUPABASE_SERVICE_ROLE_KEY": "test",
           "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/test"}
    with pytest.raises(RuntimeError, match="read-back"):
        run(["--live-discord"], environ=env, supabase_factory=lambda *a: DB(),
            http_sender=lambda *a, **k: called.append(True), logger=lambda _: None)
    assert called == []


def test_live_dispatch_rejects_non_204_discord_response(monkeypatch):
    class DB:
        def round_trip(self):
            return {"ok": True, "write": True, "read": True, "delete": True, "remaining_rows": 0}
    monkeypatch.setattr("scripts.run_live_pilot.mx_probe", lambda *a, **k: {"ok": True})
    env = {"DEAL_APPROVAL_HMAC_SECRET": SECRET,
           "SUPABASE_URL": "https://miunbukzbfzhjpbtzmxa.supabase.co",
           "SUPABASE_SERVICE_ROLE_KEY": "test",
           "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/test"}
    with pytest.raises(RuntimeError, match="HTTP 204"):
        run(["--live-discord"], environ=env, supabase_factory=lambda *a: DB(),
            http_sender=lambda *a, **k: 200, logger=lambda _: None)


def test_live_dispatch_http_error_propagates_without_email(monkeypatch):
    class DB:
        def round_trip(self):
            return {"ok": True}
    monkeypatch.setattr("scripts.run_live_pilot.mx_probe", lambda *a, **k: {"ok": True})
    import urllib.error
    def fail(*a, **k):
        raise urllib.error.HTTPError("https://discord.invalid", 500, "test", {}, None)
    env = {"DEAL_APPROVAL_HMAC_SECRET": SECRET,
           "SUPABASE_URL": "https://miunbukzbfzhjpbtzmxa.supabase.co",
           "SUPABASE_SERVICE_ROLE_KEY": "test",
           "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/test"}
    with pytest.raises(urllib.error.HTTPError):
        run(["--live-discord"], environ=env, supabase_factory=lambda *a: DB(),
            http_sender=fail, logger=lambda _: None)
    assert EmailKillSwitch().send()["sent"] is False


def test_live_dns_failure_blocks_discord_dispatch(monkeypatch):
    class DB:
        def round_trip(self):
            return {"ok": True, "write": True, "read": True, "delete": True, "remaining_rows": 0}
    monkeypatch.setattr("scripts.run_live_pilot.mx_probe", lambda *a, **k: {"ok": False})
    called = []
    env = {"DEAL_APPROVAL_HMAC_SECRET": SECRET,
           "SUPABASE_URL": "https://miunbukzbfzhjpbtzmxa.supabase.co",
           "SUPABASE_SERVICE_ROLE_KEY": "test",
           "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/test"}
    with pytest.raises(RuntimeError, match="DNS MX probe failed"):
        run(["--live-discord"], environ=env, supabase_factory=lambda *a: DB(),
            http_sender=lambda *a, **k: called.append(True), logger=lambda _: None)
    assert called == []


def test_supabase_probe_verifies_delete_with_secondary_read(monkeypatch):
    calls = []
    class Response:
        status = 201
        def __init__(self, payload): self.payload = payload
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.payload).encode()
    def fake_urlopen(request, timeout):
        method = request.get_method()
        calls.append(method)
        if method == "POST":
            return Response([{"id": "pilot-id"}])
        if method == "GET" and calls.count("GET") == 1:
            marker = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)["source_event"][0].removeprefix("eq.")
            return Response([{"id": "pilot-id", "source_event": marker}])
        return Response([])
    import urllib.parse
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = SupabaseProbe("https://example.supabase.co", "test-key").round_trip()
    assert result["ok"] is True
    assert result["delete"] is True
    assert result["remaining_rows"] == 0
    assert calls == ["POST", "GET", "DELETE", "GET"]


def test_supabase_probe_fails_if_delete_is_not_confirmed(monkeypatch):
    calls = []
    class Response:
        status = 201
        def __init__(self, payload): self.payload = payload
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.payload).encode()
    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        if request.get_method() == "POST": return Response([{"id": "pilot-id"}])
        if request.get_method() == "GET" and calls.count("GET") == 1:
            import urllib.parse
            marker = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)["source_event"][0]
            return Response([{"id": "pilot-id", "source_event": marker}])
        if request.get_method() == "DELETE": return Response([])
        return Response([{"id": "pilot-id"}])
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(RuntimeError, match="delete confirmation"):
        SupabaseProbe("https://example.supabase.co", "test-key").round_trip()
    assert calls == ["POST", "GET", "DELETE", "GET"]



def test_supabase_probe_uses_postgrest_headers_and_exact_migration_columns(monkeypatch):
    captured = {}
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return b'[{"id":"row-1"}]'
    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["method"] = request.get_method()
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return Response()
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    probe = SupabaseProbe("https://example.supabase.co/", "service-secret")
    probe._request("POST", "institutional_memory", {
        "category": "provider_reliability",
        "content": "Synthetic heartbeat",
        "source_event": "stage4-test",
        "confidence": 0.5,
    }, operation="write")
    assert captured["url"] == "https://example.supabase.co/rest/v1/institutional_memory"
    assert captured["headers"]["apikey"] == "service-secret"
    assert captured["headers"]["authorization"] == "Bearer service-secret"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["prefer"] == "return=representation"
    assert set(captured["payload"]) == {"category", "content", "source_event", "confidence"}
    assert captured["payload"]["category"] == "provider_reliability"


@pytest.mark.parametrize("operation", ["write", "read", "delete"])
def test_supabase_probe_decodes_http_error_and_redacts_service_key(monkeypatch, operation):
    import io
    import urllib.error
    logs = []
    secret = "service-role-secret-do-not-log"
    error_body = (
        '{"code":"42501","message":"permission denied",'
        '"details":"apikey=' + secret + '"}'
    ).encode("utf-8")
    def fail(*args, **kwargs):
        raise urllib.error.HTTPError(
            "https://example.supabase.co/rest/v1/institutional_memory",
            401, "Unauthorized", {}, io.BytesIO(error_body),
        )
    monkeypatch.setattr("urllib.request.urlopen", fail)
    probe = SupabaseProbe("https://example.supabase.co", secret, logger=logs.append)
    with pytest.raises(urllib.error.HTTPError):
        probe._request("GET", "institutional_memory", operation=operation)
    assert len(logs) == 1
    assert "HTTP 401" in logs[0]
    assert "permission denied" in logs[0]
    assert secret not in logs[0]


def test_supabase_probe_urlencodes_read_and_delete_query_parameters(monkeypatch):
    captured = []
    class Response:
        def __init__(self, payload): self.payload = payload
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.payload).encode()
    def fake_urlopen(request, timeout):
        captured.append((request.get_method(), request.full_url))
        method = request.get_method()
        if method == "POST":
            return Response([{"id": "row-1", "source_event": "stage4-live-pilot-test"}])
        if method == "GET" and len([m for m, _ in captured if m == "GET"]) == 1:
            import urllib.parse
            query = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
            marker = query["source_event"][0].removeprefix("eq.")
            return Response([{"id": "row-1", "source_event": marker}])
        return Response([])
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = SupabaseProbe("https://example.supabase.co", "test-key").round_trip()
    assert result["ok"] is True
    assert "source_event=eq.stage4-live-pilot-" in captured[1][1]
    assert "source_event=eq.stage4-live-pilot-" in captured[2][1]


@pytest.mark.parametrize("payload, expected", [([], []), ({}, []), ({"id": "one"}, [{"id": "one"}])])
def test_supabase_probe_normalizes_list_and_object_response_shapes(payload, expected):
    assert SupabaseProbe._rows(payload) == expected
