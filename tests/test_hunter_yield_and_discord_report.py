import dns.resolver

from core import hunter_discovery
from core.discord_notifier import build_production_sales_cycle_report
from core.outbound_dispatcher import email_hash
from core.sales_orchestrator import verify_domain_mx


class FakeDB:
    def __init__(self):
        self.leads = []
    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table in ("suppression_list", "outbound_delivery_ledger"):
            return []
        if table == "platform_leads" and method == "POST":
            row = {**body, "id": str(len(self.leads) + 1)}
            self.leads.append(row)
            return [row]
        return []


class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        if domain.endswith(".invalid"):
            raise dns.resolver.NoAnswer()
        return [type("MX", (), {"exchange": "mx.mailhost.test."})()]


def test_overpass_direct_no_website_business_is_extracted():
    engine = hunter_discovery.HunterDiscoveryEngine(db=FakeDB(), env={"ENABLE_AUTONOMOUS_OUTREACH": "true"})
    result = engine._extract({
        "url": "", "title": "Local Clinic", "email": "contact@clinic.co.uk",
        "source": "overpass_direct", "public_listing": True,
        "commercial_without_website": True, "country": "US",
        "business_category": "medical_dental", "employee_count": 5,
    })
    assert len(result) == 1
    assert result[0]["company"] == "Local Clinic"
    assert result[0]["tier_key"] == "starter"
    assert result[0]["price_range_usd"] == [1000, 1500]


def test_media_news_domain_filter_removes_all_requested_hosts_before_counts(caplog):
    expected = {
        "dailymail.co.uk", "forbes.com", "healthline.com", "bbc.com",
        "bbc.co.uk", "cnn.com", "nytimes.com", "nypost.com", "theguardian.com",
        "reuters.com", "bloomberg.com", "huffpost.com", "buzzfeed.com",
        "vice.com", "medium.com", "wikipedia.org", "reddit.com",
        "youtube.com", "facebook.com", "twitter.com", "instagram.com",
        "linkedin.com", "tiktok.com",
    }
    assert set(hunter_discovery.MEDIA_NEWS_DOMAINS) == expected
    rows = [
        {"url": f"https://www.{domain}/article", "title": domain}
        for domain in sorted(expected)
    ]
    rows.extend([
        {"url": "https://news.bbc.co.uk/story", "title": "BBC subdomain"},
        {"url": "https://clinic.example/contact", "title": "Clinic"},
    ])
    with caplog.at_level("INFO"):
        filtered = hunter_discovery._filter_media_news_sources(rows)
    assert [row["title"] for row in filtered] == ["Clinic"]
    assert "[SOURCE FILTER] removed 24 media/social domains" in caplog.text


def test_discovery_sources_drop_known_editorial_publishers():
    engine = hunter_discovery.HunterDiscoveryEngine(db=FakeDB(), env={})
    batches = iter([
        [
            {"url": "https://www.forbes.com/article", "title": "Forbes article", "source": "duckduckgo"},
            {"url": "https://clinic.example", "title": "Clinic Example", "source": "duckduckgo"},
        ],
        [],
        [],
    ])
    engine._ddg = lambda query: next(batches, [])
    results = engine._sources()
    assert [row["title"] for row in results] == ["Clinic Example"]


def test_extractor_rejects_editorial_publisher_before_crawling():
    def unexpected_fetch(url, *, timeout):
        raise AssertionError("publisher domain must be rejected before crawling")

    engine = hunter_discovery.HunterDiscoveryEngine(
        db=FakeDB(), env={}, http_get=unexpected_fetch
    )
    assert engine._extract({
        "url": "https://healthline.com", "title": "Healthline",
        "source": "duckduckgo",
    }) == []
    assert engine._last_extract_rejections == ["NON_BUSINESS_PUBLISHER"]


def test_mailto_parser_drops_privacy_role_and_blocklisted_enterprise():
    html = r"\u003edpa@asana.com"
    # DPA is a privacy mailbox and Asana is an explicitly blocked enterprise.
    assert hunter_discovery.DomainContactCrawler.extract_emails(html) == []


def test_mailto_parser_extracts_clean_addresses_and_removes_query():
    html = (
        '<a href="mailto:info%40clinic.example?subject=Inquiry">Email</a>'
        '<a href="mailto:contact@logistics.example?subject=Quote&body=Hello">Contact</a>'
    )
    assert hunter_discovery.DomainContactCrawler.extract_emails(html) == [
        "info@clinic.example", "contact@logistics.example"
    ]


