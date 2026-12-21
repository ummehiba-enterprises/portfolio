#!/usr/bin/env python3
"""Isolated Stage 4 pilot. Email is structurally disabled; no mail transport is imported."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import json
import os
import subprocess
import traceback
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Mapping

from core.payment_gate import issue_token, verify_token
from core.closer_engine import classify_reply_intent, build_payment_intent_discord_alert

PILOT_TAG = "🚨 [STAGE 4 PILOT TEST - SYNTHETIC LEAD]"
SUPABASE_PROJECT_REF = "miunbukzbfzhjpbtzmxa"
APPROVAL_BASE = "https://ummehiba-agency-hq.vercel.app/api/approve-deal"


class EmailKillSwitch:
    """No-op replacement with no SMTP/Resend implementation or network capability."""
    blocked = True

    def send(self, *args, **kwargs):
        return {"sent": False, "reason": "email hard-blocked by Stage 4 pilot"}


EMAIL_TRANSPORT = EmailKillSwitch()


def resolve_alias(env: Mapping[str, str], *names: str) -> str:
    return next((str(env.get(name, "")).strip() for name in names if str(env.get(name, "")).strip()), "")


def mx_probe(domain: str = "gmail.com", timeout: float = 3.0) -> dict:
    """Bounded MX lookup; live mode fails closed if dnspython cannot verify MX."""
    try:
        import dns.resolver  # type: ignore
        answers = dns.resolver.resolve(domain, "MX", lifetime=timeout)
        records = sorted(str(item.exchange).rstrip(".") for item in answers)
        return {"ok": bool(records), "records": records, "method": "dnspython"}
    except Exception as exc:
        return {"ok": False, "records": [], "method": "dnspython-failed",
                "error": type(exc).__name__}


@dataclass
class SupabaseProbe:
    url: str
    key: str
    timeout: float = 8.0
    logger: object = print

    def _safe_error_body(self, body: str) -> str:
        """Redact credentials and bearer values before emitting PostgREST diagnostics."""
        safe = str(body or "")
        for secret in (self.key, urllib.parse.quote(self.key, safe="")):
            if secret:
                safe = safe.replace(secret, "[REDACTED]")
        import re
        safe = re.sub(
            r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,]+",
            r"\1[REDACTED]", safe,
        )
        safe = re.sub(
            r"""(?i)(apikey\s*["']?\s*[:=]\s*["']?)[^"'\s,}]+""",
            r"\1[REDACTED]", safe,
        )
        return safe[:2000]

    def _request(self, method: str, path: str, payload=None, *, operation: str = "request"):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url.rstrip("/") + "/rest/v1/" + path, data=body, method=method,
            headers={"apikey": self.key, "Authorization": "Bearer " + self.key,
                     "Content-Type": "application/json", "Prefer": "return=representation"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read()
                decoded = raw.decode("utf-8")
                return json.loads(decoded or "[]")
        except urllib.error.HTTPError as err:
            # HTTPError is also a file-like response: consume its body for PostgREST details.
            error_body = err.read().decode("utf-8", errors="replace")
            diagnostic = self._safe_error_body(error_body)
            self.logger(
                f"Supabase {operation} failed: HTTP {err.code}; "
                f"PostgREST response: {diagnostic or '[empty response body]'}"
            )
            raise

    @staticmethod
    def _rows(response) -> list[dict]:
        """Normalize PostgREST array and object responses to a row list."""
        if isinstance(response, list):
            return response
        if isinstance(response, dict):
            return [response] if response else []
        raise TypeError(f"Unexpected PostgREST response type: {type(response).__name__}")

    def round_trip(self) -> dict:
        marker = "stage4-live-pilot-" + str(uuid.uuid4())
        query_params = urllib.parse.urlencode(
            {"select": "id,source_event", "source_event": "eq." + marker},
            quote_via=urllib.parse.quote, safe="",
        )
        query = "institutional_memory?" + query_params
        row_id = None
        read_verified = False
        try:
            created = self._request("POST", "institutional_memory", {
                "category": "provider_reliability",
                "content": "Temporary Stage 4 pilot heartbeat; synthetic verification only.",
                "source_event": marker, "confidence": 0.5,
            }, operation="write")
            created_rows = self._rows(created)
            if len(created_rows) != 1:
                raise RuntimeError(
                    "Supabase insert must return exactly one heartbeat row; "
                    f"received {len(created_rows)}"
                )
            row_id = created_rows[0].get("id")
            found_rows = self._rows(self._request("GET", query, operation="read"))
            read_verified = (
                len(found_rows) == 1 and found_rows[0].get("source_event") == marker
                and (row_id is None or found_rows[0].get("id") == row_id)
            )
            if not read_verified:
                raise RuntimeError("Supabase heartbeat read-back verification failed")
        finally:
            # Always attempt cleanup, then independently prove the row is absent.
            delete_params = urllib.parse.urlencode(
                {"source_event": "eq." + marker},
                quote_via=urllib.parse.quote, safe="",
            )
            self._request("DELETE", "institutional_memory?" + delete_params, operation="delete")
            remaining_rows = self._rows(
                self._request("GET", query, operation="secondary read")
            )
            if remaining_rows:
                raise RuntimeError(
                    "Supabase heartbeat delete confirmation failed: "
                    f"{len(remaining_rows)} row(s) still exist"
                )
        return {"ok": True, "write": True, "read": read_verified,
                "delete": True, "remaining_rows": 0, "row_id": row_id}


def build_approval_url(secret: str) -> str:
    if len(secret.encode()) < 32:
        raise RuntimeError("DEAL_APPROVAL_HMAC_SECRET must be at least 32 bytes")
    token = issue_token({
        "deal_id": "STAGE4-SYNTHETIC-ACME-PILOT",
        "company": "Acme Pilot Corp",
        "tier": "Full-Stack SaaS Platform",
        "amount": 2500,
    }, secret, ttl_seconds=172800)
    return APPROVAL_BASE + "?" + urllib.parse.urlencode({"token": token})


def build_discord_payload(approval_url: str) -> dict:
    return {
        "content": PILOT_TAG,
        "embeds": [{
            "title": "Synthetic lead — no customer or prospect",
            "description": "Stage 4 connectivity telemetry only. Email dispatch is structurally disabled.",
            "fields": [
                {"name": "Company", "value": "Acme Pilot Corp", "inline": True},
                {"name": "Tier", "value": "Full-Stack SaaS Platform", "inline": True},
                {"name": "Base / sprint", "value": "$2,500 / $3,125", "inline": True},
                {"name": "Approval (48h HMAC)", "value": approval_url},
                {"name": "Email", "value": "HARD-BLOCKED — 0 messages permitted"},
            ],
        }],
        "allowed_mentions": {"parse": []},
    }


def send_discord(webhook: str, payload: dict, timeout: float = 8.0) -> int:
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "UmmeHiba-Agency-Bot/1.0 (compatible; DiscordWebhook/2.0; +https://ummehiba-agency-hq.vercel.app)",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status


def run(args=None, environ=None, *, http_sender=send_discord, supabase_factory=SupabaseProbe, logger=print):
    env = dict(os.environ if environ is None else environ)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="build and validate payload without network")
    parser.add_argument("--live-discord", action="store_true", help="permit one synthetic Discord webhook POST")
    opts = parser.parse_args(args)
    if opts.dry_run and opts.live_discord:
        raise RuntimeError("select exactly one pilot mode")
    mode = "live-discord" if opts.live_discord else "dry-run"
    if env.get("ENABLE_AUTONOMOUS_OUTREACH", "false").lower() == "true":
        raise RuntimeError("pilot refuses to run while autonomous outreach is enabled")

    hmac_secret = env.get("DEAL_APPROVAL_HMAC_SECRET", "")
    if opts.dry_run and not hmac_secret:
        hmac_secret = "dry_run_test_hmac_secret_32bytes_minimum_len"
    approval_url = build_approval_url(hmac_secret)
    payload = build_discord_payload(approval_url)
    assert payload["embeds"][0]["fields"][0]["value"] == "Acme Pilot Corp"
    assert payload["embeds"][0]["fields"][2]["value"] == "$2,500 / $3,125"
    assert "token=" in approval_url and "48h" in payload["embeds"][0]["fields"][3]["name"]
    assert EMAIL_TRANSPORT.blocked and EMAIL_TRANSPORT.send()["sent"] is False
    result = {"mode": mode, "synthetic_payload": payload, "approval_url": approval_url,
              "email_dispatched": 0, "email_kill_switch": "verified"}
    if result["email_dispatched"] != 0:
        raise AssertionError("email kill-switch invariant violated")
    logger("DRY-RUN SYNTHETIC PAYLOAD / APPROVAL PREVIEW:")
    logger(json.dumps(payload, ensure_ascii=False, indent=2))
    logger("APPROVAL URL: " + approval_url)

    if not opts.live_discord:
        result.update({"supabase": "skipped", "discord": "skipped", "dns": "skipped"})
        return result

    project_ref = env.get("SUPABASE_PROJECT_REF", SUPABASE_PROJECT_REF)
    supabase_url, service_key = env.get("SUPABASE_URL", ""), env.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if (not supabase_url or not service_key or project_ref != SUPABASE_PROJECT_REF
            or SUPABASE_PROJECT_REF not in urllib.parse.urlparse(supabase_url).netloc):
        raise RuntimeError("verified production Supabase URL, service-role key and expected project ref are required")
    try:
        db = supabase_factory(supabase_url, service_key).round_trip()
        if not db.get("ok"):
            raise RuntimeError(f"heartbeat read-back round-trip returned non-ok result: {db!r}")
    except Exception as exc:
        logger(f"[SUPABASE PROBE FAILED] {type(exc).__name__}: {exc}")
        raise RuntimeError(f"Supabase probe failed: {type(exc).__name__}: {exc}") from exc

    try:
        dns = mx_probe("gmail.com", timeout=3.0)
        if dns.get("ok") is not True:
            raise RuntimeError(f"MX lookup did not verify: {dns!r}")
    except Exception as exc:
        logger(f"[DNS PROBE FAILED] {type(exc).__name__}: {exc}")
        raise RuntimeError(f"DNS MX probe failed: {type(exc).__name__}: {exc}") from exc
    webhook = resolve_alias(env, "DISCORD_BOSS_WEBHOOK_URL", "DISCORD_BOSS_WEBHOOK") or resolve_alias(
        env, "DISCORD_DEAL_WEBHOOK_URL", "DEAL_LOCK_WEBHOOK", "DISCORD_DEAL_WEBHOOK")
    if not webhook:
        raise RuntimeError("no Discord Boss or Deal webhook configured")
    try:
        status = http_sender(webhook, payload, timeout=8.0)
        if status != 204:
            raise RuntimeError(
                f"Discord webhook must return HTTP 204 No Content; received {status!r}"
            )
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, urllib.error.HTTPError):
            response_body = exc.read().decode("utf-8", errors="replace")
            detail = f"HTTP {exc.code} {exc.reason}; response body: {response_body[:1000] or '[empty]'}"
        logger(f"[DISCORD PROBE FAILED] {detail}")
        raise
    logger("[PASS] Probe 1 — Supabase DB write/read/delete roundtrip")
    logger("[PASS] Probe 2 — DNS MX resolution")
    logger("[PASS] Probe 3 — Discord Boss Room webhook HTTP 204")
    token = issue_token({"deal_id": "STAGE4-SYNTHETIC-ACME-PILOT"}, hmac_secret, ttl_seconds=172800)
    if verify_token(token, hmac_secret) != "STAGE4-SYNTHETIC-ACME-PILOT":
        raise AssertionError("HMAC 48h token verification failed")
    if verify_token(token, hmac_secret, now=int(__import__("time").time()) + 172800) is not None:
        raise AssertionError("HMAC token did not expire at 48h boundary")
    logger("[PASS] Probe 4 — HMAC 48h generation, verification and expiry")
    sample_reply = "Please send me the invoice and payment link, we are ready to move forward."
    intent = classify_reply_intent(sample_reply)
    if intent != "PAYMENT_INTENT":
        raise AssertionError(f"expected PAYMENT_INTENT, got {intent!r}")
    closer_alert = build_payment_intent_discord_alert(
        {"tier": "Full-Stack SaaS Platform", "locked_price": 2500},
        "synthetic-client@example.invalid", approval_url)
    embeds = closer_alert.get("embeds")
    required = {"Client Email", "Scope Tier", "Locked Price", "Approval Link (48h Expiring)"}
    if (not isinstance(embeds, list) or len(embeds) != 1
            or embeds[0].get("color") != 15158332
            or not str(embeds[0].get("title", "")).startswith("🚨 [HIGH-PRIORITY BOSS ALERT]")
            or {x.get("name") for x in embeds[0].get("fields", [])} != required):
        raise AssertionError("closer red-alert embed structure invalid")
    closer_alert["content"] = PILOT_TAG
    closer_status = http_sender(webhook, closer_alert, timeout=8.0)
    if closer_status != 204:
        raise RuntimeError(f"closer alert webhook returned {closer_status!r}, expected 204")
    logger("[PASS] Probe 5 — PAYMENT_INTENT classification and red-alert embed validation")
    logger("[PASS] Probe 5 — closer alert webhook HTTP 204")
    result.update({"supabase": db, "dns_mx": dns, "discord_http_status": status,
                   "hmac_48h": "verified", "closer_intent": intent,
                   "closer_alert_http_status": closer_status})
    if result.get("email_dispatched") != 0 or not EMAIL_TRANSPORT.blocked:
        raise AssertionError("email kill-switch invariant violated")
    logger("[PASS] Customer email dispatch remains hard-disabled (0 sent)")
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(run(), ensure_ascii=False, indent=2))
    except Exception as exc:
        error_text = str(exc)
        traceback_text = traceback.format_exc()
        for secret_name in (
            "SUPABASE_SERVICE_ROLE_KEY", "DEAL_APPROVAL_HMAC_SECRET",
            "DISCORD_BOSS_WEBHOOK_URL", "DISCORD_DEAL_WEBHOOK_URL",
        ):
            secret = os.environ.get(secret_name, "")
            if secret:
                error_text = error_text.replace(secret, "[REDACTED]")
                traceback_text = traceback_text.replace(secret, "[REDACTED]")
        print(json.dumps({
            "ok": False, "error": error_text, "error_type": type(exc).__name__,
            "traceback": traceback_text, "email_dispatched": 0,
        }, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
