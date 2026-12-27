"""Fail-closed Resend dispatcher with durable suppression and send ledger."""
from __future__ import annotations
import hashlib, hmac, json, logging, os, smtplib, ssl, time, uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from core.compliance_matrix import evaluate_compliance
from core.lead_gatekeeper import validate_lead_compliance, verify_permission, PermissionGateError
from core.prospect_research_queue import record_gate_decision

MAX_PER_RUN=2
MAX_PER_24H=24
MIN_GAP_SECONDS=120
TIERS=("Custom Web Platform MVP","Full-Stack SaaS Platform","Autonomous AI Agent Suite","Enterprise Workflow Automation","Multi-Agent Autonomous Operations","Custom Enterprise Architecture")

class DispatchError(RuntimeError):
    def __init__(self, message: str, *, http_status: int | None = None,
                 provider_code: str | None = None, safe_to_fallback: bool = False):
        super().__init__(message)
        self.http_status = http_status
        self.provider_code = provider_code
        self.safe_to_fallback = safe_to_fallback

logger = logging.getLogger(__name__)
AGENT_PHASES = (
    ("SCOUT", "Multi-vector public-source discovery"),
    ("CRAWLER", "Public contact-page and DOM extraction"),
    ("GATEKEEPER", "DNS MX, suppression and SHA-256 ledger checks"),
    ("STRATEGIST", "$1,000+ scope pricing"),
    ("COPYWRITER", "Compliant pitch and registered office footer"),
    ("SENTINEL", "Dispatch throttle, 24-hour cap and provider controls"),
    ("CLOSER", "Inbound reply and objection handling"),
    ("SETTLEMENT", "Verified payment and invoice reconciliation"),
    ("BOOSTER", "Resend sender and MIME preflight"),
    ("CATALYST", "Public-source candidate queue replenishment"),
)

def _trace_agent_phases(run_id: str) -> None:
    # Observability for pipeline responsibilities, not proof of separate deployed agents.
    for phase, description in AGENT_PHASES:
        logger.info("agent_phase run_id=%s phase=%s description=%s", run_id, phase, description)

def _resolve_sender(env: dict) -> str:
    return (env.get("RESEND_FROM_EMAIL") or env.get("SENDER_EMAIL") or
            env.get("GMAIL_USER") or "contact@ummehiba.agency").strip()

def canonical_email(value:str)->str:
    """Normalize mailbox casing and Gmail aliases for stable suppression hashes."""
    email = value.strip().lower()
    if email.count("@") != 1:
        return email
    local, domain = email.rsplit("@", 1)
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return local + "@" + domain

def email_hash(value:str)->str:
    return hashlib.sha256(canonical_email(value).encode()).hexdigest()

def _finalize_accepted_ledger(db: Any, query: str, *, provider: str, message_id: str) -> dict:
    """Persist and verify exactly one CLAIMED row after provider acceptance."""
    rows = db.request(
        "outbound_delivery_ledger",
        method="PATCH",
        query=query + "&status=eq.CLAIMED",
        body={
            "status": "SENT",
            "provider": provider,
            "provider_message_id": message_id,
            "sent_at": _now().isoformat(),
        },
        prefer="return=representation",
    )
    if not isinstance(rows, list) or len(rows) != 1:
        raise DispatchError(
            "Provider accepted message but ledger finalization returned "
            + str(len(rows) if isinstance(rows, list) else "invalid")
            + " rows"
        )
    row = rows[0]
    if (str(row.get("status") or "").upper() != "SENT"
            or str(row.get("provider_message_id") or "") != message_id):
        raise DispatchError("Provider accepted message but ledger finalization could not be verified")
    return row



def _record_gmail_acceptance_event(db: Any, message_id: str, recipient_hash: str) -> bool:
    """Record Gmail's SMTP acceptance separately from any later delivery receipt."""
    event_id = "gmail-smtp-accepted:" + hashlib.sha256(str(message_id).encode("utf-8")).hexdigest()
    try:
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
                "event_type": "email.accepted",
                "recipient_hash": recipient_hash,
            },
            prefer="return=representation",
        )
        return True
    except Exception as exc:
        # SMTP 250 is already authoritative acceptance; event telemetry must not
        # trigger a retry or re-send if the secondary event write fails.
        logger.error("[DELIVERY EVENT] Gmail acceptance event persistence failed type=%s",
                     type(exc).__name__)
        return False

class SupabaseREST:
    def __init__(self,url:str,key:str,timeout:int=15):
        if not url.startswith("https://") or not key: raise DispatchError("Supabase service configuration missing")
        self.base=url.rstrip("/")+"/rest/v1/"; self.key=key; self.timeout=timeout
    def request(self,table:str,*,method="GET",query="",body=None,prefer="return=representation"):
        url=self.base+quote(table,safe="")+("?"+query if query else "")
        data=None if body is None else json.dumps(body).encode()
        req=Request(url,data=data,method=method,headers={"apikey":self.key,"Authorization":"Bearer "+self.key,"Content-Type":"application/json","Accept":"application/json","Prefer":prefer})
        try:
            with urlopen(req,timeout=self.timeout) as response:
                raw=response.read()
                return json.loads(raw) if raw else []
        except HTTPError as exc:
            detail=exc.read(1000).decode("utf-8","replace")
            raise DispatchError(f"Supabase {table} returned HTTP {exc.code}: {detail}") from exc
        except (URLError,TimeoutError) as exc: raise DispatchError(f"Supabase {table} unavailable") from exc

def ledger_recipient_exists(db:Any,digest:str)->bool:
    """Never send a second cold-outreach message to the same canonical recipient."""
    if not digest:
        return False
    rows = db.request(
        "outbound_delivery_ledger",
        query="select=id,recipient_hash,recipient_email,created_at,status,failure_type,retry_count,max_retries,next_retry_at,campaign_key&recipient_hash=eq."
              + quote(digest, safe="") + "&order=created_at.desc",
    )
    if not rows:
        return False
    terminal = {"SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED", "SUPPRESSED", "CLAIMED"}
    if any(str(item.get("status") or "").upper() in terminal for item in rows):
        logger.info("[DEDUP BLOCK] recipient_hash=%s prior terminal ledger row exists", digest)
        return True
    row = rows[0]
    email = canonical_email(str(row.get("recipient_email") or ""))
    status = str(row.get("status") or "UNKNOWN").upper()
    failure_type = str(row.get("failure_type") or "").lower()
    try:
        retry_count = int(row.get("retry_count") or 0)
        max_retries = int(row.get("max_retries") or 0)
        retry_due = bool(row.get("next_retry_at")) and _parse(str(row["next_retry_at"])) <= _now()
    except (TypeError, ValueError):
        retry_count, max_retries, retry_due = 0, 0, False
    if status in {"FAILED", "SOFT_BOUNCED"} and failure_type in {"temporary", "soft_bounce"} and retry_due and retry_count < max_retries:
        logger.info("[RETRY ELIGIBLE] recipient_hash=%s failure_type=%s retry_count=%s max_retries=%s", digest, failure_type, retry_count, max_retries)
        return False
    domain = email.rsplit("@", 1)[-1] if "@" in email else "UNKNOWN"
    logger.info("[DEDUP BLOCK] email=%s domain=%s ledger_status=%s failure_type=%s; retry not eligible", email or "UNKNOWN", domain, status, failure_type or "none")
    return True
