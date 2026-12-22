"""Deterministic inbound reply closer with bounded pricing and signed deal locks."""
from __future__ import annotations
import hashlib,hmac,json,re,time,uuid,os
from typing import Any,Mapping
from core.pricing_engine import TIERS,quote
from core.email_normalizer import normalize_email
from core.discord_notifier import ROOM_APPROVAL,dispatch
from urllib.request import Request,urlopen

INTENTS=("INTERESTED","TECHNICAL_OBJECTION","PRICING_NEGOTIATION","OPT_OUT","PAYMENT_INTENT")
TIER_LABELS={"starter":"Custom Web Platform MVP","growth":"Full-Stack SaaS Platform","professional":"Autonomous AI Agent Suite","automation":"Enterprise Workflow Automation","enterprise":"Multi-Agent Autonomous Operations","custom":"Custom Enterprise Architecture"}

def classify_intent(message:str)->str:
    text=message.lower()
    if re.search(r"\b(stop|unsubscribe|remove me|do not contact|don't contact|opt.?out)\b",text): return "OPT_OUT"
    payment_phrases=("send invoice","how do i pay","payment method","bank details","crypto","usdt","payment link","ready to pay","where to transfer","invoice please","let's start and pay")
    if any(phrase in text for phrase in payment_phrases): return "PAYMENT_INTENT"
    if re.search(r"\b(price|pricing|budget|discount|cheaper|cost|quote|afford)\b",text): return "PRICING_NEGOTIATION"
    if re.search(r"\b(api|integration|security|technical|architecture|stack|latency|deployment|feature|how would)\b",text): return "TECHNICAL_OBJECTION"
    if re.search(r"\b(interested|let's talk|lets talk|book|meeting|proceed|sounds good|yes)\b",text): return "INTERESTED"
    return "TECHNICAL_OBJECTION"

def classify_reply_intent(reply_text:str)->str:
    return classify_intent(reply_text)

def build_payment_intent_discord_alert(deal_data:Mapping[str,Any],client_email:str,approval_url:str)->dict:
    tier=str(deal_data.get("tier") or "Custom Web Platform MVP")[:200]
    try: locked_price=max(1000,float(deal_data.get("locked_price",1000)))
    except (TypeError,ValueError): locked_price=1000
    return {"content":"","embeds":[{"title":"🚨 [HIGH-PRIORITY BOSS ALERT] Client Requesting Payment / Invoice",
      "description":"Client has engaged in payment discussions. Review deal scope and approve invoice dispatch.",
      "color":15158332,"fields":[
        {"name":"Client Email","value":str(client_email)[:200],"inline":True},
        {"name":"Scope Tier","value":tier,"inline":True},
        {"name":"Locked Price","value":f"${locked_price:,.0f}","inline":True},
        {"name":"Approval Link (48h Expiring)","value":f"[Click to Approve Deal & Invoice]({approval_url})","inline":False}
      ]}]}

def negotiate(tier_key:str,*,sprint:bool=False,discount_percent:float=0)->dict:
    if tier_key not in TIERS: raise ValueError("unknown tier")
    if not 0<=discount_percent<=10: raise ValueError("discount exceeds 10% cap")
    base=quote(tier_key,sprint=False)
    sprint_amount=quote(tier_key,sprint=True) if sprint else base
    amount=round(sprint_amount*(1-discount_percent/100),2)
    if amount<1000: raise ValueError("negotiated amount cannot fall below $1,000")
    return {"tier_key":tier_key,"tier_label":TIER_LABELS[tier_key],"base_amount_usd":base,"sprint_amount_usd":sprint_amount,"final_amount_usd":amount,"sprint":sprint,"discount_percent":discount_percent}

def create_approval_token(*,deal_id:str,company:str,tier:str,amount:float,secret:str,now:int|None=None)->tuple[str,int]:
    if not secret: raise ValueError("Missing HMAC signing secret - fail closed")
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

