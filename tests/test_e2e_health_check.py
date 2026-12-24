from scripts import e2e_health_check as health_check


class FakeResponse:
    status_code = 201

    @staticmethod
    def json():
        return {"ok": True}


def test_inquiry_health_check_uses_non_persisting_post(monkeypatch):
    captured = {}

    def fake_post(url, *, json, timeout):
        captured.update(url=url, payload=json, timeout=timeout)
        return FakeResponse()

    monkeypatch.setattr(health_check.requests, "post", fake_post)

    health_check.check_inquiry_api()

    assert captured["url"] == f"{health_check.BASE_URL}/api/inquiries"
    assert captured["timeout"] == health_check.TIMEOUT
    assert captured["payload"]["name"] == "Health Check"
    assert captured["payload"]["email"] == "health@ummehiba.com"
    assert captured["payload"]["company"] == "Ummehiba"
    assert captured["payload"]["brief"] == "Automated check"
    assert captured["payload"]["honeypot"] == "health-check"
