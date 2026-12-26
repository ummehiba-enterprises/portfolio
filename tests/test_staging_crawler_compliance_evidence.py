from __future__ import annotations

from core.hunter_discovery import DomainContactCrawler, _infer_role_relevance
import core.sales_orchestrator as sales


def test_crawler_extracts_contact_about_and_legal_entity_evidence_for_five_sites():
    for index in range(5):
        domain = f"example{index}.co.uk"

        def fake_get(url, timeout=1.5, domain=domain):
            return (
                f"<html><title>Example {index} Limited</title><body>"
                f"Example {index} Limited provides business services. "
                f"Company No: 12345{index:03d}. Contact: info@{domain}"
                "</body><footer>Registered office. Example Limited</footer></html>"
            )

        crawler = DomainContactCrawler(fake_get)
        emails = crawler.crawl("https://" + domain)
        evidence = crawler.last_evidence
        assert f"info@{domain}" in emails
        assert evidence["pages_crawled"] >= 5
        assert evidence["publicly_published"] is True
        assert f"info@{domain}" in evidence["published_emails"]
        assert evidence["legal_entity_text_verified"] is True
        assert evidence["registration_numbers"]
        assert evidence["contact_page_urls"]
        assert evidence["about_page_urls"]


def test_role_relevance_requires_published_contact_and_no_objection_evidence():
    ok, evidence = _infer_role_relevance(
        {"url": "https://clinic.example/contact", "niche": "medical_dental"},
        {
            "domain": "clinic.example",
            "contact_page_urls": ["https://clinic.example/contact"],
            "published_emails": ["contact@clinic.example"],
            "publicly_published": True,
            "no_unsolicited_statement": True,
        },
        email="contact@clinic.example",
    )
    assert ok is True
    assert evidence["category_match"] is True
    assert evidence["source_url"] == "https://clinic.example/contact"

    blocked, _ = _infer_role_relevance(
        {"url": "https://clinic.example/contact", "niche": "medical_dental"},
        {
            "domain": "clinic.example",
            "contact_page_urls": ["https://clinic.example/contact"],
            "published_emails": ["contact@clinic.example"],
            "publicly_published": True,
            "no_unsolicited_statement": False,
        },
        email="contact@clinic.example",
    )
    assert blocked is False

def test_stage_payload_includes_database_required_columns(monkeypatch):
    class FakeDB:
        def __init__(self):
            self.inserted = None
            self.inserted_rows = []

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if method == "POST" and table == "platform_leads":
                self.inserted = body
                self.inserted_rows.append(body)
                return [{"id": "lead-1"}]
            return []

    monkeypatch.setattr(sales, "verify_domain_mx", lambda email, resolver=None: ["mx.example"])
    monkeypatch.setattr(
        sales, "verify_permission",
        lambda candidate: {
            "legal_basis": "can_spam_compliant",
            "jurisdiction": "US",
            "consent_type": "not_required",
            "source_url": "https://example.com/contact",
            "opt_out_included": "true",
        },
    )
    db = FakeDB()
    result = sales.stage_candidate_lead(
        {
            "email": "sales@example.com",
            "company": "Example Ltd",
            "country": "US",
            "tier_key": "starter",
            "public_business_context": True,
            "business_relevance_score": 0.8,
            "source_reference": "https://example.com/contact",
            "website": "https://example.com",
        },
        db=db,
        env={
            "UNSUBSCRIBE_HMAC_SECRET": "x" * 40,
            "GITHUB_RUN_ID": "987654",
        },
    )
    assert result["lead"]["id"] == "lead-1"
    assert db.inserted["platform"] == "b2b_outreach"
    assert db.inserted["contact_hints"]["legal_basis"] == "can_spam_compliant"
    assert db.inserted["contact_hints"]["source_url"] == "https://example.com/contact"
    assert db.inserted["job_id"] == "987654:" + sales.email_hash("sales@example.com")

    second = sales.stage_candidate_lead(
        {
            "email": "support@example.com",
            "company": "Example Ltd",
            "country": "US",
            "tier_key": "starter",
            "public_business_context": True,
            "business_relevance_score": 0.8,
            "source_reference": "https://example.com/contact",
            "website": "https://example.com",
        },
        db=db,
        env={
            "UNSUBSCRIBE_HMAC_SECRET": "x" * 40,
            "GITHUB_RUN_ID": "987654",
        },
    )
    assert second["lead"]["id"] == "lead-1"
    assert db.inserted_rows[1]["job_id"] != db.inserted_rows[0]["job_id"]


