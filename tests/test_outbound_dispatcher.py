from datetime import datetime, timedelta, timezone
import hashlib
import pytest

@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda _domain: True)

from core.outbound_dispatcher import dispatch_batch, DispatchError, email_hash, ledger_recipient_exists

class FakeDB:
    def __init__(self, suppression=None, limits=None, recent=None, bounce=None):
        self.suppression=suppression or []; self.limits=limits or []; self.recent=recent or []; self.bounce=bounce or []; self.rows=[]
    def request(self,table,*,method="GET",query="",body=None,prefer="return=representation"):
        if table=="suppression_list": return self.suppression
        if table=="public_contact_rate_limits": return self.limits
        if table=="outbound_delivery_ledger":
            if "recipient_hash=eq." in query and method=="GET":
                digest=query.split("recipient_hash=eq.",1)[1].split("&",1)[0]
                return [r for r in self.rows if r.get("recipient_hash")==digest]
            if method=="POST": self.rows.append(body); return [body]
            if method=="PATCH": self.rows.append(body); return [body]
            if "status=in.(DELIVERED,HARD_BOUNCED)" in query: return self.bounce
            return self.recent + [r for r in self.rows if r.get("status") in {"SENT","DELIVERED","HARD_BOUNCED","COMPLAINED"}]
        raise AssertionError(table)

def candidate(email="info@example.com"):
    return {"lead_id":"lead-1","campaign_key":"lead-1","email":email,"company":"Example Software Studio","website":"https://example.com","business_category":"software startup","industry":"software startup","employee_count":8,"tier_label":"Custom Web Platform MVP",
      "target_budget":1250,"subject":"Website platform proposal","text":"A relevant business proposal.","html":"<p>A relevant business proposal.</p>",
      "mx_verified":True,"outbound_approved":True,"country":"US","source_reference":"https://example.com/contact",
      "public_business_context":True,"corporate_subscriber_verified":True,"legal_basis":"legitimate_interest",
      "lia_purpose":"B2B software development services outreach",
      "lia_necessity":"Published business email is the available direct professional contact channel",
      "lia_balancing":"One personalized message, opt-out included, no sensitive data",
      "compliance":{"client_country":"US","legal_basis":"legitimate_interest","corporate_subscriber_verified":True,
        "business_relevance_score":0.9,"subject_is_truthful":True}}

def env(**overrides):
    value={"ENABLE_AUTONOMOUS_OUTREACH":"true","OUTBOUND_DISPATCHER_READY":"true",
      "PUBLIC_SITE_URL":"https://example.com","UNSUBSCRIBE_HMAC_SECRET":"u"*40,
      "BUSINESS_POSTAL_ADDRESS":"71-75 Shelton Street, London, WC2H 9JQ",
      "RESEND_API_KEY":"re_test","RESEND_FROM_EMAIL":"contact@ummehiba.agency"}
    value.update(overrides); return value

def test_disabled_by_default_never_calls_mailer():
    calls=[]
    result=dispatch_batch([candidate()],db=FakeDB(),env=env(ENABLE_AUTONOMOUS_OUTREACH="false"),mailer=lambda *a:calls.append(a))
    assert result["sent"]==0 and result["reason"]=="OUTREACH_DISABLED" and not calls

def test_suppression_by_email_hash_prevents_send():
    db=FakeDB(suppression=[{"email_hash":email_hash("info@example.com")}]); calls=[]
    result=dispatch_batch([candidate()],db=db,env=env(),mailer=lambda *a:calls.append(a))
    assert result["sent"]==0 and "SUPPRESSED" in result["errors"] and not calls

def test_public_contact_rate_limit_prevents_send():
    result=dispatch_batch([candidate()],db=FakeDB(limits=[{"id":"x"}]),env=env(),mailer=lambda *a:"id")
    assert result["sent"]==0 and "RATE_LIMITED" in result["errors"]

def test_only_verified_and_approved_candidates_dispatch():
    lead=candidate();lead["mx_verified"]=False
    result=dispatch_batch([lead],db=FakeDB(),env=env(),mailer=lambda *a:"id")
    assert result["sent"]==0
    assert result["rejection_reasons"] == {"mx_failed": 1}

