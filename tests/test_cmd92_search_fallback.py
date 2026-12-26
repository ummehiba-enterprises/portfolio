import json

from core import hunter_discovery


class FakeDB:
    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        return []


def test_tavily_is_used_after_serpapi_returns_no_results(monkeypatch):
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={"TAVILY_API_KEY": "tavily-test-key"}
    )
    calls = {"tavily": 0, "ddg": 0, "brave": 0}
    monkeypatch.setattr(engine, "_serp", lambda _query: [])
    monkeypatch.setattr(engine, "_tavily", lambda _query: calls.__setitem__("tavily", calls["tavily"] + 1) or [
        {"url": "https://small-clinic.test", "title": "Small Clinic", "source": "tavily"}
    ])
    monkeypatch.setattr(engine, "_ddg", lambda _query: calls.__setitem__("ddg", calls["ddg"] + 1) or [])
    monkeypatch.setattr(engine, "_brave", lambda _query: calls.__setitem__("brave", calls["brave"] + 1) or [])
    rows = engine._sources()
    assert rows and rows[0]["source"] == "tavily"
    assert calls["tavily"] == 1
    assert calls["ddg"] == 0
    assert calls["brave"] == 0


def test_tavily_search_uses_documented_endpoint_and_post_payload(monkeypatch):
    observed = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return json.dumps({"results": [
                {"url": "https://small-clinic.test", "title": "Small Clinic", "content": "Local clinic"}
            ]}).encode()

    def fake_urlopen(request, timeout):
        observed["url"] = request.full_url
        observed["method"] = request.get_method()
        observed["payload"] = json.loads(request.data.decode())
        observed["timeout"] = timeout
        return Response()

    monkeypatch.setattr(hunter_discovery, "urlopen", fake_urlopen)
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={"TAVILY_API_KEY": "tavily-test-key"}
    )
    rows = engine._tavily("small clinic contact")
    assert rows[0]["source"] == "tavily"
    assert observed["url"] == "https://api.tavily.com/search"
    assert observed["method"] == "POST"
    assert observed["payload"]["api_key"] == "tavily-test-key"
    assert observed["payload"]["search_depth"] == "basic"
    assert observed["timeout"] <= engine.REQUEST_TIMEOUT_SECONDS
