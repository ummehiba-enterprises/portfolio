"""Resend webhook processing boundary. Verify Svix headers using an injected official verifier."""
from core.suppression_manager import SuppressionManager
from core.circuit_breaker import BounceCircuitBreaker

class EventIdempotency:
    def __init__(self): self.seen=set()
    def claim(self,event_id:str)->bool:
        if not event_id or event_id in self.seen: return False
        self.seen.add(event_id); return True

def handle_resend_event(payload:dict,headers:dict,*,verify_svix, idempotency:EventIdempotency,
                        suppression:SuppressionManager,breaker:BounceCircuitBreaker)->dict:
    if not verify_svix(payload,headers): return {"accepted":False,"reason":"INVALID_SIGNATURE"}
    event_id=headers.get("svix-id") or payload.get("id")
    if not idempotency.claim(event_id): return {"accepted":True,"duplicate":True}
    kind=payload.get("type"); data=payload.get("data") or {}
    recipients=data.get("to") or []
    recipient=recipients[0] if recipients else data.get("email")
    if kind in {"email.bounced","email.complained"} and recipient:
        suppression.suppress_recipient(recipient)
    if kind=="email.bounced": breaker.record(True)
    elif kind in {"email.sent","email.delivered"}: breaker.record(False)
    return {"accepted":True,"duplicate":False,
            "suppressed":bool(recipient and suppression.is_suppressed(recipient)),
            "dispatch_allowed":not breaker.is_open()}
