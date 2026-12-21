"""Deterministic inbound reply closer with bounded pricing and signed deal locks."""
from __future__ import annotations
import hashlib,hmac,json,re,time,uuid,os
from typing import Any,Mapping
from core.pricing_engine import TIERS,quote
from core.discord_notifier import ROOM_APPROVAL,dispatch
from urllib.request import Request,urlopen

INTENTS=("INTERESTED","TECHNICAL_OBJECTION","PRICING_NEGOTIATION","OPT_OUT")
TIER_LABELS={"starter":"Custom Web Platform MVP","growth":"Full-Stack SaaS Platform","professional":"Autonomous AI Agent Suite","automation":"Enterprise Workflow Automation","enterprise":"Multi-Agent Autonomous Operations","custom":"Custom Enterprise Architecture"}

def classify_intent(message:str)->str:
    text=message.lower()
    if re.search(r"\b(stop|unsubscribe|remove me|do not contact|don't contact|opt.?out)\b",text): return "OPT_OUT"
    if re.search(r"\b(how do i pay|send invoice|payment method|crypto|bank details|ready to move forward|let's start|lets start|payment link|pay)\b",text): return "PAYMENT_INTENT_TRIGGER"
    if re.search(r"\b(price|pricing|budget|discount|cheaper|cost|quote|afford)\b",text): return "PRICING_NEGOTIATION"
    if re.search(r"\b(api|integration|security|technical|architecture|stack|latency|deployment|feature|how would)\b",text): return "TECHNICAL_OBJECTION"
    if re.search(r"\b(interested|let's talk|lets talk|book|meeting|proceed|sounds good|yes)\b",text): return "INTERESTED"
    return "TECHNICAL_OBJECTION"

def negotiate(tier_key:str,*,sprint:bool=False,discount_percent:float=0)->dict:
    if tier_key not in TIERS: raise ValueError("unknown tier")
    if not 0<=discount_percent<=10: raise ValueError("discount exceeds 10% cap")
    base=quote(tier_key,sprint=False)
    sprint_amount=quote(tier_key,sprint=True) if sprint else base
    amount=round(sprint_amount*(1-discount_percent/100),2)
    if amount<1000: raise ValueError("negotiated amount cannot fall below $1,000")
    return {"tier_key":tier_key,"tier_label":TIER_LABELS[tier_key],"base_amount_usd":base,"sprint_amount_usd":sprint_amount,"final_amount_usd":amount,"sprint":sprint,"discount_percent":discount_percent}

def create_approval_token(*,deal_id:str,company:str,tier:str,amount:float,secret:str,now:int|None=None)->tuple[str,int]:
    if len(secret.encode())<32: raise ValueError("DEAL_APPROVAL_HMAC_SECRET must be at least 32 bytes")
    expires=(now or int(time.time()))+48*3600
    payload={"deal_id":deal_id,"company":company,"tier":tier,"amount":amount,"exp":expires}
    body=__import__("base64").urlsafe_b64encode(json.dumps(payload,separators=(",",":"),sort_keys=True).encode()).decode().rstrip("=")
    signature=hmac.new(secret.encode(),body.encode("ascii"),hashlib.sha256).digest()
    token=body+"."+__import__("base64").urlsafe_b64encode(signature).decode().rstrip("=")
    return token,expires

def verify_approval_token(token:str,secret:str,*,now:int|None=None)->dict|None:
    try:
        body,sig=token.split(".")
        expected=hmac.new(secret.encode(),body.encode("ascii"),hashlib.sha256).digest()
        supplied=__import__("base64").urlsafe_b64decode(sig+"="*((4-len(sig)%4)%4))
        if not hmac.compare_digest(expected,supplied): return None
        payload=json.loads(__import__("base64").urlsafe_b64decode(body+"="*((4-len(body)%4)%4)))
        if payload["exp"]<=(now or int(time.time())): return None
        return payload
    except Exception: return None

