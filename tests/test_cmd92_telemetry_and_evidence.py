import json

from core.lead_gatekeeper import verify_permission
from scripts.run_sales_engine import _counts_from_output


def test_staged_telemetry_uses_actual_staged_lead_rows():
    output = json.dumps({
        "discovery": {
            "discovered": 8, "staged": 0,
            "staged_leads": [
                {"lead_id": "lead-1", "legal_basis": "can_spam_compliant"},
                {"lead_id": "lead-2", "legal_basis": "legitimate_interest_pecr"},
            ],
        },
        "queue_diagnostics": {"eligible_leads": [{"lead_id": "already-ready-3"}]},
        "dispatch": {},
    })
    counts = _counts_from_output(output)
    assert counts["staged"] == 2
    assert len(counts["staged_leads"]) == 3


def test_casl_publication_reference_is_persistable_audit_evidence():
    candidate = {
        "email": "info@smallclinic.ca",
        "country": "CA",
        "source_reference": "https://smallclinic.ca/contact",
        "public_business_context": True,
        "business_relevance_score": 0.9,
        "publicly_published": True,
        "no_unsolicited_statement": True,
        "business_role_relevance_confirmed": True,
        "business_role_relevance_evidence": {
            "category_match": True,
            "published_business_contact": True,
            "no_unsolicited_statement": True,
            "source_url": "https://smallclinic.ca/contact",
        },
        "unsubscribe_functional": True,
    }
    audit = verify_permission(candidate)
    assert audit["legal_basis"] == "implied_consent_casl"
    assert audit["consent_type"] == "implied"
    assert audit["consent_source"] == "conspicuous_publication"
    assert audit["consent_reference"] == "https://smallclinic.ca/contact"

        },
        "dispatch": {},
    })
    counts = _counts_from_output(output)
    assert counts["staged"] == 2
    assert len(counts["staged_leads"]) == 2


def test_casl_publication_reference_is_persistable_audit_evidence():
    candidate = {
        "email": "info@smallclinic.ca",
        "country": "CA",
        "source_reference": "https://smallclinic.ca/contact",
        "public_business_context": True,
        "business_relevance_score": 0.9,
        "publicly_published": True,
        "no_unsolicited_statement": True,
        "business_role_relevance_confirmed": True,
        "business_role_relevance_evidence": {
            "category_match": True,
            "published_business_contact": True,
            "no_unsolicited_statement": True,
            "source_url": "https://smallclinic.ca/contact",
        },
        "unsubscribe_functional": True,
    }
    audit = verify_permission(candidate)
    assert audit["legal_basis"] == "implied_consent_casl"
    assert audit["consent_type"] == "implied"
    assert audit["consent_source"] == "conspicuous_publication"
    assert audit["consent_reference"] == "https://smallclinic.ca/contact"
