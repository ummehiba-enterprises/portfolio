import pytest

from core.compliance_matrix import evaluate_compliance, detect_jurisdiction, write_compliance_audit
from core.preflight_validator import run_preflight_audit, REQUIRED
from core.agent_recovery import InMemoryDeadLetterQueue

def test_jurisdiction_detection_us_uk_eu_canada_australia_and_global():
    assert detect_jurisdiction({"client_country": "United States"}) == "US"
    assert detect_jurisdiction({"domain": "vendor.co.uk"}) == "UK"
    assert detect_jurisdiction({"domain": "firma.de"}) == "EU"
    assert detect_jurisdiction({"domain": "agency.ca"}) == "CA"
    assert detect_jurisdiction({"domain": "studio.au"}) == "AU"
    assert detect_jurisdiction({"client_country": "Japan"}) == "GLOBAL"

def test_us_requires_postal_address_truthful_subject_and_unsubscribe():
    ok, jurisdiction, headers, reason = evaluate_compliance(
        {"client_country": "US", "subject": "Website modernization proposal", "unsubscribe_functional": True},
        postal_address="71-75 Shelton Street, London, WC2H 9JQ, United Kingdom")
    assert ok and jurisdiction == "US" and not reason
    assert headers["Business-Postal-Address"]
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    bad = evaluate_compliance({"client_country": "US", "subject": "Urgent action", "unsubscribe_functional": True},
                              postal_address="Valid business postal address")
    assert not bad[0] and "deceptive" in bad[3].lower()
    assert not evaluate_compliance({"client_country": "US", "subject": "Relevant subject"}, postal_address="")[0]

def test_uk_private_mailbox_is_rejected_and_eu_country_rules_remain_strict():
    # A personal mailbox is rejected even when the lead has an LIA record.
    uk_personal = {"client_country": "UK", "email": "john@gmail.com",
                   "legal_basis": "legitimate_interest_pecr",
                   "lia_basis": "Documented B2B LIA reference: public company role and relevance",
                   "business_relevance_score": 0.9, "unsubscribe_functional": True,
                   "corporate_subscriber_verified": True}
    assert not evaluate_compliance(uk_personal)[0]

    # Germany does not inherit a blanket EU LIA pass; its UWG §7 evidence is required.
    de = {**uk_personal, "client_country": "DE", "email": "john@example.de",
          "legal_basis": "de_uwg7_case_specific_presumed_consent"}
    # The special German basis must fail closed without its UWG evidence fields.
    assert not evaluate_compliance(de)[0]

    # France requires explicit consent; ordinary LIA is insufficient.
    fr = {**uk_personal, "client_country": "FR", "email": "john@example.fr"}
    assert not evaluate_compliance(fr)[0]
    fr["legal_basis"] = "consent"
    assert evaluate_compliance(fr)[0] and evaluate_compliance(fr)[1] == "EU"


def test_uk_corporate_mailbox_passes_with_documented_lia():
    uk_corporate = {"client_country": "UK", "email": "john@company.co.uk",
                    "legal_basis": "legitimate_interest_pecr",
                    "lia_basis": "Documented B2B LIA reference: public company role and relevance",
                    "business_relevance_score": 0.9, "unsubscribe_functional": True,
                    "corporate_subscriber_verified": True}
    result = evaluate_compliance(uk_corporate)
    assert result[0] and result[1] == "UK"

def test_right_to_be_forgotten_and_sanctioned_regions_are_suppressed():
    assert "SUPPRESS_COMPLIANCE_BLOCKED" in evaluate_compliance(
        {"client_country": "UK", "right_to_be_forgotten": True})[3]
    result = evaluate_compliance({"client_country": "Iran"})
    assert not result[0] and result[1] == "RESTRICTED"
    assert result[3] == "SUPPRESS_COMPLIANCE_BLOCKED"

@pytest.mark.parametrize("country", ["CA", "AU"])
def test_canada_australia_require_sender_unsubscribe_and_business_relevance(country):
    lead = {"client_country": country, "sender_identity": "ummehiba290@gmail.com / contact@ummehiba.agency",
            "unsubscribe_functional": True, "business_relevance_score": 0.8}
    assert not evaluate_compliance(lead)[0]  # missing legal basis must fail closed
    lead.update({
        "legal_basis": "implied_consent_casl" if country == "CA" else "inferred_consent_spam_act",
        "publicly_published": True,
        "no_unsolicited_statement": True,
        "business_role_relevance_confirmed": True,
        "business_role_relevance_evidence": {"category_match": True, "source_url": "https://example.test/contact"},
    })
    assert evaluate_compliance(lead)[0]
    lead["unsubscribe_functional"] = False
    assert not evaluate_compliance(lead)[0]