def test_direct_directory_email_lead_still_runs_website_crawler():
    from core.hunter_discovery import HunterDiscoveryEngine

    def fake_get(url, timeout=1.5):
        return (
            "<html><body>Clinic business services and online booking. "
            "Contact: contact@clinic.au."
            "</body><footer>Contact us</footer></html>"
        )

    engine = HunterDiscoveryEngine(
        db=object(),
        env={"UNSUBSCRIBE_HMAC_SECRET": "x" * 40},
        http_get=fake_get,
    )
    candidates = engine._extract(
        {
            "source": "overpass_direct",
            "email": "contact@clinic.au", "business_category": "medical_dental", "industry": "medical_dental", "employee_count": 5,
            "url": "https://clinic.au",
            "title": "Clinic",
            "country": "AU",
            "niche": "medical_dental",
            "public_listing": True,
            "source_reference": "https://www.openstreetmap.org/node/123",
        }
    )
    assert candidates
    assert candidates[0]["website_crawl_evidence"]["pages_crawled"] >= 5
    assert engine.crawler_pages >= 5
    assert candidates[0]["email"] == "contact@clinic.au"
    assert candidates[0]["publicly_published"] is True
    assert candidates[0]["business_role_relevance_confirmed"] is True
    assert candidates[0]["source_reference"].startswith("https://clinic.au/")


def test_uk_website_entity_evidence_requires_domain_and_company_name_match(monkeypatch):
    from core.lead_gatekeeper import verify_corporate_subscriber

    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    candidate = {
        "email": "info@example.co.uk",
        "country": "UK",
        "website": "https://example.co.uk",
        "company": "Example",
        "website_crawl_evidence": {
            "domain": "example.co.uk",
            "legal_entity_markers": ["limited"],
            "registration_numbers": ["12345678"],
            "legal_entity_name": "Example Limited",
            "contact_page_urls": ["https://example.co.uk/contact"],
        },
    }
    ok, reason = verify_corporate_subscriber(candidate)
    assert ok is True
    assert reason == "OFFICIAL_WEBSITE_LEGAL_ENTITY_DECLARATION"
    assert candidate["corporate_subscriber_verified"] is True

    candidate["website"] = "https://unrelated.co.uk"
    ok, _ = verify_corporate_subscriber(candidate)
    assert ok is False


def test_discovery_result_reports_mx_verified_successes(monkeypatch):
    import core.hunter_discovery as hunter

    class FakeDB:
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            return []

    engine = hunter.HunterDiscoveryEngine(
        db=FakeDB(),
        env={"ENABLE_AUTONOMOUS_OUTREACH": "true"},
    )
    candidate = {
        "email": "sales@example.com",
        "company": "Example",
        "source": "unit_test",
        "source_reference": "https://example.com/contact",
    }
    monkeypatch.setattr(engine, "_sources", lambda: [{"url": "https://example.com", "source": "unit_test"}])
    monkeypatch.setattr(engine, "_extract", lambda result: [candidate])
    monkeypatch.setattr(hunter, "persist_research_prospects", lambda db, rows: 0)
    monkeypatch.setattr(hunter, "purge_junk_domains", lambda db: 0)
    monkeypatch.setattr(hunter, "record_gate_decision", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        hunter, "stage_candidate_lead",
        lambda *args, **kwargs: {"permission_audit": {"legal_basis": "can_spam_compliant"}},
    )

    result = engine.discover_and_stage_candidates(target_count=1)
    assert result["staged"] == 1
    assert result["mx_verified"] == 1
    assert result["crawler_pages"] == 0
    assert result["contacts_extracted"] == 1


