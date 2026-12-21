"""Framework-neutral, bot-safe two-step deal approval handler.

Inject a repository implementing get_deal() and approve_payment(). GET is read-only;
POST must be protected by the hosting platform's CSRF/origin policy as appropriate.
"""
from __future__ import annotations
from dataclasses import dataclass
from html import escape
from typing import Any, Protocol
import secrets
from core.payment_gate import verify_token

MIN_QUOTE_USD = 1000.0

class ApprovalRepository(Protocol):
    def get_deal(self, deal_id: str) -> dict | None: ...
    def approve_payment(self, deal_id: str, *, invoice_ref: str, expected_status: str, new_status: str, reason: str) -> bool: ...

@dataclass(frozen=True)
class Response:
    status_code: int
    body: str
    content_type: str = "text/html; charset=utf-8"

def _response(code: int, message: str) -> Response:
    return Response(code, "<!doctype html><html><body><main><h1>" + escape(message) + "</h1></main></body></html>")

def handle_approval(method: str, token: str, *, secret: str, repository: ApprovalRepository, now: int | None = None) -> Response:
    if method.upper() not in {"GET", "POST"}:
        return _response(405, "Method not allowed")
    if not secret or not token:
        return _response(403, "Approval link is invalid or expired")
    deal_id = verify_token(token, secret, now=now)
    if not deal_id:
        return _response(403, "Approval link is invalid or expired")
    deal = repository.get_deal(deal_id)
    if not deal:
        return _response(404, "Deal not found")
    try:
        quote = float(deal.get("quote_usd", 0))
    except (TypeError, ValueError):
        return _response(422, "Deal quote is invalid")
    if quote < MIN_QUOTE_USD:
        return _response(422, "Deal quote is below the $1,000 minimum")
    status = str(deal.get("status", ""))
    if status == "PAYMENT_PENDING":
        return _response(409, "This deal has already been approved")
    if status != "PAYMENT_REVIEW":
        return _response(409, "This deal is not awaiting payment approval")
    lead_id = escape(str(deal.get("lead_id", deal_id)))
    scope = escape(str(deal.get("scope", "Scope not recorded")))
    price = escape(f"${quote:,.2f}")
    if method.upper() == "GET":
        # Safe link preview: absolutely no mutation on GET.
        return Response(200, f"<!doctype html><html><body><main><h1>Confirm deal approval</h1><p>Lead ID: {lead_id}</p><p>Scope: {scope}</p><p>Quoted price: {price}</p><form method='post'><input type='hidden' name='token' value='{escape(token, quote=True)}'><button type='submit'>Approve and create invoice</button></form></main></body></html>")
    invoice_ref = "UMH-" + secrets.token_hex(8).upper()
    changed = repository.approve_payment(
        deal_id, invoice_ref=invoice_ref, expected_status="PAYMENT_REVIEW",
        new_status="PAYMENT_PENDING", reason="HMAC deal approval confirmed",
    )
    if not changed:
        return _response(409, "This deal has already been approved or changed")
    return _response(200, "Approval recorded. Invoice reference: " + invoice_ref)
