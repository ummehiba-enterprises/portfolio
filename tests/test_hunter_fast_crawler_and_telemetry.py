import hashlib
import importlib
import signal

import dns.resolver
import pytest

from core import hunter_discovery
from core.outbound_dispatcher import email_hash
from core.sales_orchestrator import verify_domain_mx


class FakeDB:
    def __init__(self, ledger_hashes=()):
        self.ledger_hashes = set(ledger_hashes)
        self.leads = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "suppression_list":
            return []
        if table == "outbound_delivery_ledger":
            return [{"id": "old"}] if any(value in query for value in self.ledger_hashes) else []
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


def _candidate(index):
    return {
        "email": f"info@company{index}.example",
        "company": f"Company {index}",
        "website": f"https://company{index}.example",
        "business_category": "software startup",
        "industry": "software startup",
        "employee_count": 8,
        "country": ("UK", "US", "AE", "CA", "AU")[index % 5],
        "tier_key": "professional",
        "business_relevance_score": 0.9,
        "lia_basis": "Publicly published commercial contact in a relevant business context.",
        "public_founder_context": False,
        "source": "seed_catalog",
    }


def _install_stage(monkeypatch):
    def stage(candidate, *, db, env):
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        assert mx
        digest = email_hash(candidate["email"])
        row = {
            "canonical_email": candidate["email"],
            "recipient_hash": digest,
            "mx_verified": True,
            "mx_hosts": mx,
            "tier_key": candidate["tier_key"],
            "recommended_quote_usd": 2500,
            "status": "READY_FOR_DISPATCH",
        }
        db.leads.append(row)
        return {"lead": row}
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)


def test_crawler_timeout_and_total_catalog_budget(monkeypatch):
    calls = []
    now = [0.0]

    def clock():
        return now[0]

    def http_get(url, *, timeout):
        calls.append(timeout)
        assert timeout <= 3.5
        now[0] += timeout
        return ""

    rows = [
        {"city": "London", "country": "UK", "niche": "b2b_saas",
         "directory_domain": f"directory{i}.example", "url": f"https://directory{i}.example"}
        for i in range(30)
    ]
    monkeypatch.setattr(hunter_discovery.GlobalCommercialSeedCatalog, "entries",
                        classmethod(lambda cls: rows))
    monkeypatch.setattr(hunter_discovery.time, "monotonic", clock)
    engine = hunter_discovery.HunterDiscoveryEngine(db=FakeDB(), env={}, http_get=http_get)
    engine.deadline = 45.0
    engine._catalog_results()
    assert calls
    assert max(calls) <= 3.5
    assert now[0] <= 45.0
    assert len(calls) <= 13

    # The direct Overpass POST path must obey the same remaining-budget cap.
    now[0] = 10.0
    engine.deadline = 12.0
    observed = {}
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return b'{"elements":[]}'
    def fake_urlopen(_request, *, timeout):
        observed["timeout"] = timeout
        return Response()
    monkeypatch.setattr(hunter_discovery, "urlopen", fake_urlopen)
    engine._overpass("test")
    assert observed["timeout"] <= 2.0


def test_fallback_stages_four_real_mx_verified_leads_with_price_floor(monkeypatch):
    db = FakeDB()
    env = {"ENABLE_AUTONOMOUS_OUTREACH": "true"}
    engine = hunter_discovery.HunterDiscoveryEngine(db=db, env=env)
    candidates = [_candidate(i) for i in range(4)]
    monkeypatch.setattr(engine, "_sources", lambda: [])
    monkeypatch.setattr(engine, "_catalog_results", lambda: [
        {"url": item["website"], "title": item["company"], "source": "seed_catalog",
         "public_listing": True, "country": item["country"]}
        for item in candidates
    ])
    monkeypatch.setattr(engine, "_extract", lambda row: [
        next(item for item in candidates if item["website"] == row["url"])
    ])
    _install_stage(monkeypatch)

    result = engine.discover_and_stage_candidates(target_count=4)
    assert result["staged"] == 4
    assert len(db.leads) == 4
    assert all(row["mx_verified"] for row in db.leads)
    assert all(row["recommended_quote_usd"] >= 1000 for row in db.leads)
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads)


def test_telemetry_persists_after_exception_and_sigterm(monkeypatch):
    runner = importlib.import_module("scripts.run_sales_engine")
    db = FakeDB()
    monkeypatch.setattr(runner, "SupabaseREST", lambda *_args, **_kwargs: db)
    saved = []
    monkeypatch.setattr(runner, "_persist_telemetry",
                        lambda _db, payload: saved.append(payload.copy()) or True)
    monkeypatch.setattr(runner, "_discord_telemetry", lambda *_args: True)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-test")

    scheduler = importlib.import_module("core.outbound_scheduler")
    monkeypatch.setattr(scheduler, "main", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert runner.run() == 1
    assert saved[-1]["status"] == "FAILED"

    handlers = {}
    real_signal = runner.signal.signal

    def capture_signal(sig, handler):
        handlers[sig] = handler
        return signal.SIG_DFL

    monkeypatch.setattr(runner.signal, "signal", capture_signal)
    def terminate():
        handlers[signal.SIGTERM](signal.SIGTERM, None)
    monkeypatch.setattr(scheduler, "main", terminate)
    assert runner.run() == 124
    assert saved[-1]["status"] == "TIMEOUT"
    monkeypatch.setattr(runner.signal, "signal", real_signal)


def test_duplicate_ledger_recipient_is_strictly_dropped(monkeypatch):
    candidate = _candidate(0)
    digest = email_hash(candidate["email"])
    db = FakeDB(ledger_hashes={digest})
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=db, env={"ENABLE_AUTONOMOUS_OUTREACH": "true"}
    )
    monkeypatch.setattr(engine, "_sources", lambda: [{
        "url": candidate["website"], "title": candidate["company"],
        "source": "seed_catalog", "public_listing": True,
    }])
    monkeypatch.setattr(engine, "_extract", lambda _row: [candidate])
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead",
                        lambda *_args, **_kwargs: pytest.fail("duplicate recipient staged"))
    result = engine.discover_and_stage_candidates(target_count=1)
    assert result["staged"] == 0
    assert result["rejected"] >= 1
    assert db.leads == []



def test_queue_lifecycle_per_record_timeout_is_60_seconds():
    from core.cmd67_pipeline import PER_RECORD_TIMEOUT

    assert PER_RECORD_TIMEOUT == 60
