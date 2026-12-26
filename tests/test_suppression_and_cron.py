from datetime import datetime, timedelta, timezone

from core.outbound_scheduler import canonical_email, eligible_to_dispatch


def test_email_canonicalization():
    assert canonical_email("  SALES@Example.COM ") == "sales@example.com"


def test_suppressed_email_blocked_by_address():
    ok, reason = eligible_to_dispatch(
        "sales@example.com",
        suppression_rows=[{"canonical_email": "sales@example.com", "email_hash": "x"}],
        recent_dispatches=[], rate_limit_rows=[],
    )
    assert not ok and reason == "suppressed"


def test_suppressed_email_blocked_by_hash():
    import hashlib
    email = "sales@example.com"
    digest = hashlib.sha256(email.encode()).hexdigest()
    ok, reason = eligible_to_dispatch(email, suppression_rows=[{"email_hash": digest}],
                                      recent_dispatches=[], rate_limit_rows=[])
    assert not ok and reason == "suppressed"


def test_public_contact_rate_limit_blocks_dispatch():
    ok, reason = eligible_to_dispatch("sales@example.com", suppression_rows=[],
                                      recent_dispatches=[], rate_limit_rows=[{"blocked": True}])
    assert not ok and reason == "public_contact_rate_limited"


def test_rolling_24_hour_cap_blocks_dispatch():
    now = datetime.now(timezone.utc)
    history = [{"sent_at": (now - timedelta(minutes=i + 1)).isoformat()} for i in range(24)]
    ok, reason = eligible_to_dispatch("sales@example.com", suppression_rows=[],
                                      recent_dispatches=history, rate_limit_rows=[], now=now)
    assert not ok and reason == "rolling_24h_cap"


def test_minimum_gap_is_enforced():
    now = datetime.now(timezone.utc)
    history = [{"sent_at": (now - timedelta(seconds=60)).isoformat()}]
    ok, reason = eligible_to_dispatch("sales@example.com", suppression_rows=[],
                                      recent_dispatches=history, rate_limit_rows=[], now=now)
    assert not ok and reason == "minimum_inter_email_gap"


def test_eligible_address_passes_policy_only():
    ok, reason = eligible_to_dispatch("sales@example.com", suppression_rows=[],
                                      recent_dispatches=[], rate_limit_rows=[])
    assert ok and reason == "eligible"


def test_invalid_address_fails_closed():
    ok, reason = eligible_to_dispatch("not-an-email", suppression_rows=[],
                                      recent_dispatches=[], rate_limit_rows=[])
    assert not ok and reason == "invalid_email"


def test_per_run_cap_blocks_third_dispatch():
    ok, reason = eligible_to_dispatch("sales@example.com", suppression_rows=[],
                                      recent_dispatches=[], rate_limit_rows=[],
                                      run_dispatch_count=2)
    assert not ok and reason == "per_run_cap"


def test_corrupt_dispatch_ledger_fails_closed():
    ok, reason = eligible_to_dispatch("sales@example.com", suppression_rows=[],
                                      recent_dispatches=[{"sent_at": "not-a-timestamp"}],
                                      rate_limit_rows=[])
    assert not ok and reason == "invalid_dispatch_ledger_timestamp"



def test_scheduler_runs_only_one_explicit_discovery_pass(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    import core.hunter_discovery as hunter
    import core.outbound_scheduler as scheduler

    calls = {"load": [], "discover": 0, "target": None}

    class FakeDB:
        def request(self, table, **_kwargs):
            assert table in {"prospect_research_queue", "outbound_delivery_ledger"}
            return []

    class FakeHunter:
        def __init__(self, *, db):
            self.db = db
        def discover_and_stage_candidates(self, target_count):
            calls["discover"] += 1
            calls["target"] = target_count
            return {"discovered": 0, "staged": 0, "rejected": 0}

    def fake_load(_db, *, discover=True, diagnostics=None):
        calls["load"].append(discover)
        return []

    monkeypatch.setenv("ENABLE_AUTONOMOUS_OUTREACH", "true")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-key")
    monkeypatch.setattr(dispatcher, "SupabaseREST", lambda *_args, **_kwargs: FakeDB())
    monkeypatch.setattr(dispatcher, "load_candidates", fake_load)
    monkeypatch.setattr(dispatcher, "dispatch_batch", lambda *_args, **_kwargs: {"cold_sent": 0})
    monkeypatch.setattr(hunter, "HunterDiscoveryEngine", FakeHunter)
    monkeypatch.setattr(scheduler, "_research_queue_exact_count", lambda _db: 0)

    assert scheduler.main() == 0
    assert calls["load"] == [False, False]
    assert calls["discover"] == 1
    assert calls["target"] == 10
