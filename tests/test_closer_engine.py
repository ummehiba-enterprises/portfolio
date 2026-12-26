import hashlib
import pytest
from core.closer_engine import (classify_intent,negotiate,create_approval_token,verify_approval_token,
                                persist_deal,handle_reply,process_inbound_reply)

class FakeDB:
    def __init__(self): self.tables={}
    def request(self,table,*,method="GET",query="",body=None,prefer="return=representation"):
        rows=self.tables.setdefault(table,[])
        if method=="PATCH": return rows
        if method=="POST": rows.append(body);return [body]
        return rows
class FakeSuppression:
    def __init__(self): self.values=[]
    def suppress_recipient(self,email): self.values.append(email)

def test_classifies_all_four_intents():
    assert classify_intent("Please stop emailing me")=="OPT_OUT"
    assert classify_intent("Can you reduce the price?")=="PRICING_NEGOTIATION"
    assert classify_intent("How will the API integration work?")=="TECHNICAL_OBJECTION"
    assert classify_intent("I'm interested, let's proceed")=="INTERESTED"

def test_six_standard_tier_labels_and_minimums():
    assert negotiate("starter")["tier_label"]=="Custom Web Platform MVP"
    assert negotiate("custom")["tier_label"]=="Custom Enterprise Architecture"
    assert negotiate("starter",discount_percent=0)["final_amount_usd"]==1000

def test_sprint_multiplier_is_1_25():
    assert negotiate("growth",sprint=True)["final_amount_usd"]==2500

def test_discount_cannot_exceed_ten_percent():
    with pytest.raises(ValueError): negotiate("growth",discount_percent=10.01)

def test_final_price_cannot_go_below_one_thousand():
    with pytest.raises(ValueError): negotiate("starter",discount_percent=10.0)

def test_approval_token_expires_in_48_hours_and_is_signed():
    token,exp=create_approval_token(deal_id="d1",company="Acme",tier="Custom Web Platform MVP",amount=1000,secret="s"*40,now=1000)
    assert exp==1000+48*3600
    assert verify_approval_token(token,"s"*40,now=1001)["deal_id"]=="d1"
    assert verify_approval_token(token,"wrong-secret"*4,now=1001) is None
    assert verify_approval_token(token,"s"*40,now=exp) is None

def test_persist_deal_writes_hash_not_raw_token_and_builds_link():
    db=FakeDB()
    result=persist_deal(db,lead={"company":"Acme","email":"buyer@example.com"},tier_key="starter",secret="s"*40,public_url="https://example.com")
    row=db.tables["closer_deals"][0]
    assert row["approval_token_hash"]==hashlib.sha256(result["approval_url"].split("token=")[1].encode()).hexdigest()
    assert result["approval_url"].startswith("https://example.com/api/approve-deal?token=")
    assert result["discord"]=="disabled: dry-run only"

def test_stop_reply_persists_suppression_and_event():
    db=FakeDB();suppression=FakeSuppression()
    result=handle_reply("STOP",provider_event_id="evt-1",email="buyer@example.com",db=db,suppression=suppression)
    assert result["intent"]=="OPT_OUT" and suppression.values==["buyer@example.com"]
    assert db.tables["suppression_list"][0]["canonical_email"]=="buyer@example.com"
    assert db.tables["suppression_list"][0]["reason"]=="STOP_REPLY"
    assert db.tables["closer_reply_events"][0]["provider_event_id"]=="evt-1"

def test_interested_reply_routes_to_closer_without_suppression():
    db=FakeDB();suppression=FakeSuppression()
    result=handle_reply("Interested, let's book a call",provider_event_id="evt-2",email="buyer@example.com",db=db,suppression=suppression)
    assert result["intent"]=="INTERESTED" and not suppression.values


def test_normal_reply_never_creates_approval_even_with_legacy_deal_lock_flag():
    db=FakeDB(); suppression=FakeSuppression(); queued=[]; alerts=[]
    lead={"id":"lead-1","company":"Acme","email":"info@acme.example","tier_key":"professional","deal_lock":True}
    result=process_inbound_reply(
        "Interested. Please send the project scope.",
        provider_event_id="evt-normal-1", email=lead["email"], lead=lead, db=db,
        suppression=suppression, secret="s"*40, public_url="https://example.com",
        queue_response=queued.append, discord_transport=alerts.append, now=1000,
    )
    assert result["intent"]=="INTERESTED"
    assert result["deal"] is None
    assert db.tables.get("closer_deals",[]) == []
    assert queued and alerts == []


def test_payment_intent_is_the_only_event_that_creates_48h_approval_and_alert():
    db=FakeDB(); suppression=FakeSuppression(); queued=[]; alerts=[]
    lead={"id":"lead-2","company":"Acme","email":"info@acme.example","tier_key":"professional","deal_lock":False}
    result=process_inbound_reply(
        "We accept the proposal and are ready to pay the invoice.",
        provider_event_id="evt-payment-1", email=lead["email"], lead=lead, db=db,
        suppression=suppression, secret="s"*40, public_url="https://example.com",
        queue_response=queued.append, discord_transport=alerts.append, now=1000,
    )
    assert result["intent"]=="PAYMENT_INTENT"
    assert result["deal"]["record"]["status"]=="PAYMENT_DISCUSSED"
    assert result["deal"]["expires_at"]
    assert result["deal"]["approval_url"].startswith("https://example.com/api/approve-deal?token=")
    assert len(alerts)==1
    assert alerts[0]["embeds"][0]["color"] == 15158332
    assert "HIGH-PRIORITY BOSS ALERT" in alerts[0]["embeds"][0]["title"]
    assert queued
