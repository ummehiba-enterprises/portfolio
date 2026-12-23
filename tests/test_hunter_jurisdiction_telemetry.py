import logging

from core.hunter_discovery import _count_hunter_jurisdictions


def test_hunter_jurisdiction_counter_classifies_every_discovered_lead():
    leads = [
        {"country": "United States", "website": "https://example.com"},
        {"country": "United Kingdom", "website": "https://example.co.uk"},
        {"country": "Canada", "website": "https://example.ca"},
        {"country": "Australia", "website": "https://example.au"},
        {"country": "Germany", "website": "https://example.de"},
        {"website": "https://example.com"},
    ]

    assert dict(_count_hunter_jurisdictions(leads)) == {
        "US": 1,
        "UK": 1,
        "CA": 1,
        "AU": 1,
        "EU": 1,
        "GLOBAL": 1,
    }


def test_hunter_jurisdiction_counter_handles_empty_discovery():
    assert dict(_count_hunter_jurisdictions([])) == {}


def test_hunter_jurisdiction_counter_keeps_classification_errors_visible(monkeypatch, caplog):
    import core.hunter_discovery as hunter

    def broken_classifier(_lead):
        raise RuntimeError("classifier unavailable")

    monkeypatch.setattr(hunter, "detect_jurisdiction", broken_classifier)
    with caplog.at_level(logging.ERROR):
        counts = hunter._count_hunter_jurisdictions([{"website": "https://example.com"}])

    assert dict(counts) == {"CLASSIFICATION_ERROR": 1}
    assert "classification failed" in caplog.text