def test_global_default_is_fail_closed_on_unsubscribe_and_relevance():
    assert not evaluate_compliance({"client_country": "JP"})[0]
    ok, jurisdiction, _, reason = evaluate_compliance({
        "client_country": "JP", "unsubscribe_functional": True, "business_relevance_score": 0.75})
    assert not ok and jurisdiction == "GLOBAL"
    assert reason == "UNKNOWN_JURISDICTION_REVIEW_REQUIRED"

def _strong_secret(seed):
    alphabet = "aB3$dE7!fG9@hJ2#kL5%mN8^pQ1&rS6*tU0"
    return (alphabet * ((seed // len(alphabet)) + 1))[:seed]

def complete_environment():
    env = {name: _strong_secret(max(minimum, 40)) for name, (minimum, entropy) in REQUIRED.items() if entropy}
    env["GMAIL_USER"] = "ummehiba290@gmail.com"
    env["BUSINESS_POSTAL_ADDRESS"] = "71-75 Shelton Street, London, WC2H 9JQ, United Kingdom"
    env["ENABLE_AUTONOMOUS_OUTREACH"] = "false"
    return env

def test_preflight_missing_secrets_reports_exact_items_and_blocks_launch():
    result = run_preflight_audit(environ={"ENABLE_AUTONOMOUS_OUTREACH": "false"},
        circuit_breaker={"state": "CLOSED", "bounce_rate_24h": 0.001})
    expected = set(REQUIRED)
    assert set(result["missing"]) == expected
    assert not result["passed"] and not result["launch_allowed"]

def test_preflight_complete_mocked_environment_passes():
    result = run_preflight_audit(environ=complete_environment(),
        circuit_breaker={"state": "CLOSED", "bounce_rate_24h": 0.01},
        pacing={"MAX_EMAILS_24H": 24, "MAX_NEW_EMAILS_PER_RUN": 2,
                "MIN_DISPATCH_INTERVAL_SECONDS": 120, "EMAILS_SENT_24H": 12,
                "NEW_EMAILS_THIS_RUN": 1, "SECONDS_SINCE_LAST_DISPATCH": 180})
    assert result["passed"] and result["launch_allowed"]
    assert not result["outbound_enabled"] and not result["outbound_allowed"]

def test_autonomous_interlock_aborts_and_writes_dlq_when_degraded():
    queue = InMemoryDeadLetterQueue()
    env = complete_environment()
    env["ENABLE_AUTONOMOUS_OUTREACH"] = "true"
    result = run_preflight_audit(environ=env,
        circuit_breaker={"state": "OPEN", "bounce_rate_24h": 0.04}, dlq=queue)
    assert result["safety_abort"] and not result["outbound_allowed"]
    assert result["dlq_written"]
    assert queue.records[0]["status"] == "PENDING_REVIEW"
    assert queue.records[0]["error_type"] == "PreflightSafetyAbort"

def test_audit_log_uses_injected_store_only():
    class Table:
        def __init__(self): self.record = None
        def insert(self, record): self.record = record; return self
        def execute(self): return {"data": self.record}
    class Client:
        def __init__(self): self.target = Table()
        def table(self, name): assert name == "compliance_audit_logs"; return self.target
    client = Client()
    write_compliance_audit(client, lead_id="lead-1", jurisdiction="UK", compliant=False,
                           lia_basis="Missing LIA", headers={"From": "sender"})
    assert client.target.record["compliance_status"] == "REJECTED"
    assert client.target.record["lia_basis"] == "Missing LIA"


def test_preflight_accepts_sender_and_discord_environment_aliases():
    env = complete_environment()
    env.pop("GMAIL_USER")
    env["SENDER_EMAIL"] = "ummehiba290@gmail.com"
    env["DISCORD_BOSS_WEBHOOK_URL"] = env.pop("DISCORD_BOSS_WEBHOOK")
    env["DISCORD_DEAL_WEBHOOK_URL"] = env.pop("DEAL_LOCK_WEBHOOK")
    result = run_preflight_audit(environ=env,
        circuit_breaker={"state": "CLOSED", "bounce_rate_24h": 0.001},
        pacing={"MAX_EMAILS_24H": 24, "MAX_NEW_EMAILS_PER_RUN": 2,
                "MIN_DISPATCH_INTERVAL_SECONDS": 120, "EMAILS_SENT_24H": 0,
                "NEW_EMAILS_THIS_RUN": 0, "SECONDS_SINCE_LAST_DISPATCH": 180})
    assert result["passed"]


def test_resend_api_key_is_not_accepted_as_webhook_signing_secret():
    env = complete_environment()
    env.pop("RESEND_WEBHOOK_SECRET")
    result = run_preflight_audit(environ=env,
        circuit_breaker={"state": "CLOSED", "bounce_rate_24h": 0.001})
    assert "RESEND_WEBHOOK_SECRET" in result["missing"]
