"""Regression tests for resilient discovery and non-fabricating catalyst rotation."""
import io
import json
from urllib.error import HTTPError

from core.hunter_discovery import HunterDiscoveryEngine, OverpassDirectEmailExtractor
from core.queue_catalyst import QueueCatalyst, get_catalyst_batch


class EmptyDB:
    def request(self, *args, **kwargs):
        return []


def test_catalyst_batch_rotates_twenty_official_site_targets_without_fabricated_contact_data():
    first = get_catalyst_batch(run_index=0, batch_size=20)
    second = get_catalyst_batch(run_index=1, batch_size=20)

    assert len(first) == len(second) == 20
    assert len({row["url"] for row in first}) == 20
    assert {row["url"] for row in first}.isdisjoint({row["url"] for row in second})
    assert all(row["source"] == "direct_official_site_feed" for row in first + second)
    assert all("email" not in row and "consent_type" not in row
               and "is_permission_verified" not in row for row in first + second)


def test_catalyst_batch_rejects_non_positive_batch_size():
    import pytest
    with pytest.raises(ValueError):
        get_catalyst_batch(batch_size=0)


def test_serpapi_429_opens_per_run_circuit_and_never_retries():
    engine = HunterDiscoveryEngine(
        db=EmptyDB(),
        env={"SERPAPI_API_KEY": "a" * 32},
    )
    calls = []

    def rate_limited(url):
        calls.append(url)
        raise HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b"quota"))

    engine._fetch = rate_limited
    assert engine._serp("first query") == []
    assert engine.serpapi_circuit_open is True
    assert engine._serp("second query") == []
    assert len(calls) == 1


def test_overpass_query_declares_sixty_second_server_timeout():
    query = OverpassDirectEmailExtractor.query_for(51.5072, -0.1276)
    assert "[timeout:60]" in query


def test_catalyst_batch_is_the_same_batch_used_by_prime(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "1")
    catalyst = QueueCatalyst()
    seen = []
    class Engine:
        discovery_target_count = 2
        def _overpass(self, query):
            return []
        def _catalog_results(self):
            return []
    def stage(rows):
        seen.extend(rows)
    result = catalyst.prime(Engine(), stage, staged_count=lambda: 0)
    expected = get_catalyst_batch(run_index=1, batch_size=20)
    assert result["batch_size"] == 20
    assert [row["url"] for row in seen] == [row["url"] for row in expected]


def test_overpass_timeout_fails_over_to_second_endpoint_within_budget(monkeypatch):
    from contextlib import contextmanager
    import core.hunter_discovery as discovery

    calls = []
    @contextmanager
    def response():
        yield io.BytesIO(b'{"elements": []}')

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, timeout))
        if len(calls) == 1:
            raise TimeoutError("primary endpoint timed out")
        return response()

    monkeypatch.setattr(discovery, "urlopen", fake_urlopen)
    monkeypatch.setattr(discovery.time, "sleep", lambda _seconds: None)
    extractor = OverpassDirectEmailExtractor(
        endpoints=("https://primary.example/api", "https://fallback.example/api")
    )
    assert extractor.fetch(region="London", lat=51.5, lon=-0.1, country="UK") == []
    assert len(calls) == 2
    assert calls[0][1] <= 60
    assert calls[1][0] == "https://fallback.example/api"


def test_serpapi_rotates_to_second_key_after_first_key_429():
    import json
    engine = HunterDiscoveryEngine(
        db=EmptyDB(),
        env={"SERPAPI_API_KEY": "a" * 32, "SERPAPI_API_KEY_2": "b" * 32},
    )
    calls = []
    def fetch(url):
        calls.append(url)
        if "api_key=" + "a" * 32 in url:
            raise HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b"quota"))
        return json.dumps({"organic_results": [{"link": "https://example.org", "title": "Example"}]})
    engine._fetch = fetch
    rows = engine._serp("example query")
    assert len(calls) == 2
    assert len(rows) == 1
    assert rows[0]["source"] == "serpapi"
    assert engine.serpapi_circuit_open is False


def test_google_cse_fallback_uses_configured_key_and_engine_id():
    import json
    engine = HunterDiscoveryEngine(
        db=EmptyDB(),
        env={"GOOGLE_CSE_API_KEY": "cse-key", "GOOGLE_CSE_CX": "engine-id"},
    )
    urls = []
    def fetch(url):
        urls.append(url)
        return json.dumps({"items": [{"link": "https://example.org", "title": "Example"}]})
    engine._fetch = fetch
    rows = engine._google_cse("business software")
    assert len(rows) == 1
    assert rows[0]["source"] == "google_cse"
    assert "key=cse-key" in urls[0]
    assert "cx=engine-id" in urls[0]
