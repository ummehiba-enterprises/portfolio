from core.suppression_manager import SuppressionManager
from core.circuit_breaker import BounceCircuitBreaker
from core.resend_webhook_handler import EventIdempotency, handle_resend_event

def test_recipient_and_domain_suppression_is_immediate():
    manager = SuppressionManager()
    manager.suppress_recipient("a@example.org")
    manager.suppress_domain("blocked.example")
    assert manager.is_suppressed("a@example.org")
    assert manager.is_suppressed("b@blocked.example")

def test_bounce_breaker_opens_at_two_percent():
    breaker = BounceCircuitBreaker(threshold=.02)
    breaker.record(True, at=10)
    breaker.record(False, at=11)
    assert breaker.is_open(at=12)

def test_bounce_window_expires_old_events():
    breaker = BounceCircuitBreaker(threshold=.02, window_seconds=60)
    breaker.record(True, at=1)
    assert not breaker.is_open(at=100)

def test_invalid_svix_signature_has_no_side_effect():
    manager, breaker, idem = SuppressionManager(), BounceCircuitBreaker(), EventIdempotency()
    result = handle_resend_event({"id":"evt1","type":"email.bounced","data":{"to":["a@example.org"]}},
      {"svix-id":"evt1"}, verify_svix=lambda p,h:False, idempotency=idem,
      suppression=manager, breaker=breaker)
    assert not result["accepted"]
    assert not manager.is_suppressed("a@example.org")
    assert len(breaker.events) == 0

def test_duplicate_event_is_idempotent():
    manager, breaker, idem = SuppressionManager(), BounceCircuitBreaker(), EventIdempotency()
    payload={"id":"evt1","type":"email.bounced","data":{"to":["a@example.org"]}}
    headers={"svix-id":"evt1"}
    verify=lambda p,h:True
    first=handle_resend_event(payload,headers,verify_svix=verify,idempotency=idem,suppression=manager,breaker=breaker)
    second=handle_resend_event(payload,headers,verify_svix=verify,idempotency=idem,suppression=manager,breaker=breaker)
    assert first["accepted"] and second["duplicate"]
    assert len(breaker.events)==1
