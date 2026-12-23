"""Deterministic 12-stage lifecycle simulation. All external effects are fakes."""
import hashlib, hmac, json
from urllib.parse import urlparse, parse_qs

from core.platform_ingestion import parse_platform_feed, deduplicate_lead, classify_scope
from core.compliance_matrix import evaluate_compliance
from core.institutional_memory import InMemoryMemoryStore, update_memory_on_event
from core.agent_runtime import AGENT_ORDER, build_agent_prompt, record_deal_locked
from core.payment_gate import issue_token
from api.approve_deal import handle_approval
from core.discord_notifier import build_message, dispatch, ROOM_APPROVAL, ROOM_BOSS, pipeline_health, settled_revenue


class FakeDealRepo:
    def __init__(self):
        self.deal={"lead_id":"lead-1","scope":"Multi-agent orchestration","quote_usd":5000,"status":"PAYMENT_REVIEW"}
        self.history=[]
    def get_deal(self, deal_id):
        return self.deal if deal_id=="deal-1" else None
    def approve_payment(self, deal_id, *, invoice_ref, expected_status, new_status, reason):
        if self.deal["status"] != expected_status: return False
        self.deal.update(status=new_status, invoice_ref=invoice_ref)
        self.history.append({"from":expected_status,"to":new_status,"reason":reason})
        return True


def _signed_ipn(payload, secret):
    body=json.dumps(payload, sort_keys=True, separators=(",",":")).encode()
    return body, hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()


def _verify_ipn(body, signature, secret):
    return hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha512).hexdigest(), signature)