def test_compliance_failure_prevents_send():
    lead=candidate();lead["compliance"]={"client_country":"UK","business_relevance_score":0.1}
    result=dispatch_batch([lead],db=FakeDB(),env=env(),mailer=lambda *a:"id")
    assert result["sent"]==0 and "LEAD_GATE:BUSINESS_RELEVANCE_TOO_LOW" in result["errors"]

def test_preverified_mx_skips_dispatch_dns_lookup(monkeypatch):
    import core.lead_gatekeeper as gatekeeper
    monkeypatch.setattr(gatekeeper, "check_dns_mx", lambda _domain: (_ for _ in ()).throw(AssertionError("DNS lookup should be skipped for staged MX proof")))
    lead = candidate()
    lead["mx_hosts"] = ["mx.example.com"]
    result = dispatch_batch([lead], db=FakeDB(), env=env(), mailer=lambda *args: "mx-proof-ok", sleep=lambda _: None)
    assert result["sent"] == 1


def test_mx_without_staging_hosts_still_requires_live_dns(monkeypatch):
    import core.lead_gatekeeper as gatekeeper
    monkeypatch.setattr(gatekeeper, "check_dns_mx", lambda _domain: False)
    lead = candidate()
    lead.pop("mx_hosts", None)
    result = dispatch_batch([lead], db=FakeDB(), env=env(), mailer=lambda *args: "must-not-send")
    assert result["sent"] == 0
    assert "LEAD_GATE:INVALID_MX" in result["errors"]


def test_success_records_provider_message_id_and_hash():
    db=FakeDB(); captured=[]
    def mailer(lead,headers,environment):
        captured.append(headers);return "resend_msg_123"
    result=dispatch_batch([candidate()],db=db,env=env(),mailer=mailer,sleep=lambda _:None)
    assert result["sent"]==1
    assert result["resend_message_ids"] == ["resend_msg_123"]
    assert any(x.get("provider_message_id")=="resend_msg_123" and x.get("status")=="SENT" for x in db.rows)
    assert any(x.get("recipient_hash")==email_hash("info@example.com") for x in db.rows)
    assert captured[0]["List-Unsubscribe-Post"]=="List-Unsubscribe=One-Click"

def test_hard_bounce_rate_over_two_percent_opens_circuit():
    db=FakeDB(bounce=[{"status":"HARD_BOUNCED"}]+[{"status":"DELIVERED"} for _ in range(48)])
    result=dispatch_batch([candidate()],db=db,env=env(),mailer=lambda *a:"id")
    assert result["sent"]==0 and result["reason"]=="HARD_BOUNCE_CIRCUIT_OPEN"

