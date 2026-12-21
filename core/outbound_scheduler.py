"""Scheduled outbound guard.

This deliberately does not send mail: the repository currently has no verified
provider transport or delivery-event ledger. It validates quotas and suppression
state, then exits safely until a real dispatcher is integrated.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Mapping

MAX_PER_RUN = 2
MAX_PER_24H = 24
MIN_GAP_SECONDS = 120


def canonical_email(value: str) -> str:
    return value.strip().lower()


def eligible_to_dispatch(
    email: str,
    *,
    suppression_rows: list[Mapping[str, Any]],
    recent_dispatches: list[Mapping[str, Any]],
    rate_limit_rows: list[Mapping[str, Any]],
    now: datetime | None = None,
    run_dispatch_count: int = 0,
) -> tuple[bool, str]:
    address = canonical_email(email)
    if not address or "@" not in address:
        return False, "invalid_email"
    digest = hashlib.sha256(address.encode()).hexdigest()
    if any(canonical_email(str(row.get("canonical_email", ""))) == address or row.get("email_hash") == digest for row in suppression_rows):
        return False, "suppressed"
    if rate_limit_rows:
        return False, "public_contact_rate_limited"
    if run_dispatch_count >= MAX_PER_RUN:
        return False, "per_run_cap"
    if run_dispatch_count < 0:
        return False, "invalid_run_dispatch_count"
    current = now or datetime.now(timezone.utc)
    sent = []
    for row in recent_dispatches:
        raw = row.get("sent_at")
        try:
            stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return False, "invalid_dispatch_ledger_timestamp"
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if (current - stamp).total_seconds() < 86400:
            sent.append(stamp)
    if len(sent) >= MAX_PER_24H:
        return False, "rolling_24h_cap"
    if len(sent) and (current - max(sent)).total_seconds() < MIN_GAP_SECONDS:
        return False, "minimum_inter_email_gap"
    return True, "eligible"


def main() -> int:
    from core.outbound_dispatcher import SupabaseREST, load_candidates, dispatch_batch, DispatchError
    if os.getenv("ENABLE_AUTONOMOUS_OUTREACH", "false").lower() != "true":
        print("SAFE_SKIP: ENABLE_AUTONOMOUS_OUTREACH is false; no outbound mail attempted.")
        return 0
    try:
        db = SupabaseREST(os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""))
        leads = load_candidates(db)
        result = dispatch_batch(leads, db=db)
        import json
        print(json.dumps(result, sort_keys=True))
        return 0
    except DispatchError as exc:
        print(f"SAFE_ABORT: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
