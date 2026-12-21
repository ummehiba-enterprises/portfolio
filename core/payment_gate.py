"""HMAC-authenticated, expiring deal approval gate."""
import hashlib
import hmac
import json
import time
from base64 import urlsafe_b64encode, urlsafe_b64decode


def issue_token(deal_id: str | dict, secret: str, ttl_seconds: int = 172800,
                now: int | None = None, *, company: str | None = None,
                tier: str | None = None, amount: float | None = None) -> str:
    if not secret or len(secret.encode()) < 32 or not 1 <= ttl_seconds <= 172800:
        raise ValueError("secret must be at least 32 bytes; TTL must be <=48h")
    if isinstance(deal_id, dict):
        payload = dict(deal_id)
    else:
        payload = {"deal_id": deal_id}
        if company is not None: payload["company"] = company
        if tier is not None: payload["tier"] = tier
        if amount is not None: payload["amount"] = amount
    payload["exp"] = (now or int(time.time())) + ttl_seconds
    payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    body = urlsafe_b64encode(payload_bytes).rstrip(b"=")
    signature = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return (body + b"." + urlsafe_b64encode(signature).rstrip(b"=")).decode()


def verify_token(token: str, secret: str, now: int | None = None) -> str | None:
    try:
        body, signature = token.encode().split(b".", 1)
        raw_signature = urlsafe_b64decode(signature + b"=" * (-len(signature) % 4))
        expected = hmac.new(secret.encode(), body, hashlib.sha256).digest()
        if not hmac.compare_digest(raw_signature, expected): return None
        data = json.loads(urlsafe_b64decode(body + b"=" * (-len(body) % 4)))
        if int(data["exp"]) <= (now or int(time.time())): return None
        return str(data["deal_id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
