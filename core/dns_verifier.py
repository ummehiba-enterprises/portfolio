"""DNS/MX verification policy. DNS access is injected; importing this module opens no sockets."""
from collections.abc import Callable, Iterable

def verify_domain_mx(domain: str, resolver: Callable[[str], Iterable[str]] | None = None) -> dict:
    normalized = domain.strip().lower().rstrip(".")
    if not normalized or "." not in normalized:
        return {"domain": normalized, "verified": False, "reason": "INVALID_DOMAIN"}
    if resolver is None:
        return {"domain": normalized, "verified": False, "reason": "DNS_NOT_CONFIGURED"}
    try:
        records = tuple(resolver(normalized))
    except Exception:
        return {"domain": normalized, "verified": False, "reason": "DNS_LOOKUP_ERROR"}
    return {"domain": normalized, "verified": bool(records), "reason": "MX_PRESENT" if records else "NO_MX"}
