from core.circuit_breaker import BounceCircuitBreaker


def test_exactly_two_percent_opens_rolling_bounce_breaker():
    breaker = BounceCircuitBreaker(threshold=0.02)
    for i in range(100):
        breaker.record(hard_bounce=i < 2, at=1000 + i)
    assert breaker.is_open(at=1099) is True


def test_below_two_percent_keeps_breaker_closed():
    breaker = BounceCircuitBreaker(threshold=0.02)
    for i in range(100):
        breaker.record(hard_bounce=i == 0, at=1000 + i)
    assert breaker.is_open(at=1099) is False


def test_old_events_expire_outside_rolling_window():
    breaker = BounceCircuitBreaker(threshold=0.02, window_seconds=100)
    breaker.record(True, at=0)
    breaker.record(False, at=1)
    assert breaker.is_open(at=200) is False
