"""Priority Closer queue dispatch contract tests."""
from core.outbound_dispatcher import consume_queued_replies, email_hash

class QueueDB:
    def __init__(self, queued=None, suppression=None, recent=None):
        self.queued=list(queued or []); self.suppression=suppression or []; self.recent=recent or []; self.patches=[]
    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table=="outbound_delivery_ledger":
            if method=="PATCH":
                self.patches.append((query,body)); return [body]
            if "status=eq.QUEUED" in query: return self.queued
            return self.recent
        if table=="suppression_list": return self.suppression
        raise AssertionError(table)

def env():
    return {"PUBLIC_SITE_URL":"https://example.test","UNSUBSCRIBE_HMAC_SECRET":"x"*40}

def row(i,email):
    return {"id":str(i),"recipient_email":email,"recipient_hash":email_hash(email),
            "subject":"Re: project scope","text":"Thanks for your reply","html":"<p>Thanks for your reply</p>",
            "metadata":{"intent":"INTERESTED"}}

def test_priority_reply_dispatch_and_queued_to_sent_transition():
    db=QueueDB([row(1,"buyer@example.com")]); calls=[]
    result=consume_queued_replies(db=db,env=env(),mailer=lambda candidate,headers,environment:(calls.append(candidate) or "provider-123"),sleep=lambda _:None)
    assert result["sent"]==1 and calls[0]["email"]=="buyer@example.com"
    assert result["message_ids"] == ["provider-123"]
    assert len(db.patches)==2
    assert db.patches[0][1]=={"status":"CLAIMED"}
    assert db.patches[1][1]["status"]=="SENT"
    assert db.patches[1][1]["provider_message_id"]=="provider-123"

def test_reply_budget_never_exceeds_two_and_leaves_remaining_for_cold_stage():
    db=QueueDB([row(1,"a@example.com"),row(2,"b@example.com"),row(3,"c@example.com")]); calls=[]
    result=consume_queued_replies(db=db,env=env(),mailer=lambda c,h,e:(calls.append(c) or "msg"),sleep=lambda _:None,budget=2)
    assert result["sent"]==2 and len(calls)==2 and len(db.patches)==4
    assert result["message_ids"] == ["msg", "msg"]

def test_suppression_filters_queued_reply():
    email="stop@example.com"; db=QueueDB([row(1,email)],[{"email_hash":email_hash(email)}]); calls=[]
    result=consume_queued_replies(db=db,env=env(),mailer=lambda *args:(calls.append(args) or "msg"))
    assert result["sent"]==0 and "QUEUED_REPLY_SUPPRESSED" in result["errors"] and not calls
    assert db.patches[0][1]["status"]=="SUPPRESSED"

def test_missing_dispatch_content_fails_closed_and_keeps_queue():
    db=QueueDB([{"id":"x","recipient_hash":email_hash("a@example.com"),"recipient_email":"a@example.com"}]); calls=[]
    result=consume_queued_replies(db=db,env=env(),mailer=lambda *args:(calls.append(args) or "msg"))
    assert result["sent"]==0 and "QUEUED_REPLY_MISSING_REQUIRED_FIELDS" in result["errors"] and not calls
    assert not db.patches


def test_queued_reply_resend_403_falls_back_to_configured_smtp(monkeypatch):
    import core.outbound_dispatcher as dispatcher
    from core.outbound_dispatcher import DispatchError

    db=QueueDB([row(7,"buyer@example.com")])
    calls=[]
    def blocked_resend(*args):
        raise DispatchError("error code: 1010", http_status=403)
    def smtp_send(*args):
        calls.append("smtp")
        return "smtp:queued-test"
    monkeypatch.setattr(dispatcher, "_send_resend", blocked_resend)
    monkeypatch.setattr(dispatcher, "_send_smtp", smtp_send)
    settings={**env(),"RESEND_API_KEY":"re_test","SMTP_HOST":"smtp.example.test",
        "SMTP_PORT":"465","SMTP_USER":"contact@ummehiba.agency",
        "SMTP_PASSWORD":"test-password","SMTP_FROM_EMAIL":"contact@ummehiba.agency"}
    result=consume_queued_replies(db=db,env=settings,sleep=lambda _:None)
    assert result["sent"]==1
    assert calls==["smtp"]
    assert len(db.patches)==2  # claim + final SENT update; fallback provider is recorded in final update
    assert db.patches[1][1]["status"]=="SENT"
    assert db.patches[1][1]["provider"]=="smtp"
    assert db.patches[1][1]["provider_message_id"]=="smtp:queued-test"