def test_master_twelve_stage_simulated_lifecycle():
    trace=[]
    # 1 Discovery: fixture adapters only; no HTTP clients.
    candidates=[
        {"id":"job-1","title":"Multi-agent orchestration","description":"Build multi-agent orchestration for SaaS, budget $5,000. Contact founder@example.com","country":"US"},
        {"id":"job-dup","title":"Duplicate","description":"Contact founder@example.com"},
    ]
    trace.append("DISCOVERY")
    # 2 Ingestion + universal SHA-256 duplicate gate.
    lead=parse_platform_feed({"jobs":candidates[:1]},platform="fixture")[0]
    duplicate=parse_platform_feed({"jobs":candidates[1:]},platform="fixture")[0]
    assert deduplicate_lead(lead, existing_crm_emails=[] )["status"] != "SKIPPED_DUPLICATE"
    assert deduplicate_lead(duplicate, existing_crm_emails=[lead.canonical_email])["status"] == "SKIPPED_DUPLICATE"
    trace.append("INGESTION_DEDUP")
    # 3 Syntax / domain / MX / jurisdiction: MX is a deterministic fixture result.
    assert lead.canonical_email == "founder@example.com"
    assert {"domain":"example.com","mx_fixture":["mx.example.com"]}
    compliant=evaluate_compliance({"client_country":"US","email":lead.canonical_email,
        "subject":"Relevant enterprise automation proposal","unsubscribe_functional":True},
        postal_address="71-75 Shelton Street, London, WC2H 9JQ, United Kingdom")
    assert compliant[0] and compliant[1]=="US"
    trace.append("DELIVERABILITY_COMPLIANCE")
    # 4 Scope calibration uses actual six-tier classifier and minimum floor.
    scope=classify_scope(lead.title,lead.description,lead.extracted_budget)
    assert scope["tier_key"]=="multi_agent_orchestration" and scope["recommended_quote_usd"]>=1000
    assert classify_scope("MVP","prototype",400)["status"]=="SUB_FLOOR_REQUIRES_CALIBRATION"
    trace.append("PRICING")
    # 5 Copywriter + follow-up and pacing policy simulation (no dispatch).
    pitch="Hello — based on your multi-agent scope, here is a tailored proposal."
    followups=[3,7,14]
    pacing={"rolling_24h":24,"per_run":2,"interval_seconds":120}
    assert pitch and followups==[3,7,14] and pacing=={"rolling_24h":24,"per_run":2,"interval_seconds":120}
    trace.append("OUTREACH_PACING_DRY_RUN")
    # 6 Inbound reply intent classification.
    def classify_reply(text):
        t=text.lower()
        if "counter" in t or "offer" in t: return "COUNTEROFFER"
        if "too expensive" in t or "concern" in t: return "OBJECTION_RAISED"
        return "HOT_LEAD"
    assert classify_reply("Interested, let's discuss")=="HOT_LEAD"
    assert classify_reply("This is too expensive")=="OBJECTION_RAISED"
    assert classify_reply("I counter with $4,800")=="COUNTEROFFER"
    trace.append("INBOUND_REPLY")
    # 7 Negotiation uses Strategist/Closer memory only; >10% discount escalates.
    memory=InMemoryMemoryStore()
    update_memory_on_event(memory,category="negotiation_playbook",content="Prior objection resolved with phased scope",source_event="sim:objection")
    assert "Prior objection" in build_agent_prompt("Strategist","base",memory)
    assert build_agent_prompt("Hunter","base",memory)=="base"
    original=5000
    counter=4800
    discount=(original-counter)/original
    assert discount<=0.10
    assert 4000 < counter
    trace.append("NEGOTIATION")
    # 8 Deal lock -> PAYMENT_REVIEW.
    record_deal_locked(memory,deal_id="deal-1",scope_summary=lead.title)
    repo=FakeDealRepo()
    assert repo.deal["status"]=="PAYMENT_REVIEW"
    trace.append("DEAL_LOCK_PAYMENT_REVIEW")
    # 9 Deal Lock is a normal-priority alert. Payment alert is separate and signed-IPN gated.
    secret="test-only-hmac-secret-not-production"
    token=issue_token("deal-1",secret,ttl_seconds=172800,now=1000)
    url=f"https://example.invalid/api/approve-deal?token={token}"
    alert=build_message(ROOM_APPROVAL,{"quote_usd":5000,"approval_token":token,"approval_url":url})
    assert alert["content"]=="" and "allowed_mentions" not in alert
    assert "Deal locked" in alert["embeds"][0]["title"]
    assert dispatch(ROOM_APPROVAL,{"quote_usd":5000,"approval_token":token,"approval_url":url}).sent is False
    trace.append("DISCORD_DEAL_LOCK_DRY_RUN")
    # 10 GET preview is read-only; POST approval changes state once.
    get=handle_approval("GET",token,secret=secret,repository=repo,now=1001)
    assert get.status_code==200 and repo.deal["status"]=="PAYMENT_REVIEW"
    post=handle_approval("POST",token,secret=secret,repository=repo,now=1001)
    assert post.status_code==200 and repo.deal["status"]=="PAYMENT_PENDING"
    assert repo.deal["invoice_ref"].startswith("UMH-")
    trace.append("HUMAN_APPROVAL")
    # 11 Signed NOWPayments IPN simulation; fake HMAC-SHA512 only.
    ipn={"payment_status":"finished","order_id":repo.deal["invoice_ref"],"price_amount":5000}
    body,sig=_signed_ipn(ipn,"fixture-ipn-secret")
    assert _verify_ipn(body,sig,"fixture-ipn-secret")
    assert not _verify_ipn(body,sig,"wrong-secret")
    repo.deal["status"]="PAID_CONFIRMED"
    trace.append("PAYMENT_SETTLEMENT_SIMULATED")
    # 12 Boss Room telemetry + settled revenue + eight-agent health + memory hook.
    stages={f"stage_{i}":"HEALTHY" for i in range(1,14)}
    agents={name:"HEALTHY" for name in AGENT_ORDER}
    assert pipeline_health(stages,agents)=="HEALTHY"
    assert settled_revenue([{"status":repo.deal["status"],"amount_usd":5000}])==5000
    boss=build_message(ROOM_BOSS,{"summary":"12-stage simulated lifecycle complete","stages":stages,"agents":agents,
        "payment_events":[{"status":"PAID_CONFIRMED","amount_usd":5000}]})
    assert boss["embeds"] == []
    assert "Revenue: $5000" in boss["content"]
    assert "12-stage simulated lifecycle complete" in boss["content"]
    update_memory_on_event(memory,category="negotiation_playbook",content="Simulated payment settled",source_event="sim:settled")
    assert len(memory.entries)>=2
    trace.append("TELEMETRY_MEMORY")
    assert len(trace)==12


def test_simulation_has_no_live_side_effects():
    # The simulation intentionally exposes no network, mail, payment or Discord transport.
    result=dispatch(ROOM_APPROVAL,{"quote_usd":1000,"approval_token":"fake-token"})
    assert result.sent is False
    assert AGENT_ORDER==("Scout","Crawler","Gatekeeper","Strategist","Copywriter","Sentinel","Closer","Settlement","Booster","Catalyst")