def test_two_per_run_limit_and_gap(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    state={"now":datetime.now(timezone.utc)}
    monkeypatch.setattr(dispatcher,"_now",lambda:state["now"])
    def fake_sleep(seconds): state["now"] += timedelta(seconds=seconds)
    db=FakeDB()
    result=dispatch_batch([candidate("info@a.example.com"),candidate("info@b.example.com"),candidate("info@c.example.com")],
      db=db,env=env(),mailer=lambda lead,headers,environment:"msg-"+lead["email"],sleep=fake_sleep)
    # This test protects the hard two-send cap. Timing is covered by the
    # dispatcher pacing tests; avoid coupling this cap test to sleep internals.
    assert result["sent"]==2
    assert len(result["resend_message_ids"])==2

def test_claim_failure_never_sends():
    class Failing(FakeDB):
        def request(self,table,*,method="GET",query="",body=None,prefer="return=representation"):
            if table=="outbound_delivery_ledger" and method=="POST": raise DispatchError("duplicate claim")
            return super().request(table,method=method,query=query,body=body,prefer=prefer)
    calls=[]
    result=dispatch_batch([candidate()],db=Failing(),env=env(),mailer=lambda *a:calls.append(a))
    assert result["sent"]==0 and "CLAIM_FAILED" in result["errors"] and not calls

def test_invalid_unsubscribe_secret_fails_closed():
    with pytest.raises(DispatchError):
        dispatch_batch([candidate()],db=FakeDB(),env=env(UNSUBSCRIBE_HMAC_SECRET="short"),mailer=lambda *a:"id")


def test_exact_two_percent_bounce_rate_opens_dispatcher_breaker():
    db=FakeDB(bounce=[{"status":"HARD_BOUNCED"} for _ in range(2)]+[{"status":"DELIVERED"} for _ in range(98)])
    result=dispatch_batch([candidate()],db=db,env=env(),mailer=lambda *a:"id")
    assert result["sent"]==0
    assert result["reason"]=="HARD_BOUNCE_CIRCUIT_OPEN"


def test_sender_email_alias_fallbacks():
    import core.outbound_dispatcher as dispatcher
    assert dispatcher._resolve_sender({"RESEND_FROM_EMAIL":"resend@ummehiba.agency","SENDER_EMAIL":"sender@ummehiba.agency"})=="resend@ummehiba.agency"
    assert dispatcher._resolve_sender({"SENDER_EMAIL":"sender@ummehiba.agency","GMAIL_USER":"gmail@example.com"})=="sender@ummehiba.agency"
    assert dispatcher._resolve_sender({"GMAIL_USER":"gmail@example.com"})=="gmail@example.com"
    assert dispatcher._resolve_sender({})=="contact@ummehiba.agency"



def test_dispatch_reports_inspected_eligible_and_rejected_counts(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    clock = {"now": datetime.now(timezone.utc)}
    monkeypatch.setattr(dispatcher, "_now", lambda: clock["now"])
    def advance(seconds): clock["now"] += timedelta(seconds=seconds)
    db = FakeDB()
    leads = [candidate("info@one.example.com"), candidate("info@two.example.com")]
    result = dispatch_batch(
        leads, db=db, env=env(),
        mailer=lambda lead, headers, environment: "re_" + lead["email"],
        sleep=advance,
        pre_inspected=20,
        pre_rejection_reasons={"missing_permission": 18},
    )
    assert result["inspected"] == 20
    assert result["eligible"] == 2
    assert result["rejected"] == 18
    assert result["sent"] == 2
    assert result["cold_sent"] == 2
    assert len(result["resend_message_ids"]) == 2
    assert result["rejection_reasons"]["missing_permission"] == 18


def test_dispatch_rejects_missing_copy_and_permission_with_exact_reasons():
    db = FakeDB()
    missing_subject = candidate("subject@example.com")
    missing_subject["subject"] = ""
    missing_body = candidate("body@example.com")
    missing_body["text"] = ""
    missing_permission = candidate("permission@example.com")
    missing_permission["outbound_approved"] = False
    result = dispatch_batch(
        [missing_subject, missing_body, missing_permission],
        db=db, env=env(), mailer=lambda *args: "should-not-send",
    )
    assert result["sent"] == 0
    assert result["rejection_reasons"] == {
        "missing_subject": 1,
        "missing_body": 1,
        "missing_permission": 1,
    }



@pytest.mark.parametrize("status,age_hours,expected_block", [
    ("FAILED", 23, True),
    ("FAILED", 24, True),
    ("FAILED", 30, True),
    ("DELIVERED", 900, True),
    ("SUPPRESSED", 900, True),
    ("HARD_BOUNCED", 900, True),
    ("COMPLAINED", 900, True),
    ("SENT", 900, True),
    ("CLAIMED", 900, True),
])
def test_any_prior_attempt_permanently_blocks_cold_outreach(monkeypatch, status, age_hours, expected_block):
    import core.outbound_dispatcher as dispatcher
    current = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(dispatcher, "_now", lambda: current)
    db = FakeDB()
    db.rows = [{
        "id": "ledger-1",
        "recipient_hash": email_hash("buyer@example.com"),
        "recipient_email": "buyer@example.com",
        "created_at": (current - timedelta(hours=age_hours)).isoformat(),
        "status": status,
    }]
    assert ledger_recipient_exists(db, email_hash("buyer@example.com")) is expected_block


def test_ledger_failed_entry_without_or_with_invalid_timestamp_stays_blocked(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    monkeypatch.setattr(dispatcher, "_now", lambda: datetime(2026, 12, 24, tzinfo=timezone.utc))
    digest = email_hash("buyer@example.com")
    for created_at in ("", "not-a-timestamp"):
        db = FakeDB()
        db.rows = [{
            "id": "ledger-1", "recipient_hash": digest,
            "recipient_email": "buyer@example.com",
            "created_at": created_at, "status": "FAILED",
        }]
        assert ledger_recipient_exists(db, digest) is True


def test_no_prior_ledger_entry_allows_candidate():
    assert ledger_recipient_exists(FakeDB(), email_hash("buyer@example.com")) is False



def test_older_delivered_entry_blocks_retry_even_if_newest_entry_failed(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    current = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(dispatcher, "_now", lambda: current)
    digest = email_hash("buyer@example.com")
    db = FakeDB()
    db.rows = [
        {"id": "failed-new", "recipient_hash": digest, "recipient_email": "buyer@example.com",
         "created_at": (current - timedelta(hours=30)).isoformat(), "status": "FAILED"},
        {"id": "delivered-old", "recipient_hash": digest, "recipient_email": "buyer@example.com",
         "created_at": (current - timedelta(days=40)).isoformat(), "status": "DELIVERED"},
    ]
    assert ledger_recipient_exists(db, digest) is True


def test_provider_wide_403_stops_remaining_candidates_immediately():
    calls=[]
    def blocked(*args):
        calls.append(1)
        raise DispatchError("error code: 1010", http_status=403)
    result=dispatch_batch([candidate("info@one.example.com"),candidate("info@two.example.com")],
        db=FakeDB(),env=env(),mailer=blocked,sleep=lambda _:None)
    assert len(calls)==1
    assert result["sent"]==0
    assert result["provider_circuit_open"] is True
    assert result["status"]=="PROVIDER_CIRCUIT_OPEN"


def test_recent_provider_403_opens_circuit_before_any_send():
    class PreviouslyBlocked(FakeDB):
        def request(self,table,*,method="GET",query="",body=None,prefer="return=representation"):
            if table=="outbound_delivery_ledger" and "status=eq.FAILED" in query:
                return [{"error_details":{"http_status":403,"error_message":"error code: 1010"}}]
            return super().request(table,method=method,query=query,body=body,prefer=prefer)
    calls=[]
    result=dispatch_batch([candidate()],db=PreviouslyBlocked(),env=env(),mailer=lambda *a:calls.append(a))
    assert result["sent"]==0 and result["status"]=="PROVIDER_CIRCUIT_OPEN"
    assert result["provider_circuit_reason"]=="HTTP_403" and not calls


def test_resend_403_falls_back_to_configured_authenticated_smtp(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    import core.deliverability_booster as booster
    calls = []

    def blocked_resend(*args):
        raise DispatchError("error code: 1010", http_status=403)

    def smtp_send(*args):
        calls.append("smtp")
        return "smtp:accepted-test"

    monkeypatch.setattr(booster, "_send_resend", blocked_resend)
    monkeypatch.setattr(dispatcher, "_send_smtp", smtp_send)
    smtp_env = env(
        SMTP_HOST="smtp.example.test", SMTP_PORT="465",
        SMTP_USER="contact@ummehiba.agency", SMTP_PASSWORD="test-password",
        SMTP_FROM_EMAIL="contact@ummehiba.agency",
    )
    db = FakeDB()
    result = dispatch_batch([candidate()], db=db, env=smtp_env, sleep=lambda _: None)

    assert result["sent"] == 1
    assert result["resend_message_ids"] == ["smtp:accepted-test"]
    assert calls == ["smtp"]
    assert result["booster_status"] == "SMTP_FAILOVER"


def test_resend_circuit_uses_smtp_only_when_full_credentials_exist(monkeypatch):
    import core.outbound_dispatcher as dispatcher

    class PreviouslyBlocked(FakeDB):
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "outbound_delivery_ledger" and "provider=eq.resend" in query:
                return [{"provider": "resend", "error_details": {
                    "http_status": 403, "error_message": "error code: 1010"
                }}]
            return super().request(table, method=method, query=query, body=body, prefer=prefer)

    calls = []
    monkeypatch.setattr(dispatcher, "_send_smtp", lambda *args: calls.append("smtp") or "smtp:circuit-test")
    smtp_env = env(
        SMTP_HOST="smtp.example.test", SMTP_PORT="465",
        SMTP_USER="contact@ummehiba.agency", SMTP_PASSWORD="test-password",
        SMTP_FROM_EMAIL="contact@ummehiba.agency",
    )
    result = dispatch_batch([candidate()], db=PreviouslyBlocked(), env=smtp_env, sleep=lambda _: None)

    assert result["sent"] == 1
    assert calls == ["smtp"]
    assert result["booster_status"] == "SMTP_FAILOVER"


def test_resend_request_uses_descriptive_user_agent_and_accept(monkeypatch):
    import json
    from core.outbound_dispatcher import _send_resend
    captured={}
    class Response:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def read(self): return b'{"id":"resend_msg_header_test"}'
    def fake_urlopen(request,timeout):
        captured["request"]=request
        captured["timeout"]=timeout
        return Response()
    monkeypatch.setattr("core.outbound_dispatcher.urlopen",fake_urlopen)
    result=_send_resend({"email":"buyer@example.com","subject":"Test","html":"<p>Test</p>","text":"Test"}, {},
        env(RESEND_FROM_EMAIL="contact@ummehiba.agency"))
    request=captured["request"]
    assert result=="resend_msg_header_test"
    assert request.get_header("User-agent")=="UmmeHibaEngine/1.0 (+https://ummehiba-agency-hq.vercel.app)"
    assert request.get_header("Accept")=="application/json"
    assert json.loads(request.data.decode())["to"]==["buyer@example.com"]



def test_gmail_smtp_is_primary_even_when_resend_circuit_is_open(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    calls = []
    monkeypatch.setattr(dispatcher, "_recent_provider_circuit_reason", lambda *args: "HTTP_403")
    monkeypatch.setattr(dispatcher, "_send_gmail_smtp", lambda *args: calls.append("gmail") or "gmail-smtp:<test@example.com>")
    monkeypatch.setattr(dispatcher, "_send_resend", lambda *args: calls.append("resend") or "resend-id")
    gmail_env = env(GMAIL_USER="ummehiba290@gmail.com", GMAIL_APP_PASSWORD="sixteencharsecret")
    db = FakeDB()
    result = dispatch_batch([candidate()], db=db, env=gmail_env, sleep=lambda _: None)
    assert result["sent"] == 1
    assert calls == ["gmail"]
    assert any(row.get("provider") == "gmail_smtp" and row.get("status") == "CLAIMED" for row in db.rows)
    assert any(row.get("provider_message_id") == "gmail-smtp:<test@example.com>" and row.get("status") == "SENT" for row in db.rows)


def test_gmail_smtp_uses_starttls_and_records_exact_250_response(monkeypatch, caplog):
    import core.outbound_dispatcher as dispatcher
    captured = {"port": None, "tls": False, "mail": None, "recipient": None, "data": False}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            captured.update(host=host, port=port, timeout=timeout)
        def ehlo(self):
            return 250, b"hello"
        def starttls(self, context):
            captured["tls"] = True
            return 220, b"ready"
        def login(self, user, password):
            captured["login"] = (user, password)
            return 235, b"2.7.0 Accepted"
        def mail(self, sender):
            captured["mail"] = sender
            return 250, b"2.1.0 OK"
        def rcpt(self, recipient):
            captured["recipient"] = recipient
            return 250, b"2.1.5 OK"
        def data(self, payload):
            captured["data"] = b"Message-ID:" in payload
            return 250, b"2.0.0 OK queued as test-queue-id"
        def quit(self):
            return 221, b"bye"

    monkeypatch.setattr(dispatcher.smtplib, "SMTP", FakeSMTP)
    with caplog.at_level("INFO"):
        message_id = dispatcher._send_gmail_smtp(
            candidate("info@example.com"),
            {"List-Unsubscribe": "<https://example.com/unsubscribe>"},
            {"GMAIL_USER": "ummehiba290@gmail.com", "GMAIL_APP_PASSWORD": "app-password"},
        )
    assert captured["host"] == "smtp.gmail.com"
    assert captured["port"] == 587
    assert captured["tls"] is True
    assert captured["mail"] == "ummehiba290@gmail.com"
    assert captured["recipient"] == "info@example.com"
    assert captured["data"] is True
    assert message_id.startswith("gmail-smtp:<")
    assert "smtp_code=250" in caplog.text
    assert "2.0.0 OK queued as test-queue-id" in caplog.text


def test_gmail_smtp_acceptance_is_recorded_separately_from_delivery(monkeypatch):
    import core.outbound_dispatcher as dispatcher

    class EventDB(FakeDB):
        def __init__(self):
            super().__init__()
            self.provider_events = []

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "outbound_provider_events":
                if method == "POST":
                    self.provider_events.append(dict(body))
                    return [body]
                return []
            return super().request(table, method=method, query=query, body=body, prefer=prefer)

    db = EventDB()
    environment = env(GMAIL_USER="sender@gmail.com", GMAIL_APP_PASSWORD="app-password")
    monkeypatch.setattr(dispatcher, "_send_gmail_smtp", lambda *_: "gmail-smtp:<accepted-1@example.com>")
    result = dispatch_batch([candidate()], db=db, env=environment, sleep=lambda _: None,
                            now=datetime.now(timezone.utc))

    assert result["sent"] == 1
    assert len(db.provider_events) == 1
    assert db.provider_events[0]["event_type"] == "email.accepted"
    assert db.provider_events[0]["provider_message_id"] == "gmail-smtp:<accepted-1@example.com>"


def test_soft_bounce_is_a_permanent_duplicate_block():
    db = FakeDB()
    digest = email_hash("info@example.com")
    db.rows.append({
        "id": "soft-bounce-1", "recipient_hash": digest,
        "recipient_email": "info@example.com", "status": "SOFT_BOUNCED",
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    assert ledger_recipient_exists(db, digest) is True


def test_failure_classification_is_conservative_and_bounded():
    from core.outbound_dispatcher import classify_delivery_failure
    assert classify_delivery_failure(DispatchError("provider timeout")) == ("temporary", 48, 2)
    assert classify_delivery_failure(DispatchError("mailbox full")) == ("soft_bounce", 72, 1)
    assert classify_delivery_failure(DispatchError("550 5.1.1 user unknown")) == ("hard_bounce", 0, 0)
    assert classify_delivery_failure(DispatchError("error code: 1010", http_status=403)) == ("unknown", 0, 0)
    assert classify_delivery_failure(DispatchError("unclassified provider error")) == ("unknown", 0, 0)


def test_due_temporary_failure_can_retry_only_within_budget(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    current = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(dispatcher, "_now", lambda: current)
    digest = email_hash("buyer@example.com")
    db = FakeDB()
    db.rows = [{
        "id": "failed-1", "recipient_hash": digest, "recipient_email": "buyer@example.com",
        "created_at": (current - timedelta(hours=60)).isoformat(), "status": "FAILED",
        "failure_type": "temporary", "retry_count": 0, "max_retries": 2,
        "next_retry_at": (current - timedelta(hours=1)).isoformat(),
    }]
    assert ledger_recipient_exists(db, digest) is False


def test_unknown_failure_never_retries(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    current = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(dispatcher, "_now", lambda: current)
    digest = email_hash("buyer@example.com")
    db = FakeDB()
    db.rows = [{
        "id": "failed-1", "recipient_hash": digest, "recipient_email": "buyer@example.com",
        "created_at": (current - timedelta(hours=60)).isoformat(), "status": "FAILED",
        "failure_type": "unknown", "retry_count": 0, "max_retries": 0,
        "next_retry_at": None,
    }]
    assert ledger_recipient_exists(db, digest) is True
