import dns.resolver

from core import hunter_discovery
from core.outbound_dispatcher import email_hash
from core.pricing_engine import TIERS, quote
from core.sales_orchestrator import verify_domain_mx
from scripts.run_sales_engine import _build_agent_stage_telemetry


class FakeDB:
    def __init__(self):
        self.leads = []
        self.ledger_hashes = set()

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "outbound_delivery_ledger":
            digest = query.split("recipient_hash=eq.", 1)[1].split("&", 1)[0] if "recipient_hash=eq." in query else ""
            return [{"id": "sent"}] if digest in self.ledger_hashes else []
        if table == "platform_leads" and method == "POST":
            row = {**body, "id": str(len(self.leads) + 1)}
            self.leads.append(row)
            return [row]
        return []


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        if domain.endswith(".invalid"):
            raise dns.resolver.NoAnswer()
        return [type("MX", (), {"exchange": "mx.mailhost.test."})()]


def test_all_ten_agents_and_thirteen_stages_are_populated_without_unknown():
    agents, stages = _build_agent_stage_telemetry({
        "discovered": 4, "staged": 2, "mx_verified": 2,
        "cold_sent": 1, "replies_sent": 0,
        "inbound_replies_handled": 1, "payment_intents": 0,
    })
    assert set(agents) == {"Scout", "Crawler", "Gatekeeper", "Strategist", "Copywriter", "Sentinel", "Closer", "Settlement","Booster","Catalyst"}
    assert len(stages) == 13
    assert all(value not in {"UNKNOWN", None, ""} for value in agents.values())
    assert all(value not in {"UNKNOWN", None, ""} for value in stages.values())
    assert agents == {
        "Scout": "OK", "Crawler": "OK", "Gatekeeper": "OK",
        "Strategist": "OK", "Copywriter": "OK", "Sentinel": "OK",
        "Closer": "OK", "Settlement": "STANDBY", "Booster": "STANDBY", "Catalyst": "STANDBY",
    }


def test_expanded_crawler_paths_stage_two_mock_mx_verified_leads(monkeypatch):
    db = FakeDB()
    requested = []
    pages = {
        "clinic.co.uk/contact-us": '<a href="mailto:contact@clinic.co.uk?subject=Hello">Email</a>',
        "dental.co.uk/get-in-touch": '<a href="mailto:info@dental.co.uk?subject=Hello">Email</a>',
    }

    def http_get(url, *, timeout):
        requested.append(url)
        for key, body in pages.items():
            if key in url:
                return body
        return ""

    crawler = hunter_discovery.DomainContactCrawler(http_get)
    assert crawler.crawl("https://clinic.co.uk") == ["contact@clinic.co.uk"]
    assert crawler.crawl("https://dental.co.uk") == ["info@dental.co.uk"]
    assert any(url.endswith("/get-in-touch") for url in requested)
    assert any(url.endswith("/contact-us") for url in requested)

    engine = hunter_discovery.HunterDiscoveryEngine(
        db=db, env={"ENABLE_AUTONOMOUS_OUTREACH": "true"}, http_get=http_get
    )
    monkeypatch.setattr(engine, "_sources", lambda: [
        {"url": "https://clinic.co.uk", "title": "Clinic Example", "country": "UK",
         "business_category": "medical_dental", "employee_count": 5,
         "source": "seed_catalog", "public_listing": True},
        {"url": "https://dental.co.uk", "title": "Dental Example", "country": "US",
         "business_category": "medical_dental", "employee_count": 8,
         "source": "seed_catalog", "public_listing": True},
    ])
    monkeypatch.setattr(engine, "_catalog_results", lambda: [])

    def stage(candidate, *, db, env):
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        digest = email_hash(candidate["email"])
        tier = candidate.get("tier_key", "professional")
        price = quote(tier)
        row = {"canonical_email": candidate["email"], "recipient_hash": digest,
               "mx_verified": bool(mx), "mx_hosts": mx, "tier_key": tier,
               "recommended_quote_usd": price, "status": "READY_FOR_DISPATCH"}
        db.request("platform_leads", method="POST", body=row)
        return {"lead": row, "mx_hosts": mx}

    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)
    result = engine.discover_and_stage_candidates(target_count=2)
    assert result["staged"] == 2
    assert len(db.leads) == 2
    assert all(row["mx_verified"] for row in db.leads)
    assert all(row["tier_key"] in TIERS for row in db.leads)
    assert all(row["recommended_quote_usd"] >= 1000 for row in db.leads)
    assert quote("custom") >= 5000
    assert {key for key in TIERS if quote(key) >= 1000} == set(TIERS)
    assert all(len(row["recipient_hash"]) == 64 for row in db.leads)
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads)


def test_pricing_tiers_floor_and_ledger_deduplication(monkeypatch):
    db = FakeDB()
    email = "hello@clinic.co.uk"
    digest = email_hash(email)
    assert len(digest) == 64
    db.ledger_hashes.add(digest)

    engine = hunter_discovery.HunterDiscoveryEngine(
        db=db, env={"ENABLE_AUTONOMOUS_OUTREACH": "true"},
        http_get=lambda url, timeout=None: '<a href="mailto:hello@clinic.co.uk">Email</a>',
    )
    monkeypatch.setattr(engine, "_sources", lambda: [
        {"url": "https://clinic.co.uk", "title": "Clinic", "country": "UK",
         "source": "seed_catalog", "public_listing": True},
    ])
    # Keep this pricing/deduplication test independent of fallback sources.
    monkeypatch.setattr(engine, "_overpass", lambda query: [])
    monkeypatch.setattr(engine, "_catalog_results", lambda: [])
    from core.queue_catalyst import QueueCatalyst
    monkeypatch.setattr(
        QueueCatalyst, "prime",
        lambda self, *args, **kwargs: {"activated": False, "targets_seen": 0, "staged": 0},
    )
    result = engine.discover_and_stage_candidates(target_count=1)
    assert result["staged"] == 0
    assert result["rejected"] == 1
    assert len(db.leads) == 0
    assert hunter_discovery.email_hash(email) == digest
