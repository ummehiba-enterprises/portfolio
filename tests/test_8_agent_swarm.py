import dns.resolver

from core import hunter_discovery
from core.discord_notifier import build_production_sales_cycle_report
from core.outbound_dispatcher import email_hash
from core.pricing_engine import quote
from core.sales_orchestrator import verify_domain_mx
from scripts.run_sales_engine import _build_agent_stage_telemetry


class FakeDB:
    def __init__(self):
        self.leads = []
        self.ledger = set()

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "outbound_delivery_ledger":
            digest = query.split("recipient_hash=eq.", 1)[1].split("&", 1)[0] if "recipient_hash=eq." in query else ""
            return [{"id": "sent"}] if digest in self.ledger else []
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


def _fixture_engine(monkeypatch):
    db = FakeDB()
    pages = {
        f"company{i}.example": f'<a href="mailto:contact@company{i}.example">Contact</a>'
        for i in range(1, 5)
    }

    def http_get(url, *, timeout):
        for host, page in pages.items():
            if host in url:
                return page
        return ""

    engine = hunter_discovery.HunterDiscoveryEngine(
        db=db, env={"ENABLE_AUTONOMOUS_OUTREACH": "true"}, http_get=http_get
    )
    monkeypatch.setattr(engine, "_sources", lambda: [])

    reservoir = [
        {"url": f"https://company{i}.example", "title": f"Company {i}",
         "country": ["US", "UK", "AE", "CA"][i - 1], "source": "reservoir",
         "public_listing": True}
        for i in range(1, 5)
    ]
    monkeypatch.setattr(engine, "_catalog_results", lambda: reservoir)

    def stage(candidate, *, db, env):
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        if not mx:
            raise AssertionError("fixture mailbox must pass MX")
        tier = candidate.get("tier_key", "professional")
        price = quote(tier)
        row = {
            "canonical_email": candidate["email"],
            "recipient_hash": email_hash(candidate["email"]),
            "mx_verified": True,
            "mx_hosts": mx,
            "tier_key": tier,
            "recommended_quote_usd": price,
            "status": "READY_FOR_DISPATCH",
        }
        db.request("platform_leads", method="POST", body=row)
        return {"lead": row, "mx_hosts": mx}

    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)
    return engine, db


def test_ten_agents_initialize_and_report_observed_pipeline_execution():
    counts = {
        "discovered": 4, "crawler_pages": 4, "contacts_extracted": 4,
        "mx_verified": 4, "staged": 4, "cold_sent": 2,
        "inbound_replies_handled": 1, "payment_intents": 1,
        "payment_ipn_verified": 1, "booster_status": "OK", "catalyst_activated": True,
    }
    agents, stages = _build_agent_stage_telemetry(counts)
    expected = {
        "Scout", "Crawler", "Gatekeeper", "Strategist",
        "Copywriter", "Sentinel", "Closer", "Settlement", "Booster", "Catalyst",
    }
    assert set(agents) == expected
    assert all(value in {"OK", "ACTIVE", "STANDBY", "DEGRADED"} for value in agents.values())
    assert agents == {name: "OK" for name in expected}
    assert len(stages) == 13


def test_empty_live_scrape_uses_public_reservoir_and_stages_four_mx_valid_leads(monkeypatch):
    engine, db = _fixture_engine(monkeypatch)
    result = engine.discover_and_stage_candidates(target_count=4)
    assert result["staged"] == 4
    assert len(db.leads) == 4
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads)
    assert all(row["mx_verified"] for row in db.leads)
    assert len({row["recipient_hash"] for row in db.leads}) == 4


def test_reservoir_contains_100_plus_discovery_targets_and_staged_pricing_floor(monkeypatch):
    targets = hunter_discovery.GlobalCommercialSeedCatalog.reservoir_targets()
    assert len(targets) >= 100
    assert {row["country"] for row in targets}.issuperset({"US", "UK", "AE", "CA", "AU"})
    engine, db = _fixture_engine(monkeypatch)
    engine.discover_and_stage_candidates(target_count=4)
    assert all(row["recommended_quote_usd"] >= 1000 for row in db.leads)
    assert all(len(row["recipient_hash"]) == 64 for row in db.leads)
    assert all(row["mx_hosts"] for row in db.leads)


def test_discord_report_has_complete_ten_agent_health_matrix_without_unknown():
    agents = {
        "Scout": "OK", "Crawler": "ACTIVE", "Gatekeeper": "OK",
        "Strategist": "OK", "Copywriter": "STANDBY", "Sentinel": "ACTIVE",
        "Closer": "STANDBY", "Settlement": "STANDBY", "Booster": "STANDBY", "Catalyst": "STANDBY",
    }
    stages = {f"stage_{i}": "STANDBY" for i in range(1, 14)}
    report = build_production_sales_cycle_report({
        "run_id": "test-run", "status": "PARTIAL",
        "agent_health": agents, "pipeline_stages": stages,
    })
    fields = report["embeds"][0]["fields"]
    health = next(field["value"] for field in fields if field["name"] == "10-Agent Health")
    for name in agents:
        assert f"{name}: {agents[name]}" in health
    assert "UNKNOWN" not in health
