import pytest

from core.compliance_matrix import detect_country_code, detect_jurisdiction, evaluate_compliance
from core.lead_gatekeeper import PermissionGateError, verify_permission


def _base(website, country):
    return {
        "email": "sales@example.test",
        "website": website,
        "country": country,
        "source_reference": website + "/contact",
        "public_business_context": True,
        "business_relevance_score": 0.9,
        "unsubscribe_functional": True,
    }


@pytest.mark.parametrize(
    ("website", "country", "expected"),
    [
        ("https://example.de", "DE", "DE"),
        ("https://example.nl", "NL", "NL"),
        ("https://example.se", "SE", "SE"),
        ("https://example.dk", "DK", "DK"),
        ("https://example.fi", "FI", "FI"),
        ("https://example.ie", "IE", "IE"),
        ("https://example.fr", "FR", "FR"),
        ("https://example.it", "IT", "IT"),
        ("https://example.es", "ES", "ES"),
        ("https://example.pl", "PL", "PL"),
        ("https://example.co.uk", "UK", "UK"),
    ],
)
def test_country_code_tld_detection(website, country, expected):
    lead = _base(website, country)
    assert detect_country_code(lead) == expected
    assert detect_jurisdiction(lead) == ("UK" if expected == "UK" else "EU")


def test_uk_co_uk_is_not_routed_to_eu():
    lead = _base("https://example.co.uk", "UK")
    assert detect_country_code(lead) == "UK"
    assert detect_jurisdiction(lead) == "UK"


def test_conflicting_country_metadata_and_tld_fail_closed():
    lead = _base("https://example.co.uk", "DE")
    assert detect_country_code(lead) == "UNKNOWN"
    assert detect_jurisdiction(lead) == "GLOBAL"


def test_france_requires_explicit_consent():
    with pytest.raises(PermissionGateError, match="EU_CONSENT_REQUIRED:FR"):
        verify_permission(_base("https://example.fr", "FR"))


def test_germany_requires_case_specific_uwg7_evidence():
    with pytest.raises(PermissionGateError, match="DE_UWG7_CASE_SPECIFIC_PRESUMED_CONSENT_NOT_DOCUMENTED"):
        verify_permission(_base("https://example.de", "DE"))


def test_netherlands_requires_documented_existing_customer_soft_opt_in():
    with pytest.raises(PermissionGateError, match="EU_SOFT_OPT_IN_CONDITIONS_NOT_DOCUMENTED:NL"):
        verify_permission(_base("https://example.nl", "NL"))


def test_germany_case_specific_route_passes_only_with_documented_evidence():
    lead = {
        **_base("https://example.de", "DE"),
        "legal_basis": "de_uwg7_case_specific_presumed_consent",
        "eu_de_uwg7_presumed_consent_verified": True,
        "eu_exception_evidence_url": "https://example.de/legal",
        "corporate_subscriber_verified": True,
        "business_role_relevance_confirmed": True,
    }
    compliant, jurisdiction, _, reason = evaluate_compliance(lead)
    assert compliant is True
    assert jurisdiction == "EU"
    assert reason == ""


def test_soft_opt_in_route_passes_only_with_existing_customer_evidence():
    lead = {
        **_base("https://example.nl", "NL"),
        "legal_basis": "eu_existing_customer_soft_opt_in",
        "eu_soft_opt_in_verified": True,
        "eu_existing_customer": True,
        "eu_similar_products_or_services": True,
        "eu_soft_opt_in_evidence_url": "https://example.nl/customer-terms",
    }
    compliant, jurisdiction, _, reason = evaluate_compliance(lead)
    assert compliant is True
    assert jurisdiction == "EU"
    assert reason == ""


def test_france_country_specific_rule_rejects_non_consent_basis():
    lead = {
        **_base("https://example.fr", "FR"),
        "legal_basis": "legitimate_interest",
        "business_relevance_score": 0.9,
    }
    compliant, jurisdiction, _, reason = evaluate_compliance(lead)
    assert compliant is False
    assert jurisdiction == "EU"
    assert "Explicit consent" in reason



def test_seed_country_used_when_client_country_is_global_placeholder():
    lead = {
        **_base("https://example.com", "DE"),
        "client_country": "GLOBAL",
    }
    assert detect_country_code(lead) == "DE"
    assert detect_jurisdiction(lead) == "EU"
