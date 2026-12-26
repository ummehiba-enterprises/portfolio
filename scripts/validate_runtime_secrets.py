"""Read-only validation of outbound runtime credentials and production schema.

Never prints credential values, response bodies, or exception details. Supabase
probes, including the queue-constraint RPC, are read-only. No messages, emails,
payments, or database writes are sent.
"""
from __future__ import annotations

import imaplib
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


REQUIRED_QUEUE_STATUSES = {
    "RESEARCHED",
    "CRAWLED",
    "VERIFIED",
    "READY_FOR_DISPATCH",
    "QUALIFIED",
    "NO_WEBSITE",
    "NO_PUBLIC_CONTACT",
    "NO_ELIGIBLE_CONTACT",
    "OUTREACH_READY",
    "ARCHIVED",
}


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


def supabase_queue_status_constraint(base_url: str, key: str) -> str | None:
    """Read the live CHECK definition through a service-role-only, read-only RPC."""
    url = f"{base_url.rstrip('/')}/rest/v1/rpc/get_queue_status_constraint"
    request = Request(url, data=b"{}", headers={
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }, method="POST")
    try:
        with urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload if isinstance(payload, str) else None
    except (HTTPError, URLError, TimeoutError, ValueError, UnicodeDecodeError):
        return None


def queue_constraint_allows_required_statuses(definition: str | None) -> bool:
    if not definition:
        return False
    allowed = set(re.findall(r"'([A-Z][A-Z0-9_]*)'", definition))
    return REQUIRED_QUEUE_STATUSES.issubset(allowed)


def report_queue_constraint(base_url: str, key: str) -> bool:
    definition = supabase_queue_status_constraint(base_url, key)
    allowed = sorted(set(re.findall(r"'([A-Z][A-Z0-9_]*)'", definition or "")))
    valid = REQUIRED_QUEUE_STATUSES.issubset(allowed)
    status = "PASS" if valid else "FAIL"
    print(f"[PREFLIGHT] queue_status_constraint: {status} (allowed: {allowed})")
    return valid




def gmail_imap_probe(user: str, password: str, host: str = "imap.gmail.com",
                     port: int = 993, imap_factory=None) -> bool:
    """Verify Gmail IMAP authentication and INBOX access without reading or mutating messages."""
    if not email_ok(user) or not password:
        return False
    factory = imap_factory or imaplib.IMAP4_SSL
    mailbox = None
    try:
        mailbox = factory(host, int(port))
        status, _ = mailbox.login(user, password)
        if status != "OK":
            return False
        status, _ = mailbox.select("INBOX", readonly=True)
        if status != "OK":
            return False
        status, _ = mailbox.search(None, "UNSEEN")
        return status == "OK"
    except (OSError, imaplib.IMAP4.error, TimeoutError, ValueError):
        return False
    finally:
        if mailbox is not None:
            try:
                mailbox.logout()
            except Exception:
                pass

def main() -> int:
    ok = True
    values = {name: os.getenv(name, "").strip() for name in (
        "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "RESEND_API_KEY",
        "SENDER_EMAIL", "RESEND_FROM_EMAIL", "GMAIL_USER", "GMAIL_APP_PASSWORD", "DISCORD_BOSS_WEBHOOK_URL",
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
        constraint_ok = bool(url_ok and key_ok and report_queue_constraint(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"]))
        schema_ok &= constraint_ok
        return 0 if schema_ok else 1
    ok &= report("SUPABASE_URL", bool(url_ok), "valid HTTPS Supabase project URL" if url_ok else "missing or invalid URL")
    ok &= report("SUPABASE_SERVICE_ROLE_KEY", key_ok, "non-empty" if key_ok else "missing")
    for table in ("outbound_delivery_ledger", "suppression_list", "prospect_research_queue", "sales_engine_runs"):
        accessible = bool(url_ok and key_ok and supabase_probe(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"], table))
        ok &= report(f"SUPABASE_TABLE_{table.upper()}", accessible, "read-only service-role query succeeded" if accessible else "read-only query failed")
    queue_count = supabase_exact_count(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"], "prospect_research_queue") if url_ok and key_ok else None
    ok &= report("PROSPECT_RESEARCH_QUEUE_EXACT_COUNT", queue_count is not None, f"exact count={queue_count}" if queue_count is not None else "exact count unavailable")
    ok &= bool(url_ok and key_ok and report_queue_constraint(supabase_url, values["SUPABASE_SERVICE_ROLE_KEY"]))

    resend = values["RESEND_API_KEY"]
    resend_ok = resend.startswith("re_") and len(resend) > 8
    gmail_user_ok = email_ok(values["GMAIL_USER"])
    gmail_password_ok = bool(values["GMAIL_APP_PASSWORD"])
    gmail_ok = gmail_user_ok and gmail_password_ok
    provider_ok = gmail_ok or resend_ok
    ok &= report(
        "EMAIL_PROVIDER",
        provider_ok,
        "Gmail SMTP primary credentials valid" if gmail_ok else
        "Resend fallback credentials valid" if resend_ok else
        "no usable email provider; configure Gmail SMTP or Resend",
    )
    ok &= report(
        "GMAIL_USER",
        gmail_user_ok or resend_ok,
        "valid Gmail sender mailbox" if gmail_user_ok else
        "optional; Resend provider is available" if resend_ok else
        "missing or invalid Gmail mailbox",
    )
    ok &= report(
        "GMAIL_APP_PASSWORD",
        gmail_password_ok or resend_ok,
        "present" if gmail_password_ok else
        "optional; Resend provider is available" if resend_ok else
        "missing Gmail app password",
    )
    if gmail_ok:
        imap_ok = gmail_imap_probe(values["GMAIL_USER"], values["GMAIL_APP_PASSWORD"],
                                   os.getenv("GMAIL_IMAP_HOST", "imap.gmail.com"),
                                   int(os.getenv("GMAIL_IMAP_PORT", "993")))
        ok &= report("GMAIL_IMAP_INBOX", imap_ok,
                     "authenticated; INBOX readable; unread count checked without fetching messages" if imap_ok else
                     "IMAP authentication or INBOX access failed")
    else:
        report("GMAIL_IMAP_INBOX", False, "not checked; Gmail credentials unavailable")

    ok &= report(
        "RESEND_API_KEY",
        resend_ok or gmail_ok,
        "valid fallback API key" if resend_ok else
        "optional; Gmail SMTP is primary" if gmail_ok else
        "missing or invalid; no Gmail primary is configured",
    )

    sender = values["SENDER_EMAIL"] or values["RESEND_FROM_EMAIL"] or values["GMAIL_USER"]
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
