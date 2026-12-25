import hashlib

import dns.resolver
import pytest

from core import hunter_discovery
from core.outbound_dispatcher import canonical_email, email_hash
from core.pricing_engine import quote
from core.sales_orchestrator import verify_domain_mx


class FakeDB:
    def __init__(self, ledger_hashes=()):
        self.leads = []
        self.ledger_hashes = set(ledger_hashes)

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "outbound_delivery_ledger":
            return [{"id": "prior"}] if any(value in query for value in self.ledger_hashes) else []
        if table == "platform_leads" and method == "POST":
            row = {**body, "id": str(len(self.leads) + 1)}
            self.leads.append(row)
            return [row]
        return []


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        if domain.endswith(".invalid"):
            raise dns.resolver.NoAnswer()
        return [type("MX", (), {"exchange": "mx.example.test."})()]


def _seed_rows():
    return [
        {"city": "London", "country": "UK", "niche": "medical_dental", "directory_domain": "doctify.com", "url": "https://doctify.com/uk"},
        {"city": "New York", "country": "US", "niche": "b2b_saas", "directory_domain": "g2.com", "url": "https://g2.com/"},
        {"city": "Dubai", "country": "AE", "niche": "property_real_estate", "directory_domain": "propertyfinder.ae", "url": "https://propertyfinder.ae/"},
        {"city": "Toronto", "country": "CA", "niche": "local_services", "directory_domain": "yellowpages.ca", "url": "https://yellowpages.ca/"},
        {"city": "Sydney", "country": "AU", "niche": "medical_dental", "directory_domain": "hotdoc.com.au", "url": "https://hotdoc.com.au/"},
    ]


def _install_stager(monkeypatch):
    def stage(candidate, *, db, env):
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        digest = email_hash(candidate["email"])
        assert mx
        assert quote(candidate.get("tier_key", "starter")) >= 1000
        row = {
            "canonical_email": canonical_email(candidate["email"]),
            "recipient_hash": digest,
            "mx_verified": True,
            "mx_hosts": mx,
            "tier_key": candidate.get("tier_key", "professional"),
            "recommended_quote_usd": quote(candidate.get("tier_key", "professional")),
            "status": "READY_FOR_DISPATCH",
        }
        db.leads.append(row)
        return {"lead": row}
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)


def test_global_catalog_covers_all_requested_countries_and_hubs():
    catalog = hunter_discovery.GlobalCommercialSeedCatalog
    assert {country for _city, country in catalog.CITIES} >= {"UK", "US", "AE", "CA", "AU"}
    assert {city for city, _country in catalog.CITIES} >= {"London", "Manchester", "New York", "San Francisco", "Austin", "Miami", "Dubai", "Abu Dhabi", "Toronto", "Vancouver", "Sydney", "Melbourne"}
    rows = catalog.entries()
    assert all(row["directory_domain"] and row["url"].startswith("https://") for row in rows)
    assert set(catalog.DIRECTORY_DOMAINS) >= {"medical_dental", "property_real_estate", "logistics_supply_chain", "b2b_saas", "ecommerce", "local_services"}


def test_catalog_fallback_stages_four_when_external_search_is_blocked(monkeypatch):
    rows = _seed_rows()[:4]
    monkeypatch.setattr(hunter_discovery.GlobalCommercialSeedCatalog, "entries", classmethod(lambda cls: rows))
    db = FakeDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "s" * 40}

    def http_get(url):
        if any(url.startswith(row["url"]) for row in rows):
            index = next(i for i, row in enumerate(rows) if url.startswith(row["url"]))
            return f'<a href="https://business{index}.example.com">Business</a>'
        host = url.split("/")[2]
        index = int(host.replace("business", "").split(".")[0])
        return f"<p>Public commercial contact: contact{index}@business{index}.example.com</p><p>Team of 10 employees</p>"

    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env, http_get=http_get)
    monkeypatch.setattr(engine, "_sources", lambda: [])
    _install_stager(monkeypatch)
    result = engine.discover_and_stage_candidates(target_count=4)
    assert result["staged"] == 4
    assert result["reason"] == "TARGET_REACHED"
    assert len(db.leads) == 4
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads)


def test_catalog_staging_requires_mx_and_minimum_price(monkeypatch):
    db = FakeDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "s" * 40}
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env)
    candidate = {
        "email": "owner@valid-business.example", "company": "Valid Business",
        "website": "https://valid-business.example", "country": "UK",
        "tier_key": "starter", "lia_basis": "Public commercial directory listing",
        "business_relevance_score": 0.9, "source": "seed_catalog",
    }
    monkeypatch.setattr(engine, "_sources", lambda: [])
    monkeypatch.setattr(engine, "_catalog_results", lambda: [{"url": candidate["website"], "title": candidate["company"], "source": "seed_catalog"}])
    monkeypatch.setattr(engine, "_extract", lambda _row: [candidate])
    _install_stager(monkeypatch)
    result = engine.discover_and_stage_candidates(target_count=1)
    assert result["staged"] == 1
    assert db.leads[0]["mx_verified"] is True
    assert db.leads[0]["recommended_quote_usd"] >= 1000
    assert len(db.leads[0]["recipient_hash"]) == 64


def test_catalog_duplicate_recipient_in_ledger_is_rejected(monkeypatch):
    candidate = {
        "email": "contact@business.example", "company": "Business",
        "website": "https://business.example", "country": "US",
        "tier_key": "professional", "lia_basis": "Public business directory listing",
        "business_relevance_score": 0.9, "source": "seed_catalog",
    }
    digest = email_hash(candidate["email"])
    db = FakeDB(ledger_hashes={digest})
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "s" * 40}
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env)
    monkeypatch.setattr(engine, "_sources", lambda: [])
    monkeypatch.setattr(engine, "_catalog_results", lambda: [{"url": candidate["website"], "title": "Business", "source": "seed_catalog"}])
    monkeypatch.setattr(engine, "_extract", lambda _row: [candidate])
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", lambda *a, **k: pytest.fail("duplicate must not be staged"))
    result = engine.discover_and_stage_candidates(target_count=1)
    assert result["staged"] == 0
    assert result["rejected"] >= 1
    assert db.leads == []


def test_sensitive_query_parameters_are_never_in_hunter_log_urls():
    value = hunter_discovery._safe_log_url(
        "https://api.example.test/search?api_key=secret-token&token=private#fragment"
    )
    assert value == "https://api.example.test/search"
    assert "secret-token" not in value
    assert "private" not in value
    assert "api_key=" not in value
