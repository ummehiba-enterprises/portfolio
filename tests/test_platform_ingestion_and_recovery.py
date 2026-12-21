import json

import pytest

from core.platform_ingestion import (
    parse_platform_feed, extract_budget, classify_scope, stage_platform_leads,
    deduplicate_lead, TIER_DEFINITIONS,
)
from core.agent_recovery import (
    InMemoryDeadLetterQueue, RecoveryConfig, backoff_delay, with_self_healing,
)
from core.institutional_memory import InMemoryMemoryStore


def test_structured_platform_job_parsing_and_contact_normalization():
    rows = parse_platform_feed({"jobs": [{
        "id": "up-1", "title": "MVP prototype", "description": "Build a prototype, budget $1,200. Contact dev.team+sales@gmail.com",
        "country": "US", "payment_verified": True,
    }]}, platform="upwork")
    lead = rows[0]
    assert lead.job_id == "up-1"
    assert lead.client_country == "US" and lead.payment_verified is True
    assert lead.extracted_budget == 1200
    assert lead.canonical_email == "devteam@gmail.com"
    assert len(lead.contact_hash) == 64


def test_rss_and_webhook_payload_parsing():
    rss = '<rss><channel><item><guid>rss-1</guid><title>AI agent</title><description>Build an AI agent for $2k</description></item></channel></rss>'
    assert parse_platform_feed(rss, platform="rss", source_type="rss")[0].job_id == "rss-1"
    hook = {"event": "job.created", "data": {"id": "hook-2", "title": "SaaS", "description": "Full stack SaaS budget $3,000"}}
    assert parse_platform_feed(hook, platform="freelance", source_type="webhook")[0].job_id == "hook-2"


def test_budget_extraction_handles_ranges_and_explicit_values():
    assert extract_budget("Budget between $2k - $3.5k") == 2750
    assert extract_budget("No number", 4200) == 4200
    assert extract_budget("No number") is None


@pytest.mark.parametrize("title,description,budget,key", [
    ("MVP", "Prototype build", 1200, "mvp_prototype"),
    ("SaaS", "Full-stack subscription platform", 3000, "full_stack_saas"),
    ("AI agent", "Autonomous LLM agent", 2400, "autonomous_ai_agent"),
    ("Workflow", "Enterprise workflow automation", 3500, "enterprise_workflow_automation"),
    ("Agents", "Multi-agent orchestration platform", 6000, "multi_agent_orchestration"),
    ("Enterprise", "Custom enterprise integration", 6500, "custom_enterprise_solution"),
])
def test_six_tier_classification(title, description, budget, key):
    assert classify_scope(title, description, budget)["tier_key"] == key
    assert set(TIER_DEFINITIONS) == {key for key in (
        "mvp_prototype", "full_stack_saas", "autonomous_ai_agent",
        "enterprise_workflow_automation", "multi_agent_orchestration",
        "custom_enterprise_solution")}


def test_hard_floor_and_sub_floor_calibration_flag():
    lead = parse_platform_feed({"id": "low-1", "title": "MVP", "description": "Build prototype", "budget": 400}, platform="freelance")[0]
    assert lead.status == "SUB_FLOOR_REQUIRES_CALIBRATION"
    assert lead.recommended_quote_usd == 1000


def test_universal_deduplication_checks_crm_and_suppression():
    lead = parse_platform_feed({"id": "dup-1", "title": "MVP", "description": "Contact Person@example.com"}, platform="upwork")[0]
    result = deduplicate_lead(lead, existing_crm_emails=["person@example.com"])
    assert result["status"] == "SKIPPED_DUPLICATE" and not result["stage"]
    result2 = deduplicate_lead(lead, suppressed_emails=["PERSON@example.com"])
    assert result2["status"] == "SKIPPED_DUPLICATE"


def test_hash_collision_skips_lead_without_email_lookup():
    lead = parse_platform_feed({"id": "hash-1", "title": "SaaS", "description": "No public email"}, platform="feed")[0]
    result = deduplicate_lead(lead, existing_contact_hashes=[lead.contact_hash])
    assert result["status"] == "SKIPPED_DUPLICATE"


def test_malformed_json_self_correction_uses_exact_validation_error():
    calls = []
    outputs = iter(['{"scope":', '{"scope": "MVP"}'])
    def llm(prompt, payload):
        calls.append(prompt)
        return next(outputs)
    wrapped = with_self_healing(llm, validator=lambda obj: (_ for _ in ()).throw(ValueError("scope is required")) if "scope" not in obj else True,
        dlq=InMemoryDeadLetterQueue(), agent_name="Strategist")
    result = wrapped("Return JSON", {"job": "prototype"})
    assert result == {"scope": "MVP"}
    assert len(calls) == 2
    assert "JSONDecodeError" in calls[1] or "Expecting value" in calls[1]


def test_rate_limit_backoff_has_exponential_ceiling_and_jitter():
    assert backoff_delay(0, random_value=0) == 1.0
    assert backoff_delay(1, random_value=1) == 4.0
    assert backoff_delay(10, random_value=1) == 10.0


def test_terminal_failure_is_quarantined_and_memory_updated():
    queue = InMemoryDeadLetterQueue()
    memory = InMemoryMemoryStore()
    def broken(_prompt, _payload):
        raise RuntimeError("provider unavailable")
    wrapped = with_self_healing(broken, validator=lambda value: True, dlq=queue,
        memory_store=memory, agent_name="Closer",
        config=RecoveryConfig(max_validation_retries=1, max_rate_limit_retries=0))
    assert wrapped("Do work", {"lead_id": "lead-1"}) is None
    assert queue.records[0]["status"] == "PENDING_REVIEW"
    assert queue.records[0]["agent_name"] == "Closer"
    assert queue.records[0]["retry_count"] == 1
    assert memory.entries
