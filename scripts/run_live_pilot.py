#!/usr/bin/env python3
"""Isolated Stage 4 pilot. Email is structurally disabled; no mail transport is imported."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Mapping

from core.discord_notifier import ROOM_APPROVAL, ROOM_BOSS, resolve_webhook_url
from core.payment_gate import issue_token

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
    """MX lookup with a bounded optional dnspython resolver; fail closed if unavailable."""
    try:
        import dns.resolver  # type: ignore
        answers = dns.resolver.resolve(domain, "MX", lifetime=timeout)
        records = sorted(str(item.exchange).rstrip(".") for item in answers)
        return {"ok": bool(records), "records": records, "method": "dnspython"}
    except Exception as exc:
        # Restricted runners may not have dnspython or direct resolver access.
        try:
            fallback = subprocess.run(
                ["nslookup", "-type=MX", domain],
                capture_output=True, text=True, timeout=timeout, check=False,
            )
            records = sorted(set(
                line.split("=", 1)[-1].strip().rstrip(".")
                for line in fallback.stdout.splitlines()
                if "mail exchanger" in line.lower()
            ))
            if fallback.returncode == 0 and records:
                return {"ok": True, "records": records, "method": "nslookup-fallback"}
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass
        return {"ok": False, "records": [], "method": "fallback-unavailable", "error": type(exc).__name__}


@dataclass
class SupabaseProbe:
    url: str
    key: str
    timeout: float = 8.0

    def _request(self, method: str, path: str, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(
            self.url.rstrip("/") + "/rest/v1/" + path,
            data=body,
            method=method,
            headers={
                "apikey": self.key,
                "Authorization": "Bearer " + self.key,
                "Content-Type": "application/json",
                "Prefer": "return=representation",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as response:
            raw = response.read()
            return json.loads(raw.decode() or "[]")

    def round_trip(self) -> dict:
        marker = "stage4-live-pilot-" + str(uuid.uuid4())
        row_id = None
        try:
            created = self._request("POST", "institutional_memory", {
                "category": "provider_reliability",
                "content": "Temporary Stage 4 pilot heartbeat; synthetic verification only.",
                "source_event": marker,
                "confidence": 0.5,
            })
            if not created:
                raise RuntimeError("Supabase insert returned no row")
            row_id = created[0].get("id")
            query = "institutional_memory?select=id,source_event&source_event=eq." + urllib.parse.quote(marker)
            found = self._request("GET", query)
            ok = bool(found and found[0].get("source_event") == marker)
            return {"ok": ok, "marker": marker, "row_id": row_id}
        finally:
            # Cleanup is attempted even if read-back fails.
            self._request("DELETE", "institutional_memory?source_event=eq." + urllib.parse.quote(marker))


def build_discord_payload(token: str) -> dict:
    url = APPROVAL_BASE + "?" + urllib.parse.urlencode({"token": token})
    return {
        "content": PILOT_TAG,
        "embeds": [{
            "title": "Synthetic lead — no customer or prospect",
            "description": "Stage 4 connectivity telemetry only. Email dispatch is structurally disabled.",
            "fields": [
                {"name": "Company", "value": "Acme Pilot Corp", "inline": True},
                {"name": "Tier", "value": "Full-Stack SaaS Platform", "inline": True},
                {"name": "Base / sprint", "value": "$2,500 / $3,125", "inline": True},
                {"name": "Approval (48h HMAC)", "value": url},
                {"name": "Email", "value": "HARD-BLOCKED — 0 messages permitted"},
            ],
        }],
        "allowed_mentions": {"parse": []},
    }


def send_discord(webhook: str, payload: dict, timeout: float = 8.0) -> int:
    req = urllib.request.Request(
        webhook, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status


def run(args=None, environ=None, *, http_sender=send_discord, supabase_factory=SupabaseProbe):
    env = dict(os.environ if environ is None else environ)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="perform no network requests (default)")
    parser.add_argument("--live-discord", action="store_true", help="explicitly permit one synthetic Discord webhook POST")
    opts = parser.parse_args(args)
    if opts.dry_run or not opts.live_discord:
        return {"mode": "dry-run", "email_dispatched": 0, "supabase": "skipped", "discord": "skipped", "dns": "skipped"}

    project_ref = env.get("SUPABASE_PROJECT_REF", SUPABASE_PROJECT_REF)
    supabase_url = env.get("SUPABASE_URL", "")
    service_key = env.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if (not supabase_url or not service_key or project_ref != SUPABASE_PROJECT_REF
            or SUPABASE_PROJECT_REF not in urllib.parse.urlparse(supabase_url).netloc):
        raise RuntimeError("verified production Supabase URL, service-role key and expected project ref are required")
    db = supabase_factory(supabase_url, service_key).round_trip()
    dns = mx_probe("gmail.com", timeout=3.0)
    secret = env.get("DEAL_APPROVAL_HMAC_SECRET", "")
    if len(secret.encode()) < 32:
        raise RuntimeError("DEAL_APPROVAL_HMAC_SECRET must be at least 32 bytes")
    token = issue_token("STAGE4-SYNTHETIC-ACME-PILOT", secret, ttl_seconds=172800)
    boss = resolve_alias(env, "DISCORD_BOSS_WEBHOOK_URL", "DISCORD_BOSS_WEBHOOK")
    deal = resolve_alias(env, "DISCORD_DEAL_WEBHOOK_URL", "DEAL_LOCK_WEBHOOK", "DISCORD_DEAL_WEBHOOK")
    webhook = boss or deal
    if not webhook:
        raise RuntimeError("no Discord Boss or Deal webhook configured")
    status = http_sender(webhook, build_discord_payload(token), timeout=8.0)
    return {"mode": "live-discord", "supabase": db, "dns_mx": dns, "discord_http_status": status, "email_dispatched": 0}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), ensure_ascii=False, indent=2))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__, "email_dispatched": 0}), file=sys.stderr)
        raise SystemExit(1)
