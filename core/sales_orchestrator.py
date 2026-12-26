"""Fail-closed lead staging: MX, suppression, pricing and compliant copy."""
from __future__ import annotations
import hashlib,hmac,re,logging
from urllib.parse import quote
import dns.resolver
from core.compliance_matrix import evaluate_compliance
from core.outbound_dispatcher import canonical_email,email_hash,ledger_recipient_exists
from core.lead_gatekeeper import verify_permission, PermissionGateError
from core.pricing_engine import quote as price_quote, quote_range as price_range
REGISTERED_UK_OFFICE="71-75 Shelton Street, Covent Garden, London, WC2H 9JQ, United Kingdom"
UNSUBSCRIBE_BASE="https://ummehiba-agency-hq.vercel.app/api/unsubscribe"
logger=logging.getLogger(__name__)
TIER_LABELS={"starter":"Custom Web Platform MVP","growth":"Full-Stack SaaS Platform","professional":"Autonomous AI Agent Suite","automation":"Enterprise Workflow Automation","enterprise":"Multi-Agent Autonomous Operations","custom":"Custom Enterprise Architecture"}
class LeadStagingError(ValueError): pass
def verify_domain_mx(email:str,*,resolver=None)->list[str]:
    canonical=canonical_email(email)
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",canonical): raise LeadStagingError("INVALID_EMAIL")
    domain=canonical.rsplit("@",1)[1].rstrip(".")
    try:
        answers=(resolver or dns.resolver).resolve(domain,"MX",lifetime=8)
        hosts=sorted({str(a.exchange).rstrip(".").lower() for a in answers if str(a.exchange).strip(".")})
    except (dns.resolver.NoAnswer,dns.resolver.NXDOMAIN,dns.resolver.NoNameservers,dns.exception.Timeout) as exc:
        logger.info("[MX DETAIL] domain=%s records=[] valid=False error=%s",domain,type(exc).__name__)
        logger.info("[MX CHECK] domain=%s result=False",domain)
        raise LeadStagingError("MX_NOT_VERIFIED") from exc
    valid=bool(hosts)
    logger.info("[MX DETAIL] domain=%s records=%s valid=%s",domain,hosts,valid)
    logger.info("[MX CHECK] domain=%s result=%s",domain,valid)
    if not valid: raise LeadStagingError("MX_NOT_VERIFIED")
    return hosts
def _unsubscribe_url(email:str,secret:str)->str:
    if not secret: raise ValueError("Missing HMAC signing secret - fail closed")
    if len(secret.encode())<32: raise LeadStagingError("UNSUBSCRIBE_HMAC_SECRET_TOO_SHORT")
    token=hmac.new(secret.encode(),canonical_email(email).encode(),hashlib.sha256).hexdigest()
    return f"{UNSUBSCRIBE_BASE}?email={quote(canonical_email(email))}&token={token}"
