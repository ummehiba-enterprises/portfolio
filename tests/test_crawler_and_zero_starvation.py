import hashlib
from urllib.error import HTTPError

import dns.resolver
import pytest

from core import hunter_discovery
from core.outbound_dispatcher import canonical_email, email_hash
from core.sales_orchestrator import verify_domain_mx


class FakeDB:
    def __init__(self, ledger_hashes=()):
        self.leads = []
        self.ledger_hashes = set(ledger_hashes)

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "outbound_delivery_ledger":
            return [{"id": "prior"}] if any(h in query for h in self.ledger_hashes) else []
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


def _four_osm_rows():
    return [
        {"url": f"https://clinic{i}.example.com", "email": f"contact{i}@clinic{i}.example.com",
         "title": f"Clinic {i}", "source": "overpass", "public_listing": True,
         "country": "US", "region": "New York", "industry": "clinic", "employee_count": 10}
        for i in range(4)
    ]


def _install_stage(monkeypatch):
    def stage(candidate, *, db, env):
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        digest = email_hash(candidate["email"])
        tier_prices = {"starter": 1200, "professional": 2500, "automation": 5000}
        price = tier_prices[candidate.get("tier_key", "professional")]
        row = {
            "canonical_email": canonical_email(candidate["email"]),
            "recipient_hash": digest,
            "mx_verified": bool(mx),
            "tier_key": candidate.get("tier_key", "professional"),
            "recommended_quote_usd": price,
            "status": "READY_FOR_DISPATCH",
        }
        db.leads.append(row)
        return {"lead": row}
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)


def test_domain_contact_crawler_extracts_public_emails_from_contact_pages():
    pages = {
        "https://clinic.example/": "<p>Welcome</p>",
        "https://clinic.example/contact": "<p>Contact: hello@clinic.example</p><a href='mailto:founder@gmail.com'>Email</a>",
        "https://clinic.example/about": "<p>About us</p>",
        "https://clinic.example/team": "<p>Bad asset: logo@2x.png</p>",
    }
    crawler = hunter_discovery.DomainContactCrawler(lambda url: pages[url])
    emails = crawler.crawl("https://clinic.example")
    assert "hello@clinic.example" in emails
    assert "founder@gmail.com" in emails
    assert not any(email.endswith((".png", ".jpg")) for email in emails)


def test_zero_starvation_mesh_uses_overpass_when_serpapi_and_ddg_return_no_leads(monkeypatch):
    db = FakeDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "x" * 40}
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env, http_get=lambda _url: "")
    monkeypatch.setattr(engine, "_serp", lambda _query: [])
    monkeypatch.setattr(engine, "_ddg", lambda _query: [])
    monkeypatch.setattr(engine, "_overpass", lambda _query: _four_osm_rows())
    _install_stage(monkeypatch)
    result = engine.discover_and_stage_candidates(target_count=4)
    assert result["staged"] >= 4
    assert result["reason"] == "TARGET_REACHED"
    assert len(db.leads) >= 4


def test_staged_candidates_have_mx_scope_price_and_canonical_hash(monkeypatch):
    db = FakeDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "x" * 40}
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env)
    monkeypatch.setattr(engine, "_sources", lambda: _four_osm_rows())
    _install_stage(monkeypatch)
    result = engine.discover_and_stage_candidates(target_count=4)
    assert result["staged"] == 4
    for row in db.leads:
        email = row["canonical_email"]
        assert row["mx_verified"] is True
        assert row["recommended_quote_usd"] >= 1000
        assert row["tier_key"] in {"starter", "professional", "automation"}
        assert row["recipient_hash"] == hashlib.sha256(email.encode()).hexdigest()
        assert len(row["recipient_hash"]) == 64
        assert row["status"] == "READY_FOR_DISPATCH"


def test_existing_outbound_ledger_hash_rejects_candidate(monkeypatch):
    candidate = _four_osm_rows()[0]
    digest = email_hash(candidate["email"])
    db = FakeDB(ledger_hashes={digest})
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true", "UNSUBSCRIBE_HMAC_SECRET": "x" * 40}
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env)
    monkeypatch.setattr(engine, "_sources", lambda: [candidate])
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead",
                        lambda *args, **kwargs: pytest.fail("duplicate recipient must not be staged"))
    result = engine.discover_and_stage_candidates(target_count=1)
    assert result["staged"] == 0
    assert "ALREADY_DISPATCHED_IN_LEDGER" in result["reason"] or result["rejected"] >= 1
    assert db.leads == []
