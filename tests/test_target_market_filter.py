"""CMD-86 target-market filter regression tests."""
from core.lead_gatekeeper import evaluate_target_market


def test_small_restaurant_is_high_priority():
    result = evaluate_target_market({"company": "Local Cafe", "industry": "restaurant", "employee_count": 18})
    assert result["target_score"] == "high"
    assert result["target_match"] is True
    assert result["employee_size_status"] == "target"


def test_company_with_100_plus_employees_is_blocked():
    result = evaluate_target_market({"company": "Large Clinic", "industry": "clinic", "employee_count": 150})
    assert result["target_hard_block"] is True
    assert "EMPLOYEES_100_PLUS" in result["target_reasons"]


def test_company_outside_1_to_50_target_band_is_blocked():
    result = evaluate_target_market({"company": "Regional Gym", "industry": "gym", "employee_count": 75})
    assert result["target_hard_block"] is True
    assert "EMPLOYEES_OUTSIDE_TARGET_BAND" in result["target_reasons"]


def test_major_bank_is_blocked_even_without_size_data():
    result = evaluate_target_market({"company": "Starling Bank", "website": "https://www.starlingbank.com", "industry": "bank"})
    assert result["target_hard_block"] is True
    assert "BLOCKLISTED_MAJOR_ENTERPRISE" in result["target_reasons"]
    assert "EXCLUDED_INDUSTRY" in result["target_reasons"]


def test_verified_revenue_over_five_million_is_blocked():
    result = evaluate_target_market({"company": "Local Retailer", "industry": "retail store", "annual_revenue_usd": 5_500_000})
    assert result["target_hard_block"] is True
    assert "REVENUE_5M_PLUS" in result["target_reasons"]


def test_public_company_is_blocked():
    result = evaluate_target_market({"company": "Listed Retail Group", "industry": "retail store", "publicly_traded": True})
    assert result["target_hard_block"] is True
    assert "PUBLICLY_TRADED_COMPANY" in result["target_reasons"]


def test_startup_with_unknown_size_is_review_only_not_send_eligible():
    result = evaluate_target_market({"company": "SaaS Startup", "industry": "startup"})
    assert result["target_score"] == "low"
    assert result["target_match"] is False
    assert result["target_hard_block"] is True
    assert "EMPLOYEE_COUNT_UNVERIFIED" in result["target_reasons"]
    assert result["employee_size_status"] == "unknown"


def test_university_is_low_priority_and_not_a_target():
    result = evaluate_target_market({"company": "City University", "industry": "university"})
    assert result["target_score"] == "low"
    assert result["target_match"] is False


def test_revenue_is_parsed_from_explicit_public_text():
    result = evaluate_target_market({"company": "Local Cafe", "industry": "restaurant", "about_text": "Annual revenue of $6.2 million"})
    assert result["annual_revenue_usd"] == 6_200_000
    assert result["target_hard_block"] is True