def test_run_telemetry_persists_reported_mx_verification_count():
    from scripts.run_sales_engine import _persist_telemetry

    class FakeDB:
        def __init__(self):
            self.row = None

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "outbound_delivery_ledger":
                return []
            self.row = body
            return [{"run_id": body["run_id"]}]

    db = FakeDB()
    ok = _persist_telemetry(
        db,
        {
            "run_id": "test-run",
            "discovered": 8,
            "staged": 2,
            "rejected": 6,
            "mx_verified": 5,
            "cold_sent": 0,
            "replies_sent": 0,
            "status": "PARTIAL",
        },
    )
    assert ok is True
    assert db.row["mx_verified_count"] == 5


def test_crawler_extracts_case_insensitive_global_legal_entity_and_registration_markers():
    def fake_get(url, timeout=1.5):
        return (
            "<html><head><title>Wise</title></head><body>"
            "<div>WISE PAYMENTS LIMITED</div>"
            "<footer>Registered Office: London. Company No: 07209813</footer>"
            "<p>ABN: 12 345 678 901 ACN: 123 456 789</p>"
            "</body></html>"
        )

    crawler = DomainContactCrawler(fake_get)
    crawler.crawl("https://wise.com")
    evidence = crawler.last_evidence
    assert evidence["legal_entity_text_verified"] is True
    assert any("limited" in marker.lower() for marker in evidence["legal_entity_markers"])
    assert evidence["registration_numbers"]
    assert evidence["proof_urls"]


def test_crawler_recognizes_us_legal_forms_case_insensitively():
    def fake_get(url, timeout=1.5):
        return "<html><body>Example llc. ACME, INC. Registered office: Main St.</body></html>"

    crawler = DomainContactCrawler(fake_get)
    crawler.crawl("https://example.com")
    markers = " ".join(crawler.last_evidence["legal_entity_markers"]).lower()
    assert "llc" in markers
    assert "inc" in markers


def test_au_role_relevance_accepts_relevant_software_category_with_public_official_contact():
    ok, evidence = _infer_role_relevance(
        {"url": "https://software.example/contact", "niche": "software_development"},
        {
            "domain": "software.example",
            "contact_page_urls": ["https://software.example/contact"],
            "published_emails": ["hello@software.example"],
            "publicly_published": True,
            "no_unsolicited_statement": True,
        },
        email="hello@software.example",
    )
    assert ok is True
    assert evidence["category_match"] is True


def test_stage_persists_website_crawl_evidence_for_dispatcher_revalidation(monkeypatch):
    class FakeDB:
        def __init__(self):
            self.inserted = None
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if method == "POST" and table == "platform_leads":
                self.inserted = body
                return [{"id": "lead-evidence"}]
            return []

    evidence = {
        "domain": "example.co.uk",
        "legal_entity_markers": ["limited"],
        "registration_numbers": ["12345678"],
        "legal_entity_name": "Example Limited",
        "contact_page_urls": ["https://example.co.uk/contact"],
        "pages_crawled": 6,
    }
    monkeypatch.setattr(sales, "verify_domain_mx", lambda email, resolver=None: ["mx.example"])
    monkeypatch.setattr(sales, "verify_permission", lambda candidate: {
        "legal_basis": "legitimate_interest_pecr",
        "jurisdiction": "UK",
        "email_type": "corporate_generic",
        "source_url": "https://example.co.uk/contact",
        "opt_out_included": "true",
        "lia_recorded": "true",
        "lia_purpose": "B2B software development outreach",
        "lia_necessity": "Publicly listed business contact",
        "lia_balancing": "Single email, opt-out included",
        "legal_basis": "legitimate_interest_pecr",
    })
    db = FakeDB()
    sales.stage_candidate_lead(
        {
            "email": "info@example.co.uk", "company": "Example",
            "country": "UK", "tier_key": "starter",
            "public_business_context": True, "business_relevance_score": 0.8,
            "source_reference": "https://example.co.uk/contact",
            "website": "https://example.co.uk",
            "website_crawl_evidence": evidence,
            "corporate_subscriber_verified": True,
            "lia_purpose": "B2B software development outreach",
            "lia_necessity": "Publicly listed business contact",
            "lia_balancing": "Single email, opt-out included",
            "legal_basis": "legitimate_interest_pecr",
        },
        db=db,
        env={"UNSUBSCRIBE_HMAC_SECRET": "x" * 40, "GITHUB_RUN_ID": "987655"},
    )
    assert db.inserted["contact_hints"]["website_crawl_evidence"] == evidence
