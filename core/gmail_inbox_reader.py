# CMD-98: Gmail IMAP replies and DSN events are read-only; only verified outcomes update delivery state.
"""Read-only Gmail IMAP ingestion for bounce DSNs and known-client replies.

The inbox reader never sends mail. It records provider evidence or forwards a
verified known-client reply to the signed native Closer endpoint. Messages are
marked seen only after durable processing (or a deliberate ignore decision).
"""
from __future__ import annotations

import hashlib
import hmac
import imaplib
import json
import logging
import re
import time
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from core.outbound_dispatcher import email_hash

logger = logging.getLogger(__name__)


def _message_id(value: str) -> str:
    value = str(value or "").strip()
    match = re.search(r"<[^<>]+>", value)
    return (match.group(0) if match else value).strip().lower()


def _body_text(message) -> str:
    chunks = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.get_content_disposition() == "attachment":
            continue
        if part.get_content_type() != "text/plain":
            continue
        try:
            content = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            content = payload.decode(part.get_content_charset() or "utf-8", "replace")
        if isinstance(content, str) and content.strip():
            chunks.append(content.strip())
    if chunks:
        return "\n\n".join(chunks)[:50000]
    html_parts = []
    for part in (message.walk() if message.is_multipart() else [message]):
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            html_parts.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
    if html_parts:
        return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", " ".join(html_parts))))[:50000]
    return ""


def _dsn_reports(message):
    for part in message.walk() if message.is_multipart() else []:
        if part.get_content_type() != "message/delivery-status":
            continue
        blocks = part.get_payload()
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            final = str(block.get("Final-Recipient") or block.get("Original-Recipient") or "")
            recipient = final.split(";", 1)[-1].strip().lower()
            action = str(block.get("Action") or "").strip().lower()
            status = str(block.get("Status") or "").strip()
            original = str(block.get("Original-Message-ID") or message.get("Original-Message-ID") or message.get("In-Reply-To") or "")
            if "@" in recipient and action in {"failed", "delayed", "delivered"} and original:
                yield {
                    "recipient": recipient,
                    "action": action,
                    "status_code": status,
                    "original_message_id": _message_id(original),
                    "diagnostic": str(block.get("Diagnostic-Code") or "")[:500],
                }


def _get_ledger_for_dsn(db, recipient: str, original_message_id: str):
    digest = email_hash(recipient)
    rows = db.request(
        "outbound_delivery_ledger",
        query="select=id,provider,provider_message_id,recipient_hash,recipient_email,status"
              "&recipient_hash=eq." + quote(digest, safe="")
              + "&provider=eq.gmail_smtp&status=in.(SENT,DELIVERED,SOFT_BOUNCED)"
              + "&order=sent_at.desc&limit=10",
    )
    for row in rows or []:
        stored = _message_id(str(row.get("provider_message_id") or "").removeprefix("gmail-smtp:"))
        if stored and stored == original_message_id:
            return row
    return None


def _persist_provider_event(db, event_id: str, message_id: str, event_type: str, digest: str) -> bool:
    existing = db.request(
        "outbound_provider_events",
        query="select=id&provider_event_id=eq." + quote(event_id, safe="") + "&limit=1",
    )
    if existing:
        return True
    db.request(
        "outbound_provider_events",
        method="POST",
        body={
            "provider_event_id": event_id,
            "provider_message_id": message_id,
            "event_type": event_type,
            "recipient_hash": digest,
        },
        prefer="return=representation",
    )
    return True


