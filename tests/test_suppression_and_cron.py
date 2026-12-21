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
