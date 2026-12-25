import hashlib
import json
from urllib.error import HTTPError

import dns.resolver
import pytest

from core import hunter_discovery
from core.outbound_dispatcher import canonical_email, email_hash
from core.sales_orchestrator import verify_domain_mx


class FakeDB:
    def __init__(self):
        self.leads = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table in {"suppression_list", "outbound_delivery_ledger"}:
            return []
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


def test_discovery_uses_keyless_duckduckgo_without_serpapi_dependency(monkeypatch):
    calls = {"ddg": 0, "overpass": 0, "serp": 0}

    def http_get(url):
        if "serpapi.com" in url:
            raise HTTPError(url, 429, "quota exhausted", {}, None)
        return '<a class="result__a" href="https://clinic.example">Clinic</a>'

    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={}, http_get=http_get
    )
    monkeypatch.setattr(engine, "_ddg", lambda query: calls.__setitem__("ddg", calls["ddg"] + 1) or [])
    monkeypatch.setattr(engine, "_overpass", lambda query: calls.__setitem__("overpass", calls["overpass"] + 1) or [])
    monkeypatch.setattr(engine, "_serp", lambda query: calls.__setitem__("serp", calls["serp"] + 1) or [])
    engine._sources()
    assert calls["ddg"] > 0
    assert calls["serp"] == 0
    assert calls["overpass"] == 0


def test_duckduckgo_extraction_keeps_public_founder_email_and_rejects_assets():
    html = """
      <p>Commercial contact: hello@sampleclinic.com</p>
      <p>Founder: jane.doe+sales@gmail.com</p>
      <p>Bad assets: logo@2x.png banner@3x.jpg</p>
    """
    engine = hunter_discovery.HunterDiscoveryEngine(db=FakeDB(), env={}, http_get=lambda _url: html)
    rows = engine._extract({
        "url": "https://sampleclinic.com", "title": "Sample Clinic",
        "source": "duckduckgo", "public_listing": True,
    })
    emails = {row["email"] for row in rows}
    assert "hello@sampleclinic.com" in emails
    assert "janedoe@gmail.com" in emails
    assert not any(email.endswith((".png", ".jpg")) for email in emails)
    assert canonical_email("Jane.Doe+tag@gmail.com") == "janedoe@gmail.com"


def test_overpass_website_less_commercial_listing_gets_mvp_tier():
    engine = hunter_discovery.HunterDiscoveryEngine(db=FakeDB(), env={})
    rows = engine._extract({
        "url": "", "email": "owner@gmail.com", "title": "Local Dental Practice",
        "source": "overpass", "public_listing": True,
        "commercial_without_website": True, "country": "AE",
    })
    assert len(rows) == 1
    assert rows[0]["tier_key"] == "starter"
    assert rows[0]["scope_label"] == "Custom Web Platform MVP"
    assert rows[0]["price_range_usd"] == [1000, 1500]


def test_auto_replenishment_stages_four_mx_verified_hash_deduped_leads(monkeypatch):
    db = FakeDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "x" * 40}
    candidates = [{
        "email": f"buyer{index}@company{index}.test",
        "company": f"Company {index}", "website": f"https://company{index}.test",
        "country": "US", "tier_key": "professional",
        "business_relevance_score": 0.9, "lia_basis": "Public business contact listing",
        "public_business_context": True, "source": "duckduckgo",
    } for index in range(4)]
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env)
    monkeypatch.setattr(engine, "_sources", lambda: [
        {"url": item["website"], "title": item["company"], "source": "duckduckgo"}
        for item in candidates
    ])
    monkeypatch.setattr(engine, "_extract", lambda result: [
        next(item for item in candidates if item["website"] == result["url"])
    ])

    def stage(candidate, *, db, env):
        # Exercise the same MX helper used by production staging.
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        assert mx
        digest = email_hash(candidate["email"])
        assert len(digest) == 64 and digest == hashlib.sha256(candidate["email"].encode()).hexdigest()
        row = {
            "id": str(len(db.leads) + 1), "canonical_email": candidate["email"],
            "tier_key": candidate["tier_key"], "recommended_quote_usd": 2500,
            "status": "READY_FOR_DISPATCH",
        }
        db.leads.append(row)
        return {"lead": row}
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)

    result = engine.discover_and_stage_candidates(target_count=4)
    assert result["staged"] == 4
    assert result["reason"] == "TARGET_REACHED"
    assert len(db.leads) == 4
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads)
    assert all(row["recommended_quote_usd"] >= 1000 for row in db.leads)



def test_serpapi_quota_exhaustion_falls_back_to_duckduckgo(monkeypatch, caplog):
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={"SERPAPI_API_KEY": "s" * 32}
    )
    calls = {"ddg": 0, "brave": 0}

    def serp(_query):
        engine.serpapi_circuit_open = True
        return []

    def ddg(_query):
        calls["ddg"] += 1
        return [{"url": "https://clinic.example", "title": "Clinic", "source": "duckduckgo"}]

    monkeypatch.setattr(engine, "_serp", serp)
    monkeypatch.setattr(engine, "_ddg", ddg)
    monkeypatch.setattr(engine, "_brave", lambda _query: calls.__setitem__("brave", calls["brave"] + 1) or [])
    rows = engine._sources()
    assert rows and rows[0]["source"] == "duckduckgo"
    assert calls["ddg"] > 0
    assert calls["brave"] == 0
    assert "monthly quota exhausted, switching to DDG/Brave" in caplog.text


def test_brave_is_secondary_fallback_when_duckduckgo_returns_empty(monkeypatch):
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={"BRAVE_SEARCH_API_KEY": "brave-test-key"}
    )
    calls = {"brave": 0}
    monkeypatch.setattr(engine, "_ddg", lambda _query: [])
    monkeypatch.setattr(engine, "_brave", lambda _query: calls.__setitem__("brave", calls["brave"] + 1) or [
        {"url": "https://brave-clinic.example", "title": "Brave Clinic", "source": "brave"}
    ])
    rows = engine._sources()
    assert rows and rows[0]["source"] == "brave"
    assert calls["brave"] > 0


def test_brave_search_uses_documented_endpoint_and_subscription_header(monkeypatch):
    observed = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return json.dumps({"web": {"results": [
                {"url": "https://clinic.example", "title": "Clinic", "description": "Public business"}
            ]}}).encode()

    def fake_urlopen(request, timeout):
        observed["url"] = request.full_url
        observed["key"] = request.get_header("X-subscription-token")
        observed["timeout"] = timeout
        return Response()

    monkeypatch.setattr(hunter_discovery, "urlopen", fake_urlopen)
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={"BRAVE_SEARCH_API_KEY": "brave-test-key"}
    )
    rows = engine._brave("clinic website")
    assert rows[0]["source"] == "brave"
    assert observed["url"].startswith("https://api.search.brave.com/res/v1/web/search?q=")
    assert observed["key"] == "brave-test-key"
    assert observed["timeout"] <= engine.REQUEST_TIMEOUT_SECONDS