def build_compliant_pitch(*,email:str,company:str,country:str,secret:str,lia_basis:str,relevance:float=0.9,pitch_variant:str|None=None,legal_basis:str="consent",transparency_notice:bool=False,corporate_subscriber_verified:bool=False,public_business_context:bool=True,public_founder_context:bool=False,website:str|None=None,website_crawl_evidence:dict|None=None,contact_name:str|None=None,base_price_usd:int|None=None,sprint_price_usd:int|None=None,base_price_range:tuple[int,int|None]|None=None,sprint_price_range:tuple[int,int|None]|None=None)->dict:
    canonical=canonical_email(email); unsubscribe=_unsubscribe_url(canonical,secret)
    portfolio_url="https://ummehiba-agency-hq.vercel.app"
    variants = {
      "custom_web_platform_mvp": ("A website and booking platform idea for {company}", "We can build a customer web portal and booking platform with clear service pages, quote requests, appointment requests and automated confirmations, alongside an AI receptionist that handles common enquiries and routes complex requests to your team."),
      "experience_booking_platform": ("A smoother online booking experience for {company}", "For an experience business, a clear catalogue of activities, availability enquiries, booking confirmations and customer follow-ups can make it easier for visitors to understand options and complete a booking. We can scope a mobile-friendly booking platform around your existing operations."),
      "full_stack_saas": ("A customer portal or SaaS platform idea for {company}", "We design and build a customer portal or SaaS platform with accounts, dashboards, workflows and integrations, scoped around the product your team actually needs."),
      "ai_agent_suite": ("An AI workflow automation idea for {company}", "We build an AI-agent workflow that reduces repetitive admin and customer-service work, connects existing tools and keeps important decisions under human control."),
      "ecommerce_solution": ("An ecommerce improvement idea for {company}", "We build an ecommerce storefront with clearer product discovery, checkout, inventory connections and order workflows, based on the store's current setup."),
      "startup_mvp": ("A practical MVP build plan for {company}", "We help founders define a lean MVP scope, map the first user journey and prioritize the features needed to validate the product idea."),
      "enterprise_architecture": ("A platform integration idea for {company}", "We plan and build an enterprise platform with integrations, permissions, data flows and staged delivery for teams that need maintainable systems."),
    }
    selected = variants.get(str(pitch_variant or "").lower())
    subject = selected[0].format(company=company) if selected else f"A practical software improvement idea for {company}"
    message = selected[1] if selected else "We build business websites, client portals and workflow automation around practical operational needs."
    evidence = website_crawl_evidence if isinstance(website_crawl_evidence, dict) else {}
    observed_pages = []
    if evidence.get("pages_crawled") and evidence.get("business_content_verified"):
        observed_pages = [str(url) for url in (evidence.get("contact_page_urls") or [])[:1] + (evidence.get("about_page_urls") or [])[:1] if str(url).startswith(("https://", "http://"))]
    observation = ""
    verified_observations = evidence.get("verified_observations") if isinstance(evidence.get("verified_observations"), list) else []
    verified_observations = [str(item).strip()[:220] for item in verified_observations if str(item).strip()][:2]
    if verified_observations:
        observation = "A quick check of your public website found: " + "; ".join(verified_observations) + ". These are limited automated observations, not a full performance or security audit."
    elif observed_pages:
        observation = "For context, our limited public-page review checked " + ", ".join(observed_pages) + ". This was a basic page review, not a full performance, security or conversion audit."
    elif website and str(website).startswith(("https://", "http://")):
        observation = f"We found your public website at {website}; we have not run a full technical or conversion audit."
    elif public_business_context:
        observation = "I am reaching out based on your public business listing; I have not assumed that you need a new website or claimed to have audited your systems."
    price_line = "Our projects start from $1,000 USD."
    if base_price_usd is not None and sprint_price_usd is not None:
        def display_range(bounds):
            low, high = bounds
            return f"${int(low):,}+" if high is None else f"${int(low):,}–${int(high):,}"
        standard = display_range(base_price_range or (int(base_price_usd), None))
        priority = display_range(sprint_price_range or (int(sprint_price_usd), None))
        price_line += f" For this scope, standard delivery is {standard}; a priority sprint is {priority} (1.25×). Final pricing depends on the agreed deliverables."
    compliance={"email":canonical,"client_country":country,"lia_basis":lia_basis,"legal_basis":legal_basis,"corporate_subscriber_verified":corporate_subscriber_verified,"business_relevance_score":relevance,
      "public_business_context":public_business_context,"public_founder_context":public_founder_context,"subject":subject,"subject_is_truthful":True,"unsubscribe_functional":True}
    ok,jurisdiction,_headers,reason=evaluate_compliance(compliance,postal_address=REGISTERED_UK_OFFICE)
    if not ok: raise LeadStagingError(f"COMPLIANCE_BLOCK:{jurisdiction}:{reason}")
    basis_notice = (f"Where applicable, this targeted B2B outreach is based on a documented legitimate-interest assessment: {lia_basis}. You can object at any time using the opt-out below.") if legal_basis in {"legitimate_interest", "legitimate_interest_pecr"} else ("This is a commercial message. You can opt out at any time using the link below." if legal_basis == "can_spam_compliant" else "You are receiving this because your business previously requested or authorized contact.")
    transparency = ("This message is addressed to your publicly listed professional contact. We use your business contact details only for relevant B2B communication; you can object at any time.\n\n" if transparency_notice else "")
    greeting = f"Hello {str(contact_name).strip()}," if contact_name and str(contact_name).strip() else f"Hello {company} team,"
    text=(f"{greeting}\n\n{message}\n\n{observation}\n\n{price_line}\n\n"
      f"If improving bookings or customer enquiries is on your roadmap, reply with the main workflow you would like to improve. I can send a concise scope with deliverables, timeline and starting price; if useful, we can then arrange a 15-minute call.\n\n"
      f"Portfolio: {portfolio_url}\n\n{transparency}{basis_notice}\n\n"
      f"Ummehiba Enterprises\nRegistered UK Office: {REGISTERED_UK_OFFICE}\nReply STOP to unsubscribe.\nUnsubscribe: {unsubscribe}")
    html_body=(f"<p>{greeting}</p><p>{message}</p>"
      + (f"<p>{observation}</p>" if observation else "")
      + (f"<p>{price_line}</p>" if price_line else "")
      + "<p>If improving bookings or customer enquiries is on your roadmap, reply with the main workflow you would like to improve. I can send a concise scope with deliverables, timeline and starting price; if useful, we can then arrange a 15-minute call.</p>"
      + f'<p>Portfolio: <a href="{portfolio_url}">{portfolio_url}</a></p>'
      + (f"<p>{transparency.strip()}</p>" if transparency_notice else "")
      + f"<p>{basis_notice}</p><p>Ummehiba Enterprises<br>Registered UK Office: {REGISTERED_UK_OFFICE}</p><p>Reply STOP to unsubscribe. <a href=\"{unsubscribe}\">Unsubscribe</a></p>")
    if legal_basis == "can_spam_compliant":
        text += "\n\nThis is a commercial message."
        html_body += "<p>This is a commercial message.</p>"
    return {"subject":subject,"body_text":text,"body_html":html_body,"compliance":compliance,"jurisdiction":jurisdiction,"unsubscribe_url":unsubscribe}