def persist_deal(db:Any,*,lead:Mapping[str,Any],tier_key:str,sprint:bool=False,discount_percent:float=0,secret:str,public_url:str,discord_transport=None,send_discord:bool=False,now:int|None=None)->dict:
    pricing=negotiate(tier_key,sprint=sprint,discount_percent=discount_percent)
    deal_id=str(uuid.uuid4())
    token,expires=create_approval_token(deal_id=deal_id,company=str(lead["company"]),tier=pricing["tier_label"],amount=pricing["final_amount_usd"],secret=secret,now=now)
    token_hash=hashlib.sha256(token.encode()).hexdigest()
    record={"id":deal_id,"source_lead_id":lead.get("source_lead_id"),"company":str(lead["company"]),"client_email":str(lead["email"]).lower(),"tier_key":tier_key,"tier_label":pricing["tier_label"],"base_amount_usd":pricing["base_amount_usd"],"final_amount_usd":pricing["final_amount_usd"],"sprint":sprint,"discount_percent":discount_percent,"status":"DEAL_LOCKED","approval_token_hash":token_hash,"approval_expires_at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(expires))}
    if hasattr(db, "table"):
        db.table("closer_deals").insert(record).execute()
    else:
        db.request("closer_deals", method="POST", body=record)
    link=public_url.rstrip("/")+"/api/approve-deal?token="+token
    if discord_transport is None and send_discord:
        webhook=os.getenv("DISCORD_DEAL_WEBHOOK_URL","")
        if webhook:
            def discord_transport(payload):
                req=Request(webhook,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json","User-Agent":"UmmeHiba-Agency-Bot/1.0"},method="POST")
                with urlopen(req,timeout=10) as response: response.read()
    dispatch_result=dispatch(ROOM_APPROVAL,{"quote_usd":pricing["final_amount_usd"],"lead":record["company"],"scope":pricing["tier_label"],"approval_url":link},transport=discord_transport,send_live=send_discord)
    return {"deal_id":deal_id,"approval_url":link,"expires_at":record["approval_expires_at"],"pricing":pricing,"discord":dispatch_result.reason}

def handle_reply(message:str,*,provider_event_id:str,email:str,db:Any,suppression:Any)->dict:
    intent=classify_intent(message)
    digest=hashlib.sha256(message.encode()).hexdigest()
    if intent=="OPT_OUT":
        suppression.suppress_recipient(email)
        outcome="SUPPRESSED"
    else: outcome="ROUTED_TO_CLOSER"
    event={"provider_event_id":provider_event_id,"client_email":email.lower(),"intent":intent,"message_hash":digest,"outcome":outcome}
    if hasattr(db, "table"):
        db.table("closer_reply_events").insert(event).execute()
    else:
        db.request("closer_reply_events", method="POST", body=event)
    return {"intent":intent,"outcome":outcome}


def process_inbound_reply(message:str,*,provider_event_id:str,email:str,lead:Mapping[str,Any],db:Any,suppression:Any,
                          secret:str,public_url:str,queue_response=None,discord_transport=None,send_discord:bool=False,
                          now:int|None=None)->dict:
    """Run the deterministic closer decision after a trusted inbound adapter verifies its webhook."""
    result=handle_reply(message,provider_event_id=provider_event_id,email=email,db=db,suppression=suppression)
    if result["intent"]=="OPT_OUT":
        return {**result,"proposal":None,"deal":None}
    tier_key=str(lead.get("tier_key") or "professional")
    sprint=bool(re.search(r"\b(sprint|accelerated|rush|fast-track)\b",message,re.I))
    pricing=negotiate(tier_key,sprint=sprint,discount_percent=0)
    proposal={"company":str(lead.get("company") or "Prospective client"),"tier":pricing["tier_label"],
              "amount_usd":pricing["final_amount_usd"],"base_amount_usd":pricing["base_amount_usd"],
              "sprint":sprint,"intent":result["intent"]}
    if result["intent"]=="PAYMENT_INTENT_TRIGGER":
        token,expires=create_approval_token(deal_id=str(provider_event_id),company=proposal["company"],tier=proposal["tier"],amount=proposal["amount_usd"],secret=secret,now=now)
        action_url=public_url.rstrip("/")+"/api/approve-deal?token="+token
        alert={"content":"","embeds":[{"title":"RED — CLIENT PAYMENT INTENT","color":15158332,
          "fields":[{"name":"Client email","value":str(email)[:200]},
          {"name":"Agreed scope price","value":"$"+format(proposal["amount_usd"],",.2f")},
          {"name":"Scope","value":proposal["tier"]},{"name":"Action","value":action_url},
          {"name":"Status","value":"Payment discussion only — NOT payment confirmed"}]}]}
        if discord_transport is not None:
            discord_transport(alert)
        else:
            webhook=os.getenv("DISCORD_BOSS_WEBHOOK_URL","")
            if webhook and send_discord:
                req=Request(webhook,data=json.dumps(alert).encode(),headers={"Content-Type":"application/json"},method="POST")
                with urlopen(req,timeout=10) as response: response.read()
    queued=False
    if queue_response is not None:
        queue_response({"to":email,"subject":"Your Ummehiba project scope proposal",
                        "proposal":proposal,"reply_to_event_id":provider_event_id})
        queued=True
    deal=None
    if bool(lead.get("deal_lock")):
        deal=persist_deal(db,lead={**dict(lead),"email":email},tier_key=tier_key,sprint=sprint,
                          secret=secret,public_url=public_url,discord_transport=discord_transport,
                          send_discord=send_discord,now=now)
    return {**result,"proposal":proposal,"response_queued":queued,"deal":deal}