def _now()->datetime: return datetime.now(timezone.utc)
def _parse(value:str)->datetime:
    stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp

def _send_resend(candidate:dict,headers:dict,env:dict)->str:
    api_key=env.get("RESEND_API_KEY","")
    sender=_resolve_sender(env)
    if not api_key or not sender: raise DispatchError("Resend API key or verified sender is missing")
    if sender.split("<")[-1].split(">")[0].strip().lower() not in {"ummehiba290@gmail.com","contact@ummehiba.agency"}: raise DispatchError("Sender identity is not an approved Ummehiba address")
    payload={"from":sender,"to":[candidate["email"]],"subject":candidate["subject"],"html":candidate["html"],"text":candidate["text"],"headers":headers}
    req=Request("https://api.resend.com/emails",data=json.dumps(payload).encode(),method="POST",headers={"Authorization":"Bearer "+api_key,"Content-Type":"application/json","Accept":"application/json","User-Agent":"UmmeHibaEngine/1.0 (+https://ummehiba-agency-hq.vercel.app)"})
    try:
        with urlopen(req,timeout=20) as response: result=json.loads(response.read())
    except HTTPError as exc:
        raw = exc.read(2048).decode("utf-8", "replace")
        provider_code = None
        provider_message = raw or "Resend request rejected"
        try:
            detail = json.loads(raw) if raw else {}
            error = detail.get("error") if isinstance(detail, dict) else None
            if isinstance(error, dict):
                provider_code = str(error.get("name") or error.get("code") or "") or None
                provider_message = str(error.get("message") or provider_message)
            elif isinstance(detail, dict):
                provider_code = str(detail.get("name") or detail.get("code") or "") or None
                provider_message = str(detail.get("message") or detail.get("error") or provider_message)
        except (TypeError, ValueError):
            pass
        raise DispatchError(provider_message[:1000], http_status=exc.code,
                            provider_code=provider_code) from exc
    except (URLError,TimeoutError) as exc: raise DispatchError("Resend transport unavailable") from exc
    message_id=result.get("id")
    if not isinstance(message_id,str) or not message_id: raise DispatchError("Resend did not return a message ID")
    return message_id

def _gmail_smtp_configured(env: dict) -> bool:
    return all(str(env.get(key) or "").strip() for key in ("GMAIL_USER", "GMAIL_APP_PASSWORD"))


def _send_gmail_smtp(candidate: dict, headers: dict, env: dict) -> str:
    """Send through Gmail SMTP STARTTLS; return RFC Message-ID after 250 DATA acceptance."""
    from email.utils import getaddresses, make_msgid

    user = str(env.get("GMAIL_USER") or "").strip()
    password = str(env.get("GMAIL_APP_PASSWORD") or "").strip()
    if not user or not password:
        raise DispatchError("Gmail SMTP credentials are incomplete", safe_to_fallback=True)
    message = EmailMessage()
    message["From"] = user
    message["To"] = candidate["email"]
    message["Subject"] = candidate["subject"]
    message["Message-ID"] = make_msgid(domain=user.rsplit("@", 1)[-1])
    for key, value in headers.items():
        message[key] = value
    message.set_content(candidate["text"])
    message.add_alternative(candidate["html"], subtype="html")
    smtp = None
    stage = "connect"
    try:
        smtp = smtplib.SMTP("smtp.gmail.com", 587, timeout=20)
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        stage = "authentication"
        smtp.login(user, password)
        stage = "envelope"
        code, response = smtp.mail(user)
        if code != 250:
            raise DispatchError(f"Gmail SMTP MAIL rejected: {code} {response!r}", safe_to_fallback=True)
        recipients = [address for _, address in getaddresses([message["To"]]) if address]
        if not recipients:
            raise DispatchError("Gmail SMTP recipient missing", safe_to_fallback=True)
        for recipient in recipients:
            code, response = smtp.rcpt(recipient)
            if code not in (250, 251):
                raise DispatchError(f"Gmail SMTP RCPT rejected: {code} {response!r}", safe_to_fallback=True)
        stage = "data"
        code, response = smtp.data(message.as_bytes())
        response_text = response.decode("utf-8", "replace") if isinstance(response, bytes) else str(response)
        if code != 250:
            logger.error("GMAIL_SMTP_REJECTED smtp_code=%s smtp_response=%s", code, response_text[:300])
            raise DispatchError(f"Gmail SMTP DATA rejected: {code} {response_text[:300]}", safe_to_fallback=True)
        message_id = str(message["Message-ID"])
        logger.info("GMAIL_SMTP_ACCEPTED smtp_code=%s smtp_response=%s message_id=%s",
                    code, response_text[:300], message_id)
        return "gmail-smtp:" + message_id
    except DispatchError:
        raise
    except Exception as exc:
        # After DATA begins, a lost connection may hide successful acceptance; avoid duplicate fallback.
        raise DispatchError(f"Gmail SMTP {stage} failed: {type(exc).__name__}",
                            safe_to_fallback=stage != "data") from exc
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                pass


def _send_smtp(candidate:dict,headers:dict,env:dict)->str:
    host=env.get("SMTP_HOST",""); user=env.get("SMTP_USER",""); password=env.get("SMTP_PASSWORD","")
    sender=env.get("SMTP_FROM_EMAIL","")
    if not all((host,user,password,sender)): raise DispatchError("Authenticated SMTP configuration incomplete")
    if sender.strip().lower()!=user.strip().lower() and sender.strip().lower()!="contact@ummehiba.agency": raise DispatchError("SMTP From must match authenticated account or approved agency domain")
    message=EmailMessage(); message["From"]=sender; message["To"]=candidate["email"]; message["Subject"]=candidate["subject"]
    for key,value in headers.items(): message[key]=value
    message.set_content(candidate["text"]); message.add_alternative(candidate["html"],subtype="html")
    with smtplib.SMTP_SSL(host,int(env.get("SMTP_PORT","465")),context=ssl.create_default_context(),timeout=20) as smtp:
        smtp.login(user,password); refused=smtp.send_message(message)
    if refused: raise DispatchError("SMTP refused recipient")
    return "smtp:"+uuid.uuid4().hex