def stage_candidate_lead(candidate:dict,*,db,env:dict,resolver=None)->dict:
    email=canonical_email(str(candidate.get("email") or "")); digest=email_hash(email)
    if db.request("suppression_list",query=f"select=id&or=(canonical_email.eq.{quote(email,safe='@.')},email_hash.eq.{digest})&limit=1"): raise LeadStagingError("SUPPRESSED")
    if ledger_recipient_exists(db, digest): raise LeadStagingError("DUPLICATE")
    candidate["unsubscribe_functional"] = bool(len(str(env.get("UNSUBSCRIBE_HMAC_SECRET", "")).encode()) >= 32)
    try:
        permission_audit = verify_permission(candidate)
    except PermissionGateError as exc:
        raise LeadStagingError(str(exc)) from exc
    mx_hosts=verify_domain_mx(email,resolver=resolver)
    tier=str(candidate.get("tier_key") or "professional")
    if tier not in TIER_LABELS: raise LeadStagingError("UNKNOWN_PRICING_TIER")
    base,sprint=price_quote(tier),price_quote(tier,sprint=True)
    if base<1000: raise LeadStagingError("PRICING_BELOW_HARD_FLOOR")
    pitch=build_compliant_pitch(email=email,company=str(candidate.get("company") or "your team"),
      country=str(candidate.get("country") or "GLOBAL"),secret=env.get("UNSUBSCRIBE_HMAC_SECRET",""),
      lia_basis=str(candidate.get("lia_purpose") or candidate.get("lia_basis") or ""),
      relevance=float(candidate.get("business_relevance_score",0.9)),pitch_variant=candidate.get("pitch_variant"),
      legal_basis=permission_audit.get("legal_basis", "consent"),
      transparency_notice=permission_audit.get("email_type") == "corporate_personal",
      corporate_subscriber_verified=candidate.get("corporate_subscriber_verified") is True,
      public_business_context=candidate.get("public_business_context") is True,
      public_founder_context=candidate.get("public_founder_context") is True,
      website=candidate.get("website"),
      website_crawl_evidence=candidate.get("website_crawl_evidence"),
      contact_name=candidate.get("contact_name"),
      base_price_usd=base,sprint_price_usd=sprint,base_price_range=price_range(tier),sprint_price_range=price_range(tier,sprint=True))
    hints={"email":email,"mx_verified":True,"mx_hosts":mx_hosts,"outbound_approved":True,**({"is_permission_verified": True} if candidate.get("is_permission_verified") is True else {}),"subject":pitch["subject"],
      "body_text":pitch["body_text"],"body_html":pitch["body_html"],"business_relevance_score":pitch["compliance"]["business_relevance_score"],
      "lia_basis":pitch["compliance"]["lia_basis"],"public_business_context":bool(candidate.get("public_business_context")),"public_founder_context":bool(candidate.get("public_founder_context")),
      "subject_is_truthful":True,"compliance":pitch["compliance"],"recipient_hash":digest,"source":candidate.get("source"),"source_reference":candidate.get("source_reference"),"website":candidate.get("website"),
      "business_type":candidate.get("business_type") or candidate.get("entity_type"),
      "corporate_subscriber_verified":candidate.get("corporate_subscriber_verified") is True,
      "corporate_registry_verified":candidate.get("corporate_registry_verified") is True,
      "corporate_registry_url":candidate.get("corporate_registry_url"),
      "corporate_registry_id":candidate.get("corporate_registry_id"),
      "corporate_registry_name":candidate.get("corporate_registry_name"),
      "corporate_registry_entity_type":candidate.get("corporate_registry_entity_type"),
      "website_crawl_evidence":candidate.get("website_crawl_evidence"),
      "publicly_published":candidate.get("publicly_published") is True,"no_unsolicited_statement":candidate.get("no_unsolicited_statement") is True,
      "business_role_relevance_confirmed":candidate.get("business_role_relevance_confirmed") is True,
      "business_role_relevance_evidence":candidate.get("business_role_relevance_evidence"),
      "business_category":candidate.get("business_category"),
      "employee_count":candidate.get("employee_count"),"employee_size_status":candidate.get("employee_size_status"),
      "target_score":candidate.get("target_score"),"target_match":candidate.get("target_match"),"industry":candidate.get("industry"),
      "corporate_evidence_type":candidate.get("corporate_evidence_type"),
      "corporate_evidence_source_url":candidate.get("corporate_evidence_source_url"),
      "unsubscribe_functional":True,
      **permission_audit,
      "lia_purpose":candidate.get("lia_purpose"),"lia_necessity":candidate.get("lia_necessity"),"lia_balancing":candidate.get("lia_balancing"),"source_url":permission_audit.get("source_url"),"consent_type":permission_audit.get("consent_type"),"opt_out_included":permission_audit.get("opt_out_included")}
    run_id = str(env.get("GITHUB_RUN_ID") or env.get("GITHUB_RUN_NUMBER") or "manual")
    row={"platform": "b2b_outreach",
      # platform_leads has UNIQUE(platform, job_id); include the recipient
      # digest so multiple leads in one Actions run can all be staged.
      "job_id": f"{run_id}:{digest}",
      "title":str(candidate.get("company") or "B2B prospect"),"description":"Public-source B2B prospect staged after MX and compliance gates.",
      "canonical_email":email,"tier_key":tier,"tier_label":TIER_LABELS[tier],"recommended_quote_usd":base,
      "client_country":str(candidate.get("country") or "GLOBAL"),"contact_hints":hints,"status":"READY_FOR_DISPATCH"}
    inserted=db.request("platform_leads",method="POST",body=row,prefer="return=representation")
    if not inserted: raise LeadStagingError("LEAD_STAGE_INSERT_FAILED")
    result=inserted[0] if isinstance(inserted,list) else inserted
    return {"lead":result,"recipient_hash":digest,"mx_hosts":mx_hosts,"base_usd":base,"sprint_usd":sprint,"pitch":pitch,"permission_audit":permission_audit}
    if legal_basis == "can_spam_compliant":
        text += "\n\nThis is a commercial message."
        html_body += "<p>This is a commercial message.</p>"
    return {"subject":subject,"body_text":text,"body_html":html_body,"compliance":compliance,"jurisdiction":jurisdiction,"unsubscribe_url":unsubscribe}