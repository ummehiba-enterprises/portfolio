import hashlib
import pytest
from core.closer_engine import (classify_intent,negotiate,create_approval_token,verify_approval_token,
                                persist_deal,handle_reply)

class FakeDB:
    def __init__(self): self.tables={}
    def request(self,table,*,method="GET",query="",body=None,prefer="return=representation"):
        self.tables.setdefault(table,[]).append(body);return [body]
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
