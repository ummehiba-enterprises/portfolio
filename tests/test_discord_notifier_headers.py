import json

from core.discord_notifier import (
    DISCORD_USER_AGENT,
    ROOM_BOSS,
    discord_request_headers,
    dispatch,
)
from scripts.run_live_pilot import send_discord


def test_live_pilot_discord_post_includes_standard_user_agent(monkeypatch):
    captured = {}

    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout):
        captured["method"] = request.get_method()
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert send_discord(
        "https://discord.com/api/webhooks/synthetic",
        {"content": "synthetic"},
    ) == 204
    assert captured["method"] == "POST"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["user-agent"] == DISCORD_USER_AGENT


def test_discord_notifier_exposes_standard_headers_to_http_transport():
    captured = {}

    def transport(payload, *, headers):
        captured["payload"] = payload
        captured["headers"] = headers

    result = dispatch(
        ROOM_BOSS,
        {"summary": "synthetic"},
        transport=transport,
        send_live=True,
    )

    assert result.sent is True
    assert captured["headers"] == discord_request_headers()
    assert captured["headers"]["Content-Type"] == "application/json"
    assert captured["headers"]["User-Agent"] == DISCORD_USER_AGENT


def test_discord_notifier_preserves_legacy_one_argument_transport():
    captured = []

    result = dispatch(
        ROOM_BOSS,
        {"summary": "synthetic"},
        transport=lambda payload: captured.append(payload),
        send_live=True,
    )

    assert result.sent is True
    assert len(captured) == 1
