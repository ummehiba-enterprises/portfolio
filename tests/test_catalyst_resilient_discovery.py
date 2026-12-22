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
    assert all(row["official_website"] == row["url"] for row in first + second)
    assert all(row["business_category"] in {"financial_services", "professional_services", "property_real_estate", "hospitality", "cybersecurity", "b2b_saas", "software", "ecommerce", "healthcare", "local_services"} for row in first + second)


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
        deadline = None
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



def test_official_site_crawler_captures_business_content_and_company_number():
    from core.hunter_discovery import DomainContactCrawler

    page = """
      <html><body>
      <h1>Example Limited</h1>
      <p>Our services and products help businesses.</p>
      <p>About us and contact us.</p>
      <p>Company number: 12345678</p>
      <a href="mailto:info@example.co.uk">Contact</a>
      </body></html>
    """
    crawler = DomainContactCrawler(lambda _url, **_kwargs: page)
    assert crawler.crawl("https://example.co.uk") == ["info@example.co.uk"]
    assert crawler.last_evidence["business_content_verified"] is True
    assert crawler.last_evidence["company_number"] == "12345678"
    assert crawler.last_evidence["pages_crawled"] == len(crawler.PATHS)
    assert crawler.last_evidence["evidence_captured"] is True
    assert crawler.last_evidence["visible_text_chars"] > 0
    assert crawler.last_evidence["legal_pattern_matches"]



def test_overpass_total_budget_limits_retries(monkeypatch):
    import core.hunter_discovery as discovery

    calls = []
    def unavailable(request, timeout):
        calls.append(timeout)
        raise TimeoutError("simulated unavailable mirror")

    monkeypatch.setattr(discovery, "urlopen", unavailable)
    monkeypatch.setattr(discovery.time, "sleep", lambda _seconds: None)
    extractor = OverpassDirectEmailExtractor(
        endpoints=("https://primary.example/api", "https://fallback.example/api")
    )
    extractor.fetch(region="London", lat=51.5, lon=-0.1, country="UK", timeout=5)
    assert len(calls) == 1
    assert calls[0] <= 5
