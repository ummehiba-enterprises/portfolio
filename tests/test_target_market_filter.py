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


def test_strong_fit_startup_with_unknown_size_remains_qualified_for_separate_legal_gates():
    result = evaluate_target_market({"company": "SaaS Startup", "industry": "startup"})
    assert result["target_score"] == "medium"
    assert result["target_match"] is True
    assert result["target_hard_block"] is False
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


def test_major_enterprise_domains_are_blocked():
    for domain in ("asana.com", "mail.asana.com", "octopus.energy", "myob.com"):
        result = evaluate_target_market({
            "company": domain, "website": "https://" + domain,
            "industry": "software startup", "employee_count": 20,
        })
        assert result["target_hard_block"] is True
        assert "BLOCKLISTED_MAJOR_ENTERPRISE" in result["target_reasons"]


def test_outreach_mailbox_policy_allows_only_owner_and_business_roles():
    from core.lead_gatekeeper import is_eligible_outreach_mailbox

    for email in ("owner@smallco.com", "founder@smallco.com", "director@smallco.com",
                  "info@smallco.com", "hello@smallco.com", "contact@smallco.com",
                  "contact2@smallco.com"):
        assert is_eligible_outreach_mailbox(email) is True
    for email in ("x@mail.asana.com", "no-reply@smallco.com", "billing@smallco.com",
                  "accountsanz@smallco.com", "invoice@smallco.com",
                  "remittance@smallco.com", "support@smallco.com"):
        assert is_eligible_outreach_mailbox(email) is False


def test_employee_band_requires_verified_one_to_fifty():
    for count in (1, 50):
        result = evaluate_target_market({
            "company": "Local Clinic", "industry": "clinic", "employee_count": count,
        })
        assert result["target_match"] is True
    for count in (0, 51, 100):
        result = evaluate_target_market({
            "company": "Local Clinic", "industry": "clinic", "employee_count": count,
        })
        assert result["target_match"] is False


def test_crawler_records_only_explicit_employee_count_evidence():
    from core.hunter_discovery import DomainContactCrawler

    crawler = DomainContactCrawler(lambda _url, timeout=None: "<p>Our team of 10 employees supports local clinics.</p>")
    crawler.crawl("https://smallclinic.com")
    assert crawler.last_evidence["employee_count"] == 10
    assert crawler.last_evidence["employee_count_evidence"] == [10]


def test_conflicting_employee_count_statements_fail_closed():
    from core.hunter_discovery import DomainContactCrawler

    crawler = DomainContactCrawler(lambda _url, timeout=None: "<p>Team of 10 employees. We now have 75 staff.</p>")
    crawler.crawl("https://smallclinic.com")
    assert crawler.last_evidence["employee_count"] is None
    assert crawler.last_evidence["employee_count_evidence"] == [10, 75]