def test_discord_report_uses_compact_professional_format_and_website_link():
    report = build_production_sales_cycle_report({
        "run_id": "test-run", "status": "PARTIAL", "discovered": 4,
        "qualified": 2, "staged": 2, "sent": 1, "revenue": "0.00",
        "passed_li": 1, "passed_consent": 1, "passed_canspam": 1,
        "mx_verified": 2, "inspected": 5, "eligible": 1,
        "resend_ids": ["re_test_123"], "queue_total": 44,
        "queue_ready": 2, "queue_pending": 36,
        "top_rejections": "• UNKNOWN_JURISDICTION: 3",
    })
    assert report["embeds"] == []
    content = report["content"]
    assert "Ummehiba Agency — Sales Cycle Report" in content
    assert "https://ummehiba-agency-hq.vercel.app" in content
    assert "**Run:** `test-run` | **Status:** PARTIAL" in content
    for expected in (
        "Discovered: 4", "Qualified: 2", "Staged: 2", "Emails Sent: 1",
        "Legitimate Interest: 1", "Consent: 1", "CAN-SPAM: 1",
        "MX Verified: 2", "Inspected: 5", "Eligible: 1",
        "re_test_123", "Total Records: 44", "Ready: 2", "Pending: 36",
        "UNKNOWN_JURISDICTION: 3",
    ):
        assert expected in content


def test_discord_report_uses_ready_candidate_count_when_explicit_counts_absent():
    report = build_production_sales_cycle_report({
        "run_id": "queue-count-test",
        "status": "PARTIAL",
        "candidate_queue": 3,
        "research_queue_size": 80,
        "pending_review_count": 60,
    })
    assert "Qualified: 3" in report["content"]
    assert "Ready: 3" in report["content"]
    assert "Total Records: 80" in report["content"]
    assert "Pending: 60" in report["content"]


def test_discord_report_counts_only_confirmed_payments_as_revenue():
    report = build_production_sales_cycle_report({
        "run_id": "revenue-test",
        "status": "PARTIAL",
        "revenue": "9999.00",
        "payment_events": [
            {"status": "PAID_CONFIRMED", "amount_usd": 199, "payment_id": "tx-paid"},
            {"status": "PENDING", "amount_usd": 500, "payment_id": "tx-pending"},
        ],
    })
    assert "Revenue: $199.0" in report["content"]
    assert "9999.00" not in report["content"]


def test_crawler_stages_two_mock_commercial_leads_with_mx_and_price_floor(monkeypatch):
    db = FakeDB()
    pages = {
        "clinic.co.uk": '<footer><a href="mailto:contact@clinic.co.uk?subject=Booking">Contact</a></footer>',
        "dental.co.uk": '<a href="mailto:info@dental.co.uk?subject=Appointments">Email</a>',
    }
    def http_get(url, *, timeout):
        host = url.split("/")[2]
        return pages.get(host, "")
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=db, env={"ENABLE_AUTONOMOUS_OUTREACH": "true"}, http_get=http_get
    )
    engine.CATALOG_BUDGET_SECONDS = 45
    monkeypatch.setattr(engine, "_sources", lambda: [
        {"url": "https://clinic.co.uk", "title": "Clinic Example", "country": "UK",
         "source": "seed_catalog", "public_listing": True, "business_category": "medical_dental", "employee_count": 5},
        {"url": "https://dental.co.uk", "title": "Dental Example", "country": "US",
         "source": "seed_catalog", "public_listing": True, "business_category": "medical_dental", "employee_count": 5},
    ])
    monkeypatch.setattr(engine, "_catalog_results", lambda: [])
    def stage(candidate, *, db, env):
        mx = verify_domain_mx(candidate["email"], resolver=FakeResolver())
        assert mx
        row = {
            "canonical_email": candidate["email"],
            "recipient_hash": email_hash(candidate["email"]),
            "mx_verified": True,
            "recommended_quote_usd": 2500,
            "status": "READY_FOR_DISPATCH",
        }
        db.request("platform_leads", method="POST", body=row)
        return {"lead": row, "mx_hosts": mx}
    monkeypatch.setattr(hunter_discovery, "stage_candidate_lead", stage)
    result = engine.discover_and_stage_candidates(target_count=2)
    assert result["staged"] == 2
    assert len(db.leads) == 2
    assert all(row["mx_verified"] for row in db.leads)
    assert all(row["recommended_quote_usd"] >= 1000 for row in db.leads)
    assert all(row["status"] == "READY_FOR_DISPATCH" for row in db.leads)


def test_discord_report_plain_text_contract_replaces_legacy_lead_embeds():
    report = build_production_sales_cycle_report({
        "run_id": "links-test",
        "status": "PARTIAL",
        "discovered": 4,
        "qualified": 0,
        "staged": 1,
        "sent": 0,
        "rejection_breakdown": {"CORPORATE_SUBSCRIBER_NOT_VERIFIED": 1},
        "staged_leads": [{
            "business": "ABC Corp Ltd",
            "website": "https://abc.example",
            "source_url": "https://abc.example/contact",
            "email": "info@abc.example",
            "jurisdiction": "UK",
            "legal_basis": "legitimate_interest_pecr",
        }],
        "rejected_leads": [{
            "business": "Rejected Ltd",
            "website": "https://rejected.example",
            "reason": "CORPORATE_SUBSCRIBER_NOT_VERIFIED",
        }],
    })
    assert report["embeds"] == []
    content = report["content"]
    assert "Run:** `links-test`" in content
    assert "Discovered: 4" in content
    assert "Staged: 1" in content
    assert "Emails Sent: 0" in content
    assert "CORPORATE_SUBSCRIBER_NOT_VERIFIED: 1" in content
    assert "https://ummehiba-agency-hq.vercel.app" in content

