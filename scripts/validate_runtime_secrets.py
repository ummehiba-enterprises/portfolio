"""Read-only validation of outbound runtime credentials.

Never prints credential values, response bodies, or exception details. No messages,
emails, payments, or writes are sent. Supabase probes are GET-only table reads.
"""
from __future__ import annotations

import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def report(name: str, ok: bool, detail: str) -> bool:
    print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    return ok


def email_ok(value: str) -> bool:
    return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value or ""))


def supabase_probe(base_url: str, key: str, table: str) -> bool:
    url = f"{base_url.rstrip('/')}/rest/v1/{table}?select=*&limit=1"
    request = Request(url, headers={
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
    }, method="GET")
    try:
        with urlopen(request, timeout=12) as response:
            return response.status in (200, 206)
    except (HTTPError, URLError, TimeoutError, ValueError):
        return False


def supabase_exact_count(base_url: str, key: str, table: str) -> int | None:
    """Return PostgREST's exact database count from Content-Range (read-only)."""
    url = f"{base_url.rstrip('/')}/rest/v1/{table}?select=id"
    request = Request(url, headers={
        "apikey": key, "Authorization": f"Bearer {key}", "Accept": "application/json",
        "Prefer": "count=exact", "Range": "0-0",
    }, method="GET")
    try:
        with urlopen(request, timeout=15) as response:
            value = response.headers.get("Content-Range", "").rsplit("/", 1)[-1]
        return int(value) if value.isdigit() else None
    except (HTTPError, URLError, TimeoutError, ValueError):
        return None


def main() -> int:
    ok = True
    values = {name: os.getenv(name, "").strip() for name in (
        "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "RESEND_API_KEY",
        "SENDER_EMAIL", "RESEND_FROM_EMAIL", "DISCORD_BOSS_WEBHOOK_URL",
        "DISCORD_DEAL_WEBHOOK_URL", "SERPAPI_API_KEY", "NOWPAYMENTS_API_KEY",
        "NOWPAYMENTS_IPN_SECRET", "DEAL_APPROVAL_HMAC_SECRET",
    )}

    supabase_url = values["SUPABASE_URL"]
    parsed = urlparse(supabase_url)
    url_ok = parsed.scheme == "https" and parsed.hostname and parsed.hostname.endswith(".supabase.co")
    key_ok = bool(values["SUPABASE_SERVICE_ROLE_KEY"])
    if "--schema-only" in sys.argv:
        schema_ok = True
        for table in ("prospect_research_queue", "sales_engine_runs"):
            accessible = bool(url_ok and key_ok and supabase_probe(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"], table))
            schema_ok &= report(f"SUPABASE_TABLE_{table.upper()}", accessible, "production table is accessible" if accessible else f"public.{table} is missing or inaccessible")
        count = supabase_exact_count(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"], "prospect_research_queue") if schema_ok else None
        schema_ok &= report("PROSPECT_RESEARCH_QUEUE_EXACT_COUNT", count is not None, f"exact count={count}" if count is not None else "exact count unavailable")
        return 0 if schema_ok else 1
    ok &= report("SUPABASE_URL", bool(url_ok), "valid HTTPS Supabase project URL" if url_ok else "missing or invalid URL")
    ok &= report("SUPABASE_SERVICE_ROLE_KEY", key_ok, "non-empty" if key_ok else "missing")
    for table in ("outbound_delivery_ledger", "suppression_list", "prospect_research_queue", "sales_engine_runs"):
        accessible = bool(url_ok and key_ok and supabase_probe(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"], table))
        ok &= report(f"SUPABASE_TABLE_{table.upper()}", accessible, "read-only service-role query succeeded" if accessible else "read-only query failed")
    queue_count = supabase_exact_count(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"], "prospect_research_queue") if url_ok and key_ok else None
    ok &= report("PROSPECT_RESEARCH_QUEUE_EXACT_COUNT", queue_count is not None, f"exact count={queue_count}" if queue_count is not None else "exact count unavailable")

    resend = values["RESEND_API_KEY"]
    resend_ok = resend.startswith("re_") and len(resend) > 8
    ok &= report("RESEND_API_KEY", resend_ok, "expected re_ prefix" if resend_ok else "missing or invalid format")
    sender = values["SENDER_EMAIL"] or values["RESEND_FROM_EMAIL"]
    sender_ok = email_ok(sender)
    both_set = all(email_ok(values[n]) for n in ("SENDER_EMAIL", "RESEND_FROM_EMAIL") if values[n])
    ok &= report("SENDER_EMAIL_RESOLUTION", sender_ok and both_set, "sender address resolved; configured addresses valid" if sender_ok and both_set else "missing or invalid sender address")

    for name in ("DISCORD_BOSS_WEBHOOK_URL", "DISCORD_DEAL_WEBHOOK_URL"):
        parsed_hook = urlparse(values[name])
        valid = parsed_hook.scheme == "https" and parsed_hook.hostname == "discord.com" and bool(re.fullmatch(r"/api/webhooks/[^/]+/[^/]+", parsed_hook.path))
        ok &= report(name, valid, "webhook URL format valid" if valid else "missing or invalid webhook URL format")

    serp = values["SERPAPI_API_KEY"]
    serp_ok = bool(re.fullmatch(r"[A-Za-z0-9_-]{16,}", serp))
    ok &= report("SERPAPI_API_KEY", serp_ok, "non-empty API key format valid" if serp_ok else "missing or invalid API key format")

    for name in ("NOWPAYMENTS_API_KEY", "NOWPAYMENTS_IPN_SECRET"):
        present = bool(values[name])
        ok &= report(name, present, "non-empty" if present else "missing")

    hmac_ok = len(values["DEAL_APPROVAL_HMAC_SECRET"]) >= 32
    ok &= report("DEAL_APPROVAL_HMAC_SECRET", hmac_ok, "length requirement met" if hmac_ok else "missing or shorter than 32 characters")

    print("Runtime secrets preflight: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