def _is_provider_wide_failure(exc: Exception) -> bool:
    """Stop retrying a transport after account-, edge-, or provider-wide rejection."""
    status = getattr(exc, "http_status", None)
    message = str(exc).lower()
    return status in {401, 403, 429} or "error code: 1010" in message or "cloudflare" in message

def _is_resend_edge_rejection(exc: Exception) -> bool:
    """A deterministic Resend 401/403 can fail over; never fail over on ambiguous timeouts."""
    status = getattr(exc, "http_status", None)
    message = str(exc).lower()
    return status in {401, 403} or "error code: 1010" in message

def _smtp_configured(env: dict) -> bool:
    """Require a complete authenticated SMTP identity before considering failover."""
    return all(str(env.get(key) or "").strip() for key in
               ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM_EMAIL"))

def _recent_provider_circuit_reason(db: Any, current: datetime) -> str | None:
    """Do not repeatedly hit Resend after a recent Resend-specific edge rejection."""
    since = (current - timedelta(hours=6)).isoformat()
    rows = db.request("outbound_delivery_ledger", query=(
        "select=error_details,created_at,provider&status=eq.FAILED&provider=eq.resend&created_at=gte." +
        quote(since) + "&order=created_at.desc&limit=25"
    ))
    for row in rows:
        details = row.get("error_details") if isinstance(row.get("error_details"), dict) else {}
        status = details.get("http_status")
        try:
            status = int(status) if status is not None else None
        except (TypeError, ValueError):
            status = None
        message = str(details.get("error_message") or "").lower()
        if status in {401, 403, 429} or "error code: 1010" in message or "cloudflare" in message:
            return "HTTP_" + str(status) if status is not None else "EDGE_1010"
    return None

def _provider_error_details(exc: Exception, env: dict) -> dict:
    """Persist actionable provider diagnostics without credentials or mailbox PII."""
    message = str(exc)[:1200]
    for value in (env or {}).values():
        if isinstance(value, str) and len(value) >= 8:
            message = message.replace(value, "[REDACTED]")
    message = __import__("re").sub(
        r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[REDACTED_EMAIL]", message, flags=__import__("re").I
    )
    message = __import__("re").sub(r"(?i)bearer\s+\S+", "Bearer [REDACTED]", message)
    return {
        "error_type": type(exc).__name__,
        "error_message": message[:500],
        "http_status": getattr(exc, "http_status", None),
        "provider_code": getattr(exc, "provider_code", None),
    }



def classify_delivery_failure(exc: Exception) -> tuple[str, int, int]:
    """Return (failure_type, retry_delay_hours, max_retries) from explicit evidence."""
    status = getattr(exc, "http_status", None)
    code = str(getattr(exc, "provider_code", "") or "").lower()
    message = str(exc).lower()
    evidence = code + " " + message

    if any(term in evidence for term in (
        "mailbox full", "quota exceeded", "greylist", "greylisted",
        "temporarily deferred", "try again later", "4.2.2", "4.7.1",
    )):
        return "soft_bounce", 72, 1
    if any(term in evidence for term in (
        "user unknown", "no such user", "invalid mailbox", "invalid recipient",
        "recipient address rejected", "5.1.1", "5.1.2", "domain not found",
        "nxdomain", "mailbox does not exist",
    )):
        return "hard_bounce", 0, 0
    if status in {408, 425, 429, 500, 502, 503, 504} or any(term in evidence for term in (
        "timeout", "timed out", "temporarily unavailable", "rate limit",
        "connection reset", "transport unavailable", "try later",
    )):
        return "temporary", 48, 2
    return "unknown", 0, 0


def _failure_ledger_patch(exc: Exception, env: dict) -> dict:
    failure_type, retry_hours, max_retries = classify_delivery_failure(exc)
    patch = {
        "status": "HARD_BOUNCED" if failure_type == "hard_bounce" else "FAILED",
        "failure_type": failure_type,
        "max_retries": max_retries,
        "next_retry_at": (_now() + timedelta(hours=retry_hours)).isoformat() if retry_hours else None,
        "error_details": {
            **_provider_error_details(exc, env),
            "failure_type": failure_type,
            "retry_delay_hours": retry_hours,
            "max_retries": max_retries,
        },
    }
    return patch


def _suppress_hard_bounce(db: Any, email: str) -> None:
    digest = email_hash(email)
    db.request(
        "suppression_list", method="POST", query="on_conflict=canonical_email",
        body={"canonical_email": canonical_email(email), "email_hash": digest,
              "reason": "OUTBOUND_HARD_BOUNCE", "source": "OUTBOUND_FAILURE_CLASSIFIER"},
        prefer="resolution=ignore-duplicates,return=representation",
    )


def _unsubscribe(email:str,secret:str,base_url:str)->str:
    if len(secret.encode())<32: raise DispatchError("UNSUBSCRIBE_HMAC_SECRET must be at least 32 bytes")
    token=hmac.new(secret.encode(),canonical_email(email).encode(),hashlib.sha256).hexdigest()
    return f"{base_url.rstrip('/')}/api/unsubscribe?email={quote(canonical_email(email))}&token={token}"


def consume_queued_replies(*, db: SupabaseREST, env: dict, mailer=None, sleep=time.sleep, now=None, budget=MAX_PER_RUN, force_smtp=False, resend_circuit_open=False) -> dict:
    """Send Closer responses before cold outreach; malformed/legacy rows stay queued."""
    if budget <= 0: return {"sent": 0, "skipped": 0, "errors": [], "message_ids": []}
    current = now or _now()
    rows = db.request("outbound_delivery_ledger", query="select=id,recipient_email,recipient_hash,subject,text,html,metadata,created_at&status=eq.QUEUED&order=created_at.asc&limit="+str(min(budget, MAX_PER_RUN)))
    sent = 0; skipped = 0; errors = []; message_ids = []; provider_circuit_open = False
    gmail_primary = _gmail_smtp_configured(env) and mailer is None
    sender = mailer or (_send_gmail_smtp if gmail_primary else _send_smtp if force_smtp or (not env.get("RESEND_API_KEY") and _smtp_configured(env)) else _send_resend if env.get("RESEND_API_KEY") else _send_smtp)
    for row in rows:
        if sent >= budget: break
        email = canonical_email(str(row.get("recipient_email") or ""))
        digest = email_hash(email) if email else ""
        if not row.get("id") or not email or not row.get("subject") or not row.get("text") or not row.get("html"):
            skipped += 1; errors.append("QUEUED_REPLY_MISSING_REQUIRED_FIELDS"); continue
        if row.get("recipient_hash") and row["recipient_hash"] != digest:
            skipped += 1; errors.append("QUEUED_REPLY_HASH_MISMATCH"); continue
        suppressed = db.request("suppression_list", query="select=id&or=(canonical_email.eq."+quote(email,safe="@.")+",email_hash.eq."+digest+")&limit=1")
        if suppressed:
            db.request("outbound_delivery_ledger", method="PATCH", query="id=eq."+quote(str(row["id"]),safe=""), body={"status":"SUPPRESSED","metadata":{**(row.get("metadata") if isinstance(row.get("metadata"), dict) else {}),"reason":"SUPPRESSION_LIST_MATCH"}})
            skipped += 1; errors.append("QUEUED_REPLY_SUPPRESSED"); continue
        recent = db.request("outbound_delivery_ledger", query="select=sent_at,status&created_at=gte."+quote((current-timedelta(hours=24)).isoformat())+"&status=in.(CLAIMED,SENT,DELIVERED,HARD_BOUNCED,SOFT_BOUNCED,COMPLAINED)")
        if len(recent) >= MAX_PER_24H:
            errors.append("ROLLING_24H_CAP"); break
        stamps = [_parse(item["sent_at"]) for item in recent if item.get("sent_at")]
        if stamps and (current-max(stamps)).total_seconds() < MIN_GAP_SECONDS:
            errors.append("MINIMUM_GAP"); break
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        headers = {"List-Unsubscribe": f"<{_unsubscribe(email, env['UNSUBSCRIBE_HMAC_SECRET'], env['PUBLIC_SITE_URL'])}>", "List-Unsubscribe-Post":"List-Unsubscribe=One-Click"}
        candidate = {"email":email,"subject":row["subject"],"text":row["text"],"html":row["html"]}
        claim = db.request("outbound_delivery_ledger", method="PATCH", query="id=eq."+quote(str(row["id"]),safe="")+"&status=eq.QUEUED", body={"status":"CLAIMED"})
        if not claim:
            skipped += 1; errors.append("QUEUED_REPLY_CLAIM_LOST"); continue
        try:
            provider_used = "gmail_smtp" if gmail_primary else "smtp" if force_smtp or (not env.get("RESEND_API_KEY") and _smtp_configured(env)) else "resend"
            try:
                message_id = sender(candidate, headers, env)
            except Exception as primary_exc:
                if gmail_primary:
                    if not getattr(primary_exc, "safe_to_fallback", False) or not env.get("RESEND_API_KEY") or resend_circuit_open:
                        raise
                    logger.warning("Queued reply Gmail SMTP failed safely; attempting Resend fallback")
                    message_id = _send_resend(candidate, headers, env)
                    provider_used = "resend"
                elif mailer is None and not force_smtp and _smtp_configured(env) and _is_resend_edge_rejection(primary_exc):
                    logger.warning("Queued reply Resend rejection HTTP %s; failing over to configured SMTP", getattr(primary_exc, "http_status", None))
                    message_id = _send_smtp(candidate, headers, env)
                    provider_used = "smtp"
                else:
                    raise
            if provider_used == "gmail_smtp":
                _record_gmail_acceptance_event(db, message_id, digest)
            _finalize_accepted_ledger(
                db,
                "id=eq." + quote(str(row["id"]), safe=""),
                provider=provider_used,
                message_id=message_id,
            )
            message_ids.append(message_id)
            sent += 1; current = _now()
            if sent < budget: sleep(MIN_GAP_SECONDS); current = _now()
        except Exception as exc:
            try:
                failure_patch = _failure_ledger_patch(exc, env)
                db.request("outbound_delivery_ledger", method="PATCH",
                    query="id=eq."+quote(str(row["id"]),safe="")+"&status=eq.CLAIMED",
                    body=failure_patch)
                if failure_patch["failure_type"] == "hard_bounce":
                    _suppress_hard_bounce(db, email)
            except Exception as persist_exc:
                logger.error("Queued reply failure detail persistence failed row_id=%s error=%s",
                             row.get("id"), type(persist_exc).__name__)
            errors.append("QUEUED_REPLY_DISPATCH_FAILED:"+type(exc).__name__); skipped += 1
            if _is_provider_wide_failure(exc):
                provider_circuit_open = True
                errors.append("PROVIDER_CIRCUIT_OPEN")
                break
    return {"sent":sent,"skipped":skipped,"errors":errors,"provider_circuit_open":provider_circuit_open,"message_ids":message_ids}

def _emit_dispatch_telemetry(summary: dict, env: dict) -> bool:
    webhook = env.get("DISCORD_BOSS_WEBHOOK_URL") or env.get("DISCORD_BOSS_WEBHOOK")
    if not webhook:
        return False
    fmt = dict(summary)
    fmt.setdefault("resend_ids", fmt.pop("resend_message_ids", []))
    fmt.setdefault("rejection_reasons", {})
    for key in ("replies_sent", "cold_sent", "skipped", "bounce_rate",
                "status", "staged_this_run", "inspected", "eligible", "sent"):
        fmt.setdefault(key, 0 if key != "status" else "UNKNOWN")
    payload = {"content": ("Outbound dispatcher: replies_sent={replies_sent}, cold_sent={cold_sent}, skipped={skipped}, bounce_rate={bounce_rate:.2%}, status={status}\\n\\n🚦 Dispatch Handoff\\nStaged this run: {staged_this_run}\\nInspected: {inspected}\\nEligible: {eligible}\\nSent: {sent}\\nResend IDs: {resend_ids}\\nRejected reasons: {rejection_reasons}").format(**fmt)}
    req = Request(webhook, data=json.dumps(payload).encode(), method="POST", headers={"Content-Type":"application/json","User-Agent":"UmmeHiba-Agency-Bot/1.0"})
    try:
        with urlopen(req, timeout=8) as response:
            response.read()
        return True
    except Exception:
        # Telemetry failure must not re-send already accepted mail.
        logger.exception("Dispatch telemetry delivery failed")
        return False

def dispatch_batch(candidates:list[dict],*,db:SupabaseREST,env:dict|None=None,sleep=time.sleep,mailer=None,now=None,staged_this_run:int=0,pre_inspected:int|None=None,pre_rejection_reasons:dict|None=None)->dict:
    env=env or os.environ; current=now or _now()
    if env.get("ENABLE_AUTONOMOUS_OUTREACH","false").lower()!="true": return {"sent":0,"skipped":len(candidates),"reason":"OUTREACH_DISABLED"}
    if env.get("OUTBOUND_DISPATCHER_READY","false").lower()!="true": return {"sent":0,"skipped":len(candidates),"reason":"DISPATCHER_NOT_READY"}
    if not env.get("PUBLIC_SITE_URL") or not env.get("UNSUBSCRIBE_HMAC_SECRET"): raise DispatchError("public URL and unsubscribe signing secret required")
    if len(str(env.get("UNSUBSCRIBE_HMAC_SECRET", "")).encode()) < 32: raise DispatchError("unsubscribe signing secret must be at least 32 bytes")
    run_id=env.get("GITHUB_RUN_ID") or str(uuid.uuid4()); sent=0; skipped=0; errors=[]; resend_ids=[]; inspected=int(pre_inspected or 0); eligible=0; rejected=sum((pre_rejection_reasons or {}).values()); rejection_reasons=dict(pre_rejection_reasons or {})
    _trace_agent_phases(run_id)
    provider_circuit_reason = _recent_provider_circuit_reason(db, current)
    gmail_primary = _gmail_smtp_configured(env) and mailer is None
    force_smtp = bool(provider_circuit_reason and _smtp_configured(env) and mailer is None and not gmail_primary)
    # A Resend circuit suppresses Resend attempts only; Gmail SMTP remains independent.
    if provider_circuit_reason and not force_smtp and not gmail_primary:
        summary={"sent":0,"skipped":len(candidates),"errors":["PROVIDER_CIRCUIT_OPEN:"+provider_circuit_reason],"resend_message_ids":[],"run_id":run_id,"replies_sent":0,"cold_sent":0,"bounce_rate":0.0,"status":"PROVIDER_CIRCUIT_OPEN","provider_circuit_open":True,"provider_circuit_reason":provider_circuit_reason,"staged_this_run":staged_this_run,"inspected":inspected,"eligible":0,"rejected":rejected,"rejection_reasons":rejection_reasons}
        summary["telemetry_persisted"] = _emit_dispatch_telemetry(summary, env)
        logger.warning("[DISPATCH] Resend circuit open reason=%s; no SMTP failover credentials configured", provider_circuit_reason)
        return summary
    if force_smtp:
        logger.warning("[DISPATCH] Resend circuit open; using explicitly configured authenticated SMTP transport")
    recent=db.request("outbound_delivery_ledger",query="select=sent_at,status&created_at=gte."+quote((current-timedelta(hours=24)).isoformat())+"&status=in.(CLAIMED,SENT,DELIVERED,HARD_BOUNCED,SOFT_BOUNCED,COMPLAINED)")
    if len(recent)>=MAX_PER_24H: return {"sent":0,"skipped":len(candidates),"reason":"ROLLING_24H_CAP"}
    bounce=db.request("outbound_delivery_ledger",query="select=status&status=in.(DELIVERED,HARD_BOUNCED)&created_at=gte."+quote((current-timedelta(hours=24)).isoformat()))
    hard=sum(1 for row in bounce if row["status"]=="HARD_BOUNCED")
    if bounce and hard/len(bounce)>=0.02: return {"sent":0,"skipped":len(candidates),"reason":"HARD_BOUNCE_CIRCUIT_OPEN"}
    reply_result = consume_queued_replies(db=db, env=env, mailer=mailer, sleep=sleep, now=current, budget=min(MAX_PER_RUN, MAX_PER_24H-len(recent)), force_smtp=force_smtp, resend_circuit_open=bool(provider_circuit_reason))
    sent += reply_result["sent"]; skipped += reply_result["skipped"]; errors.extend(reply_result["errors"])
    resend_ids.extend(reply_result.get("message_ids", []))
    if reply_result.get("provider_circuit_open"):
        summary={"sent":sent,"skipped":skipped+len(candidates),"errors":errors+["PROVIDER_CIRCUIT_OPEN"],"resend_message_ids":resend_ids,"run_id":run_id,"replies_sent":reply_result["sent"],"cold_sent":0,"bounce_rate":(hard/len(bounce)) if bounce else 0.0,"status":"PROVIDER_CIRCUIT_OPEN","provider_circuit_open":True,"staged_this_run":staged_this_run,"inspected":inspected,"eligible":0,"rejected":rejected,"rejection_reasons":rejection_reasons}
        summary["telemetry_persisted"] = _emit_dispatch_telemetry(summary, env)
        return summary
    # The queued-reply phase may have slept; refresh the clock before cold outreach.
    current = _now()
    provider_circuit_open = False
    smtp_failover_used = force_smtp
    # Re-check publisher exclusions at dispatch time so stale READY rows cannot
    # bypass a newer discovery-source filter.
    from core.hunter_discovery import _host, _is_non_prospect_publisher
    for candidate in candidates[:20]:
        if sent>=MAX_PER_RUN: break
        def reject(reason):
            nonlocal skipped, rejected
            skipped += 1
            rejected += 1
            rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1
            logger.info("dispatch_rejected run_id=%s lead_id=%s reason=%s", run_id, candidate.get("lead_id"), reason)
        candidate_host = _host(str(candidate.get("website") or candidate.get("source_reference") or ""))
        email_host = canonical_email(str(candidate.get("email") or "")).rsplit("@", 1)[-1]
        if _is_non_prospect_publisher(candidate_host) or _is_non_prospect_publisher(email_host):
            reject("non_prospect_publisher_domain")
            continue
        if not candidate.get("subject"):
            reject("missing_subject"); continue
        if not candidate.get("text") or not candidate.get("html"):
            reject("missing_body"); continue
        if not candidate.get("outbound_approved"):
            reject("missing_permission"); continue
        if not candidate.get("mx_verified"):
            reject("mx_failed"); continue
        email=canonical_email(str(candidate.get("email","")))
        if not email or len(email)>254 or email.count("@")!=1: reject("missing_permission"); errors.append("INVALID_EMAIL"); continue
        if candidate.get("tier_label") not in TIERS: reject("missing_permission"); errors.append("INVALID_TIER"); continue
        if not candidate.get("mx_verified") or not candidate.get("outbound_approved"): reject("mx_failed" if not candidate.get("mx_verified") else "missing_permission"); errors.append("CONTACT_NOT_VERIFIED_OR_APPROVED"); continue
        suppression_rows = db.request("suppression_list", query="select=canonical_email,email_hash&or=(canonical_email.eq."+quote(email,safe="@.")+",email_hash.eq."+email_hash(email)+")")
        suppression_set = set()
        for item in suppression_rows:
            if item.get("canonical_email"): suppression_set.add(str(item["canonical_email"]).strip().lower())
            if item.get("email_hash"): suppression_set.add(str(item["email_hash"]).strip().lower())
        gate_lead = dict(candidate)
        gate_lead["email"] = email
        gate_lead["target_budget"] = candidate.get("target_budget", candidate.get("budget"))
        gate_lead["unsubscribe_functional"] = len(str(env.get("UNSUBSCRIBE_HMAC_SECRET", "")).encode()) >= 32
        staged_mx_hosts = gate_lead.get("mx_hosts")
        if gate_lead.get("mx_verified") is True and isinstance(staged_mx_hosts, (list, tuple)) and staged_mx_hosts:
            logger.info("[DISPATCH] domain=%s MX pre-verified, proceeding hosts=%s", email.rsplit("@", 1)[-1], list(staged_mx_hosts))
        else:
            logger.info("[DISPATCH] domain=%s has no staging MX proof; Gatekeeper will perform live MX verification", email.rsplit("@", 1)[-1])
        gate_ok, gate_reason = validate_lead_compliance(gate_lead, suppression_set)
        if not gate_ok:
            record_gate_decision(db, gate_lead, rejection_reason=gate_reason)
            reject("suppressed" if gate_reason == "SUPPRESSED" else "missing_permission")
            errors.append("SUPPRESSED" if gate_reason == "SUPPRESSED" else "LEAD_GATE:" + gate_reason); continue
        permission_audit = {key: candidate[key] for key in ("legal_basis", "jurisdiction", "email_type", "lia_recorded", "lia_purpose", "lia_necessity", "lia_balancing", "lia_source_url", "source_url", "source_reference", "consent_type", "consent_source", "consent_reference", "consent_granted_at", "business_role_relevance_evidence", "publicly_published", "no_unsolicited_statement", "employee_count", "employee_size_status", "target_score", "industry") if key in candidate}
        compliance_lead = dict(candidate)
        compliance_lead.update(candidate.get("compliance") or {})
        if compliance_lead.get("legal_basis") == "legitimate_interest_pecr":
            compliance_lead["lia_basis"] = "documented purpose, necessity and balancing assessment"
        compliance_lead.update({"email":email,"subject":candidate.get("subject"),"unsubscribe_functional":True})
        compliant, jurisdiction, compliance_headers, rejection=evaluate_compliance(compliance_lead,postal_address=env.get("BUSINESS_POSTAL_ADDRESS"))
        if not compliant: reject("missing_permission"); errors.append("COMPLIANCE_BLOCK:"+jurisdiction+":"+rejection); continue
        digest=email_hash(email)
        if ledger_recipient_exists(db,digest):
            reject("duplicate_in_ledger"); errors.append("ALREADY_DISPATCHED_IN_LEDGER"); continue
        suppressed=db.request("suppression_list",query="select=id&or=(canonical_email.eq."+quote(email,safe="@.")+",email_hash.eq."+digest+")&limit=1")
        if suppressed:
            reject("suppressed")
            suppression_row={"run_id":run_id,"campaign_key":str(candidate.get("campaign_key") or candidate.get("lead_id") or digest),"recipient_hash":digest,"recipient_email":email,"provider":"none","status":"SUPPRESSED","source":"COLD_OUTREACH","metadata":{"reason":"SUPPRESSION_LIST_MATCH"}}
            db.request("outbound_delivery_ledger",method="POST",body=suppression_row,prefer="return=representation")
            errors.append("SUPPRESSED"); continue
        # Any active public contact rate-limit record for the recipient hash blocks.
        limits=db.request("public_contact_rate_limits",query="select=id&contact_hash=eq."+digest+"&limit=1")
        if limits: reject("suppressed"); errors.append("RATE_LIMITED"); continue
        recent=db.request("outbound_delivery_ledger",query="select=sent_at,status&created_at=gte."+quote((current-timedelta(hours=24)).isoformat())+"&status=in.(CLAIMED,SENT,DELIVERED,HARD_BOUNCED,SOFT_BOUNCED,COMPLAINED)")
        if len(recent)>=MAX_PER_24H: reject("missing_permission"); errors.append("ROLLING_24H_CAP"); break
        stamps=[_parse(row["sent_at"]) for row in recent if row.get("sent_at")]
        if stamps and (current-max(stamps)).total_seconds()<MIN_GAP_SECONDS:
            reject("missing_permission"); errors.append("MINIMUM_GAP"); break
        # Unique campaign/hash claim prevents duplicate send attempts across concurrent runs.
        active_provider = "gmail_smtp" if gmail_primary else "smtp" if force_smtp or (not env.get("RESEND_API_KEY") and _smtp_configured(env)) else "resend" if env.get("RESEND_API_KEY") else "smtp"
        campaign_key = str(candidate.get("campaign_key") or candidate.get("lead_id") or digest)
        retry_rows = db.request(
            "outbound_delivery_ledger",
            query="select=id,campaign_key,retry_count,max_retries,failure_type,next_retry_at&recipient_hash=eq."
                  + digest + "&status=in.(FAILED,SOFT_BOUNCED)&failure_type=in.(temporary,soft_bounce)&order=created_at.desc&limit=10",
        )
        retry_row = None
        for prior in retry_rows or []:
            try:
                due = bool(prior.get("next_retry_at")) and _parse(str(prior["next_retry_at"])) <= current
                allowed = int(prior.get("retry_count") or 0) < int(prior.get("max_retries") or 0)
            except (TypeError, ValueError):
                due, allowed = False, False
            if due and allowed:
                retry_row = prior
                break
        claim={"run_id":run_id,"campaign_key":campaign_key,"recipient_hash":digest,"recipient_email":email,"provider":active_provider,"status":"CLAIMED","failure_type":None,"retry_count":0,"max_retries":0,"next_retry_at":None,"metadata":{"permission_verified":True,**permission_audit}}
        try:
            if retry_row:
                claimed = db.request(
                    "outbound_delivery_ledger", method="PATCH",
                    query="id=eq." + quote(str(retry_row["id"]), safe="") + "&status=eq." + quote(str(retry_row.get("status") or "FAILED"), safe=""),
                    body={"status":"CLAIMED","run_id":run_id,"provider":active_provider,
                          "retry_count":int(retry_row.get("retry_count") or 0)+1,
                          "next_retry_at":None,"error_details":{}},
                    prefer="return=representation",
                )
                if not isinstance(claimed, list) or len(claimed) != 1:
                    reject("duplicate_in_ledger"); errors.append("RETRY_CLAIM_LOST"); continue
                claim["campaign_key"] = str(retry_row.get("campaign_key") or campaign_key)
            else:
                db.request("outbound_delivery_ledger",method="POST",body=claim,prefer="return=representation")
        except DispatchError:
            reject("duplicate_in_ledger"); errors.append("CLAIM_FAILED"); continue
        eligible += 1
        unsub=_unsubscribe(email,env["UNSUBSCRIBE_HMAC_SECRET"],env["PUBLIC_SITE_URL"])
        compliance_headers.pop("From", None)
        headers={**compliance_headers,"List-Unsubscribe":f"<{unsub}>","List-Unsubscribe-Post":"List-Unsubscribe=One-Click"}
        if mailer is not None:
            sender = mailer
        elif active_provider == "gmail_smtp":
            sender = _send_gmail_smtp
        elif active_provider == "resend":
            from core.deliverability_booster import DeliverabilityBooster
            sender = DeliverabilityBooster(env=env).send
        else:
            sender = _send_smtp
        provider_accepted=False
        try:
            try:
                message_id=sender(candidate,headers,env)
            except Exception as primary_exc:
                if (mailer is None and active_provider == "gmail_smtp" and
                        getattr(primary_exc, "safe_to_fallback", False) and
                        env.get("RESEND_API_KEY") and not provider_circuit_reason):
                    logger.warning("[DISPATCH] Gmail SMTP failed safely; attempting Resend fallback")
                    active_provider = "resend"
                    claim["provider"] = "resend"
                    db.request("outbound_delivery_ledger",method="PATCH",query="campaign_key=eq."+quote(claim["campaign_key"],safe="")+"&recipient_hash=eq."+digest+"&status=eq.CLAIMED",body={"provider":"resend"})
                    from core.deliverability_booster import DeliverabilityBooster
                    message_id = DeliverabilityBooster(env=env).send(candidate,headers,env)
                elif (mailer is None and active_provider == "resend" and
                      _smtp_configured(env) and _is_resend_edge_rejection(primary_exc)):
                    logger.warning("[DISPATCH] Resend rejected request with HTTP %s; failing over to configured SMTP", getattr(primary_exc, "http_status", None))
                    active_provider = "smtp"
                    smtp_failover_used = True
                    claim["provider"] = "smtp"
                    db.request("outbound_delivery_ledger",method="PATCH",query="campaign_key=eq."+quote(claim["campaign_key"],safe="")+"&recipient_hash=eq."+digest+"&status=eq.CLAIMED",body={"provider":"smtp"})
                    message_id = _send_smtp(candidate,headers,env)
                else:
                    raise
            provider_accepted=True
            if active_provider == "gmail_smtp":
                _record_gmail_acceptance_event(db, message_id, digest)
            resend_ids.append(message_id)
            _finalize_accepted_ledger(
                db,
                "campaign_key=eq." + quote(claim["campaign_key"], safe="") + "&recipient_hash=eq." + digest,
                provider=active_provider,
                message_id=message_id,
            )
            if candidate.get("lead_id"):
                try:
                    db.request("platform_leads", method="PATCH", query="id=eq."+quote(str(candidate["lead_id"]),safe="")+"&status=eq.READY_FOR_DISPATCH", body={"status":"DISPATCHED"})
                except Exception as status_exc:
                    # Provider acceptance and the SENT ledger are authoritative; do not
                    # misreport an accepted email as failed if lead-status reconciliation lags.
                    logger.error("Lead status reconciliation failed lead_id=%s error=%s", candidate["lead_id"], type(status_exc).__name__)
        except Exception as exc:
            if provider_accepted:
                # The transport accepted the message. A ledger write failure must never
                # classify it as skipped or trigger a retry that could duplicate outreach.
                sent += 1
                errors.append("LEDGER_FINALIZATION_FAILED")
                details = _provider_error_details(exc, env)
                logger.error(
                    "[DISPATCH] provider accepted message but SENT ledger finalization failed "
                    "campaign=%s provider=%s error_type=%s error_message=%s",
                    claim["campaign_key"], claim.get("provider"),
                    details["error_type"], details["error_message"],
                )
                current = _now()
                if sent < MAX_PER_RUN and len(candidates) > sent:
                    sleep(MIN_GAP_SECONDS)
                    current = _now()
                continue
            details = _provider_error_details(exc, env)
            logger.error(
                "[DISPATCH PROVIDER ERROR] provider=%s campaign=%s error_type=%s "
                "http_status=%s provider_code=%s message=%s",
                claim.get("provider"), claim["campaign_key"], details["error_type"],
                details["http_status"], details["provider_code"], details["error_message"],
            )
            try:
                failure_patch = _failure_ledger_patch(exc, env)
                db.request("outbound_delivery_ledger", method="PATCH",
                    query="campaign_key=eq."+quote(claim["campaign_key"],safe="")+
                          "&recipient_hash=eq."+digest+"&status=eq.CLAIMED",
                    body=failure_patch)
                if failure_patch["failure_type"] == "hard_bounce":
                    _suppress_hard_bounce(db, email)
            except Exception as persist_exc:
                logger.error("Dispatch failure detail persistence failed campaign=%s error=%s",
                             claim["campaign_key"], type(persist_exc).__name__)
            errors.append(type(exc).__name__)
            skipped += 1
            if _is_provider_wide_failure(exc):
                if claim.get("provider") == "resend":
                    provider_circuit_open = True
                    errors.append("PROVIDER_CIRCUIT_OPEN")
                logger.error("[DISPATCH] provider-wide rejection; stopping remaining candidates run_id=%s provider=%s status=%s", run_id, claim.get("provider"), getattr(exc, "http_status", None))
                break
            continue
        sent+=1; current=_now()
        if sent<MAX_PER_RUN and len(candidates)>sent:
            sleep(MIN_GAP_SECONDS)
            current=_now()
    summary={"sent":sent,"skipped":skipped,"errors":errors,"resend_message_ids":resend_ids,"run_id":run_id,"replies_sent":reply_result["sent"],"cold_sent":sent-reply_result["sent"],"bounce_rate":(hard/len(bounce)) if bounce else 0.0,"status":"PROVIDER_CIRCUIT_OPEN" if provider_circuit_open else ("CIRCUIT_OPEN" if bounce and hard/len(bounce)>=0.02 else "OK"),"provider_circuit_open":provider_circuit_open,"booster_status":"GMAIL_SMTP_PRIMARY" if gmail_primary and sent > 0 else "SMTP_FAILOVER" if smtp_failover_used and sent > 0 else "OK" if sent > 0 and env.get("RESEND_API_KEY") else "STANDBY","staged_this_run":staged_this_run,"inspected":inspected,"eligible":eligible,"rejected":rejected,"rejection_reasons":rejection_reasons}
    summary["telemetry_persisted"] = _emit_dispatch_telemetry(summary, env)
    logger.info("[DISPATCH] inspected=%s eligible=%s sent=%s throttled=%s errors=%s resend_ids=%s",
        inspected, eligible, sent, sum(1 for item in errors if item in {"MINIMUM_GAP", "ROLLING_24H_CAP"}),
        len(errors), resend_ids)
    return summary

def load_candidates(db:SupabaseREST, *, discover:bool=True, diagnostics:dict|None=None)->list[dict]:
    """Load qualified leads; optionally discover only when fewer than two are ready."""
    def convert(rows):
        labels={"starter":"Custom Web Platform MVP","growth":"Full-Stack SaaS Platform","professional":"Autonomous AI Agent Suite","automation":"Enterprise Workflow Automation","enterprise":"Multi-Agent Autonomous Operations","custom":"Custom Enterprise Architecture"}
        result=[]
        seen_business_domains = set()
        stats = diagnostics if diagnostics is not None else {}
        stats["rows_seen"] = stats.get("rows_seen", 0) + len(rows)
        for row in rows:
            hints=row.get("contact_hints") or {}; email=row.get("canonical_email") or hints.get("email")
            missing = [key for key, value in (
                ("email", email), ("outbound_approved", hints.get("outbound_approved")),
                ("mx_verified", hints.get("mx_verified")), ("subject", hints.get("subject")),
                ("body_text", hints.get("body_text")), ("body_html", hints.get("body_html")),
            ) if not value]
            if missing:
                stats["missing_copy_or_approval"] = stats.get("missing_copy_or_approval", 0) + 1
                stats.setdefault("reasons", []).append({"business": row.get("title"), "website": hints.get("website"), "reason": "MISSING_" + ",".join(missing)})
                continue
            permission = {key: hints.get(key) for key in (
                "mx_hosts", "mx_verified", "is_permission_verified", "consent_type", "consent_source", "consent_reference",
                "consent_granted_at", "legal_basis", "jurisdiction", "email_type", "lia_recorded",
                "lia_purpose", "lia_necessity", "lia_balancing", "lia_source_url", "source_url", "consent_type",
                "corporate_subscriber_verified", "corporate_registry_verified", "corporate_registry_url",
                "corporate_registry_id", "corporate_registry_name", "corporate_registry_entity_type",
                "website_crawl_evidence", "business_type", "entity_type", "public_business_context", "public_founder_context",
                "source_reference", "business_relevance_score", "transparency_notice_included",
                "publicly_published", "no_unsolicited_statement", "business_role_relevance_confirmed",
                "business_role_relevance_evidence", "business_category", "employee_count", "employee_size_status", "target_score", "target_match", "industry", "corporate_evidence_type",
                "corporate_evidence_source_url", "website", "unsubscribe_functional", "opt_out_included",
            )}
            permission.update({"email": canonical_email(email), "country": row.get("client_country")})
            try:
                verified_permission = verify_permission(permission)
                permission.update(verified_permission)
            except PermissionGateError as exc:
                reason = str(exc)
                domain = permission["email"].rsplit("@", 1)[-1] if "@" in permission["email"] else ""
                logger.info("[GATEKEEPER REJECT] domain=%s email_present=%s jurisdiction=%s legal_basis=%s reason=%s detail=%s",
                            domain or "UNKNOWN", bool(permission.get("email")),
                            permission.get("jurisdiction") or row.get("client_country") or "UNKNOWN",
                            permission.get("legal_basis") or "NONE", "MISSING_PERMISSION_EVIDENCE", reason)
                record_gate_decision(db, permission, rejection_reason=reason)
                stats["permission_rejected"] = stats.get("permission_rejected", 0) + 1
                stats.setdefault("reasons", []).append({"business": row.get("title"), "website": hints.get("website"), "reason": str(exc)})
                continue
            website_host = str(hints.get("website") or "").strip().lower()
            website_host = website_host.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].removeprefix("www.")
            email_domain = canonical_email(email).rsplit("@", 1)[-1]
            business_domain = website_host or email_domain
            if business_domain in seen_business_domains:
                stats.setdefault("reasons", []).append({"business": row.get("title"), "website": hints.get("website"), "reason": "DUPLICATE_BUSINESS_DOMAIN"})
                continue
            digest=email_hash(email)
            if ledger_recipient_exists(db,digest):
                stats.setdefault("reasons", []).append({"business": row.get("title"), "reason": "duplicate_in_ledger"})
                continue
            seen_business_domains.add(business_domain)
            stats["eligible"] = stats.get("eligible", 0) + 1
            stats.setdefault("eligible_leads", []).append({
                "lead_id": row.get("id"), "business": row.get("title"),
                "website": permission.get("website"), "source_url": permission.get("source_reference") or permission.get("source_url"),
                "email": canonical_email(email), "jurisdiction": permission.get("jurisdiction") or row.get("client_country"),
                "legal_basis": permission.get("legal_basis"), "tier": labels.get(str(row.get("tier_key") or "").lower(), row.get("tier_label")),
                "crawler_evidence_captured": bool(permission.get("website_crawl_evidence")),
            })
            evidence = permission.get("website_crawl_evidence") or {}
            page_evidence = evidence.get("page_evidence") if isinstance(evidence, dict) else []
            about_text = " ".join(
                str(page.get("text") or "") for page in (page_evidence or [])
                if isinstance(page, dict) and page.get("kind") in {"about", "home"}
            )[:12000]
            result.append({"lead_id":row["id"],"campaign_key":row["id"],"email":canonical_email(email),
                "company": row.get("title") or "unknown", "title": row.get("title") or "unknown",
                "about_text": about_text,
                "tier_label":labels.get(str(row.get("tier_key") or "").lower(),row.get("tier_label")),
                "target_budget":row.get("recommended_quote_usd"),
                "subject":hints["subject"],"text":hints["body_text"],"html":hints["body_html"],**permission,
                "client_country":row.get("client_country"),"mx_verified":True,"outbound_approved":True,
                "compliance":hints.get("compliance") or {"client_country":row.get("client_country"),
                "business_relevance_score":hints.get("business_relevance_score"),"lia_basis":hints.get("lia_basis"),
                "public_business_context":hints.get("public_business_context"),"subject_is_truthful":hints.get("subject_is_truthful")}})
        return result
    # Inspect up to 20 newest READY_FOR_DISPATCH rows; dispatch_batch applies
    # per-record permission, suppression, compliance, ledger and throttle gates.
    query="select=id,canonical_email,tier_key,tier_label,recommended_quote_usd,title,description,contact_hints,client_country,status,created_at&status=eq.READY_FOR_DISPATCH&order=created_at.desc&limit=20"
    candidates=convert(db.request("platform_leads",query=query))
    if discover and len(candidates)<2 and os.getenv("ENABLE_AUTONOMOUS_OUTREACH","false").lower()=="true":
        from core.hunter_discovery import HunterDiscoveryEngine
        HunterDiscoveryEngine(db=db).discover_and_stage_candidates(target_count=2-len(candidates))
        candidates=convert(db.request("platform_leads",query=query))
    return candidates

def main()->int:
    if os.getenv("ENABLE_AUTONOMOUS_OUTREACH","false").lower()!="true":
        print("SAFE_SKIP: ENABLE_AUTONOMOUS_OUTREACH is false; no outbound mail attempted."); return 0
    db=SupabaseREST(os.getenv("SUPABASE_URL",""),os.getenv("SUPABASE_SERVICE_ROLE_KEY",""))
    leads=load_candidates(db)
    result=dispatch_batch(leads,db=db)
    print(json.dumps(result,sort_keys=True)); return 0

if __name__=="__main__": raise SystemExit(main())
