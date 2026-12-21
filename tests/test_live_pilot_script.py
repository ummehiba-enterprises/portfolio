import json

from scripts.run_live_pilot import EmailKillSwitch, SupabaseProbe, build_discord_payload, resolve_alias, run


def test_alias_resolution_prefers_url_names_and_supports_legacy_names():
    assert resolve_alias({"DISCORD_BOSS_WEBHOOK_URL": "new", "DISCORD_BOSS_WEBHOOK": "old"},
                         "DISCORD_BOSS_WEBHOOK_URL", "DISCORD_BOSS_WEBHOOK") == "new"
    assert resolve_alias({"DISCORD_DEAL_WEBHOOK": "legacy"},
                         "DISCORD_DEAL_WEBHOOK_URL", "DEAL_LOCK_WEBHOOK", "DISCORD_DEAL_WEBHOOK") == "legacy"
    assert resolve_alias({"SENDER_EMAIL": "sender@example.com"}, "SENDER_EMAIL", "GMAIL_USER") == "sender@example.com"


def test_email_kill_switch_never_sends():
    mailer = EmailKillSwitch()
    assert mailer.blocked is True
    assert mailer.send(to="prospect@example.com", subject="test") == {
        "sent": False, "reason": "email hard-blocked by Stage 4 pilot"
    }


def test_dry_run_performs_no_network_and_reports_zero_email():
    result = run(["--dry-run"], environ={})
    assert result["mode"] == "dry-run"
    assert result["email_dispatched"] == 0
    assert result["discord"] == "skipped"
    assert result["supabase"] == "skipped"


def test_discord_payload_has_synthetic_tag_and_approval_url():
    payload = build_discord_payload("test-token")
    assert "STAGE 4 PILOT TEST - SYNTHETIC LEAD" in payload["content"]
    assert "Acme Pilot Corp" in payload["embeds"][0]["fields"][0]["value"]
    assert "token=test-token" in payload["embeds"][0]["fields"][3]["value"]
    assert payload["allowed_mentions"]["parse"] == []


def test_live_mode_fails_closed_without_production_database_credentials():
    try:
        run(["--live-discord"], environ={})
    except RuntimeError as exc:
        assert "Supabase" in str(exc)
    else:
        raise AssertionError("live mode must require explicit Supabase production credentials")


def test_supabase_probe_cleans_up_even_if_readback_fails(monkeypatch):
    calls = []

    class Response:
        status = 201
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            if len(calls) == 1:
                return json.dumps([{"id": "pilot-id"}]).encode()
            if len(calls) == 2:
                return b"[]"
            return b"[]"

    def fake_urlopen(request, timeout):
        calls.append(request.get_method())
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    probe = SupabaseProbe("https://example.supabase.co", "test-key")
    try:
        result = probe.round_trip()
        assert result["ok"] is False
    finally:
        assert calls == ["POST", "GET", "DELETE"]