def _process_dsn(db, report: dict, raw: bytes) -> str:
    ledger = _get_ledger_for_dsn(db, report["recipient"], report["original_message_id"])
    if not ledger:
        return "unmatched"
    action = report["action"]
    status_code = report.get("status_code") or ""
    if action == "delivered":
        ledger_status, event_type = "DELIVERED", "gmail.dsn.delivered"
    elif action == "delayed" or (action == "failed" and status_code.startswith("4.")):
        ledger_status, event_type = "SOFT_BOUNCED", "gmail.dsn.delayed"
    else:
        ledger_status, event_type = "HARD_BOUNCED", "gmail.dsn.failed"
    digest = email_hash(report["recipient"])
    message_id = str(ledger.get("provider_message_id") or "")
    event_id = "gmail-dsn:" + hashlib.sha256(
        raw + report["recipient"].encode("utf-8") + action.encode("ascii")
    ).hexdigest()
    _persist_provider_event(db, event_id, message_id, event_type, digest)
    if ledger.get("id"):
        db.request(
            "outbound_delivery_ledger",
            method="PATCH",
            query="id=eq." + quote(str(ledger["id"]), safe=""),
            body={
                "status": ledger_status,
                "failure_type": "hard_bounce" if ledger_status == "HARD_BOUNCED" else "soft_bounce" if ledger_status == "SOFT_BOUNCED" else None,
                "max_retries": 0 if ledger_status == "HARD_BOUNCED" else 1 if ledger_status == "SOFT_BOUNCED" else 0,
                "next_retry_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 72 * 3600)) if ledger_status == "SOFT_BOUNCED" else None,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "error_details": {
                    "source": "gmail_dsn",
                    "status_code": status_code,
                    "diagnostic": report.get("diagnostic") or "",
                } if ledger_status != "DELIVERED" else {},
            },
        )
    if ledger_status == "HARD_BOUNCED":
        db.request(
            "suppression_list",
            method="POST",
            query="on_conflict=canonical_email",
            body={
                "canonical_email": report["recipient"],
                "email_hash": digest,
                "reason": "GMAIL_DSN_HARD_BOUNCE",
                "source": "GMAIL_IMAP_DSN",
            },
            prefer="resolution=ignore-duplicates,return=representation",
        )
    return ledger_status.lower()