def generate_deal_approval_token(*,db:Any,lead:Mapping[str,Any],tier_key:str,secret:str,public_url:str,
                                sprint:bool=False,discount_percent:float=0,now:int|None=None)->dict:
    """Create a signed approval token and durably upsert its UUID-backed deal before alerting."""
    from datetime import datetime,timezone
    pricing=negotiate(tier_key,sprint=sprint,discount_percent=discount_percent)
    deal_id=str(uuid.uuid4())
    stamp=datetime.fromtimestamp(now or time.time(),tz=timezone.utc).isoformat()
    token,expires=create_approval_token(deal_id=deal_id,company=str(lead["company"]),
        tier=pricing["tier_label"],amount=pricing["final_amount_usd"],secret=secret,now=now)
    record={"id":deal_id,"source_lead_id":lead.get("source_lead_id") or lead.get("id") or lead.get("lead_id"),
        "lead_id":lead.get("id") or lead.get("lead_id") or lead.get("source_lead_id"),
        "recipient_hash":hashlib.sha256(str(lead["email"]).strip().lower().encode()).hexdigest(),
        "company":str(lead["company"]),"client_email":str(lead["email"]).strip().lower(),
        "tier_key":tier_key,"tier":pricing["tier_label"],"tier_label":pricing["tier_label"],
        "locked_price":max(1000.0,float(pricing["final_amount_usd"])),
        "base_amount_usd":pricing["base_amount_usd"],"final_amount_usd":pricing["final_amount_usd"],
        "sprint":sprint,"discount_percent":discount_percent,"status":"PAYMENT_DISCUSSED",
        "payment_intent_detected_at":stamp,"approval_token_hash":hashlib.sha256(token.encode()).hexdigest(),
        "approval_expires_at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(expires))}
    if hasattr(db,"table"):
        db.table("closer_deals").upsert(record,on_conflict="id").execute()
    else:
        db.request("closer_deals",method="POST",query="on_conflict=id",body=record,
                   prefer="resolution=merge-duplicates,return=representation")
    return {"deal_id":deal_id,"approval_url":public_url.rstrip("/")+"/api/approve-deal?token="+token,
            "expires_at":record["approval_expires_at"],"pricing":pricing,"record":record}

def persist_deal(db:Any,*,lead:Mapping[str,Any],tier_key:str,sprint:bool=False,discount_percent:float=0,secret:str,public_url:str,discord_transport=None,send_discord:bool=False,now:int|None=None)->dict:
    pricing=negotiate(tier_key,sprint=sprint,discount_percent=discount_percent)
    deal_id=str(uuid.uuid4())
    token,expires=create_approval_token(deal_id=deal_id,company=str(lead["company"]),tier=pricing["tier_label"],amount=pricing["final_amount_usd"],secret=secret,now=now)
    token_hash=hashlib.sha256(token.encode()).hexdigest()
    record={"id":deal_id,"source_lead_id":lead.get("source_lead_id") or lead.get("id") or lead.get("lead_id"),"lead_id":lead.get("id") or lead.get("lead_id") or lead.get("source_lead_id"),"recipient_hash":hashlib.sha256(str(lead["email"]).strip().lower().encode()).hexdigest(),"company":str(lead["company"]),"client_email":str(lead["email"]).lower(),"tier_key":tier_key,"tier_label":pricing["tier_label"],"base_amount_usd":pricing["base_amount_usd"],"final_amount_usd":pricing["final_amount_usd"],"sprint":sprint,"discount_percent":discount_percent,"status":"DEAL_LOCKED","approval_token_hash":token_hash,"approval_expires_at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(expires))}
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

def handle_reply(message:str,*,provider_event_id:str,email:str,db:Any,suppression:Any,lead_id:str|None=None,recipient_hash:str|None=None)->dict:
    intent=classify_intent(message)
    digest=hashlib.sha256(message.encode()).hexdigest()
    if intent=="OPT_OUT":
        normalized_email = normalize_email(email)
        suppression.suppress_recipient(normalized_email)
        suppression_record = {
            "canonical_email": normalized_email,
            "email_hash": hashlib.sha256(normalized_email.encode("utf-8")).hexdigest(),
            "reason": "STOP_REPLY",
            "source": "INBOUND_REPLY_STOP",
        }
        if hasattr(db, "table"):
            db.table("suppression_list").upsert(suppression_record, on_conflict="canonical_email").execute()
        else:
            db.request("suppression_list", method="POST", query="on_conflict=canonical_email",
                       body=suppression_record,
                       prefer="resolution=ignore-duplicates,return=representation")
        outcome="SUPPRESSED"
    elif intent=="PAYMENT_INTENT": outcome="PAYMENT_DISCUSSED"
    else: outcome="ROUTED_TO_CLOSER"
    event={"provider_event_id":provider_event_id,"client_email":email.lower(),"intent":intent,"message_hash":digest,"outcome":outcome}
    if intent=="PAYMENT_INTENT":
        from datetime import datetime,timezone
        stamp=datetime.now(timezone.utc).isoformat()
        patch={"status":"PAYMENT_DISCUSSED","payment_intent_detected_at":stamp,"updated_at":stamp}
        if hasattr(db,"table"):
            query=db.table("closer_deals").update(patch)
            if lead_id: query=query.eq("lead_id",lead_id)
            elif recipient_hash: query=query.eq("recipient_hash",recipient_hash)
            else: raise ValueError("PAYMENT_INTENT requires lead_id or recipient_hash for durable deal update")
            query.execute()
        else:
            if not lead_id and not recipient_hash: raise ValueError("PAYMENT_INTENT requires lead_id or recipient_hash for durable deal update")
            filters=("lead_id=eq."+str(lead_id)) if lead_id else "recipient_hash=eq."+recipient_hash
            db.request("closer_deals",method="PATCH",query=filters,body=patch)
    if hasattr(db, "table"):
        db.table("closer_reply_events").insert(event).execute()
    else:
        db.request("closer_reply_events", method="POST", body=event)
    return {"intent":intent,"outcome":outcome,"deal_status":"PAYMENT_DISCUSSED" if intent=="PAYMENT_INTENT" else None}


def process_inbound_reply(message:str,*,provider_event_id:str,email:str,lead:Mapping[str,Any],db:Any,suppression:Any,
                          secret:str,public_url:str,queue_response=None,discord_transport=None,send_discord:bool=False,
                          now:int|None=None)->dict:
    """Run the deterministic closer decision after a trusted inbound adapter verifies its webhook."""
    result=handle_reply(message,provider_event_id=provider_event_id,email=email,db=db,suppression=suppression,lead_id=str(lead.get("id") or lead.get("lead_id") or "") or None,recipient_hash=lead.get("recipient_hash"))
    if result["intent"]=="OPT_OUT":
        return {**result,"proposal":None,"deal":None}
    tier_key=str(lead.get("tier_key") or "professional")
    sprint=bool(re.search(r"\b(sprint|accelerated|rush|fast-track)\b",message,re.I))
    pricing=negotiate(tier_key,sprint=sprint,discount_percent=0)
    proposal={"company":str(lead.get("company") or "Prospective client"),"tier":pricing["tier_label"],
              "amount_usd":pricing["final_amount_usd"],"base_amount_usd":pricing["base_amount_usd"],
              "sprint":sprint,"intent":result["intent"]}
    deal=None
    if result["intent"]=="PAYMENT_INTENT":
        deal=generate_deal_approval_token(db=db,lead={**dict(lead),"email":email},
            tier_key=tier_key,secret=secret,public_url=public_url,sprint=sprint,now=now)
        alert=build_payment_intent_discord_alert(
            {"tier":pricing["tier_label"],"locked_price":deal["pricing"]["final_amount_usd"]},
            email,deal["approval_url"])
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
    if deal is None and bool(lead.get("deal_lock")):
        deal=persist_deal(db,lead={**dict(lead),"email":email},tier_key=tier_key,sprint=sprint,
                          secret=secret,public_url=public_url,discord_transport=discord_transport,
                          send_discord=send_discord,now=now)
    return {**result,"proposal":proposal,"response_queued":queued,"deal":deal}


def handle_inbound_reply(*args, **kwargs)->dict:
    """Compatibility entrypoint for verified inbound adapters; persists payment status via process_inbound_reply."""
    return process_inbound_reply(*args, **kwargs)