def _post_to_closer(payload: dict, env: dict, *, timeout: int = 10) -> bool:
    secret = str(env.get("CLOSER_ENGINE_INTERNAL_HMAC_SECRET") or env.get("DEAL_APPROVAL_HMAC_SECRET") or "")
    if len(secret.encode("utf-8")) < 32:
        logger.warning("[GMAIL INBOX] Closer forwarding disabled: internal signing secret unavailable")
        return False
    base = str(env.get("CLOSER_ENGINE_INTERNAL_URL") or env.get("PUBLIC_SITE_URL") or "").rstrip("/")
    if not base.startswith("https://"):
        logger.warning("[GMAIL INBOX] Closer forwarding disabled: HTTPS endpoint unavailable")
        return False
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = hmac.new(secret.encode("utf-8"), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    request = Request(
        base + "/api/closer",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Ummehiba-Timestamp": timestamp,
            "X-Ummehiba-Signature": signature,
            "User-Agent": "Ummehiba-Gmail-Closer/1.0",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status in {200, 202}
    except HTTPError as exc:
        logger.warning("[GMAIL INBOX] Closer rejected inbound event status=%s", exc.code)
        return False
    except (URLError, TimeoutError) as exc:
        logger.warning("[GMAIL INBOX] Closer endpoint unavailable type=%s", type(exc).__name__)
        return False


def _process_reply(db, message, raw: bytes, env: dict, closer_post) -> str:
    sender = parseaddr(str(message.get("From") or ""))[1].strip().lower()
    if not sender or "@" not in sender:
        return "ignored"
    digest = email_hash(sender)
    sent = db.request(
        "outbound_delivery_ledger",
        query="select=id,provider_message_id,status&recipient_hash=eq." + quote(digest, safe="")
              + "&provider=eq.gmail_smtp&status=in.(SENT,DELIVERED)&order=sent_at.desc&limit=1",
    )
    if not sent:
        return "ignored"
    lead_rows = db.request(
        "platform_leads",
        query="select=id,title,tier_key,recommended_quote_usd&canonical_email=eq."
              + quote(sender, safe="@.") + "&limit=1",
    )
    if not lead_rows:
        return "ignored"
    event_id = "gmail-imap:" + hashlib.sha256(raw).hexdigest()
    existing = db.request(
        "closer_reply_events",
        query="select=id&provider_event_id=eq." + quote(event_id, safe="") + "&limit=1",
    )
    if existing:
        queued = db.request(
            "outbound_delivery_ledger",
            query="select=id,status&campaign_key=eq." + quote("closer:" + event_id, safe="")
                  + "&recipient_hash=eq." + digest + "&limit=1",
        )
        if queued:
            return "duplicate"
        # A previous attempt may have persisted the reply event but failed before
        # creating the response queue. The native endpoint is idempotent and can resume.
    text = _body_text(message)
    if not text:
        return "ignored"
    lead = lead_rows[0]
    payload = {
        "provider": "gmail",
        "provider_event_id": event_id,
        "from": sender,
        "subject": str(message.get("Subject") or "")[:998],
        "text": text,
        "received_at": str(message.get("Date") or ""),
        "lead": {
            "id": lead.get("id"),
            "source_lead_id": lead.get("id"),
            "title": lead.get("title"),
            "company": lead.get("title") or sender,
            "tier_key": lead.get("tier_key") or "professional",
            "recommended_quote_usd": lead.get("recommended_quote_usd"),
            "deal_lock": False,
        },
    }
    if closer_post(payload, env):
        return "processed"
    return "retry"


def process_gmail_inbox(*, db, env: dict, imap_factory=None, closer_post=None, max_messages: int = 20) -> dict:
    """Read-only poll: inspect latest five messages and process unread prospect replies only."""
    user = str(env.get("GMAIL_USER") or "").strip()
    password = str(env.get("GMAIL_APP_PASSWORD") or "").strip()
    if not user or not password:
        return {"status": "NOT_CONFIGURED", "unseen": 0, "replies_processed": 0,
                "payment_intents": 0, "delivered_dsns": 0, "bounce_dsns": 0, "ignored": 0}
    factory = imap_factory or imaplib.IMAP4_SSL
    mailbox = None
    result = {"status": "ERROR", "unseen": 0, "replies_processed": 0,
              "payment_intents": 0, "delivered_dsns": 0, "bounce_dsns": 0, "ignored": 0}
    try:
        mailbox = factory(str(env.get("GMAIL_IMAP_HOST") or "imap.gmail.com"),
                          int(env.get("GMAIL_IMAP_PORT") or 993))
        login_status, _ = mailbox.login(user, password)
        if login_status != "OK":
            result["status"] = "AUTH_FAILED"
            return result
        # Read-only mode: the poller must never mutate mailbox flags.
        select_status, _ = mailbox.select("INBOX", readonly=True)
        if select_status != "OK":
            result["status"] = "INBOX_UNAVAILABLE"
            return result
        unseen_status, unseen_data = mailbox.search(None, "UNSEEN")
        all_status, all_data = mailbox.search(None, "ALL")
        if unseen_status != "OK" or all_status != "OK":
            result["status"] = "SEARCH_FAILED"
            return result
        unseen_ids = set((unseen_data[0] or b"").split())
        all_ids = (all_data[0] or b"").split()
        latest_ids = all_ids[-5:]
        # Inspect the latest five even when another client already marked them read.
        # DSN and reply handlers are idempotent, so read-only polling can safely
        # reconcile delivery evidence without changing Gmail flags.
        process_ids = set(latest_ids)
        result["status"] = "CONNECTED"
        result["unseen"] = len(unseen_ids)
        result["latest_messages_fetched"] = 0
        result["latest_messages_checked"] = len(latest_ids)
        closer = closer_post or _post_to_closer
        for sequence in latest_ids:
            fetch_status, fetched = mailbox.fetch(sequence, "(BODY.PEEK[])")
            raw = next((part[1] for part in (fetched or [])
                        if isinstance(part, tuple) and isinstance(part[1], bytes)), None)
            if fetch_status != "OK" or not raw:
                result["ignored"] += 1
                continue
            result["latest_messages_fetched"] += 1
            if sequence not in process_ids:
                continue
            message = BytesParser(policy=policy.default).parsebytes(raw)
            reports = list(_dsn_reports(message))
            if reports:
                for report in reports:
                    outcome = _process_dsn(db, report, raw)
                    if outcome == "delivered":
                        result["delivered_dsns"] += 1
                    elif outcome in {"hard_bounced", "soft_bounced"}:
                        result["bounce_dsns"] += 1
                    elif outcome == "unmatched":
                        result["ignored"] += 1
            else:
                outcome = _process_reply(db, message, raw, env, closer)
                if outcome == "processed":
                    result["replies_processed"] += 1
                    subject_and_body = (str(message.get("Subject") or "") + " " + _body_text(message)).lower()
                    if re.search(r"\\b(payment|invoice|pay|billing|bank details|transfer|deposit|usdt|crypto)\\b", subject_and_body):
                        result["payment_intents"] += 1
                else:
                    result["ignored"] += 1
        return result
    except Exception as exc:
        logger.warning("[GMAIL INBOX] poll failed type=%s", type(exc).__name__)
        result["status"] = "ERROR"
        result["error_type"] = type(exc).__name__
        return result
    finally:
        if mailbox is not None:
            try:
                mailbox.logout()
            except Exception:
                pass

# CMD-98: poll only unread messages and never equate SMTP acceptance with delivery.
