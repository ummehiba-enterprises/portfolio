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
        "url": "", "title": "Local Clinic", "email": "contact@clinic.example",
        "source": "overpass_direct", "public_listing": True,
        "commercial_without_website": True, "country": "US",
    })
    assert len(result) == 1
    assert result[0]["company"] == "Local Clinic"
    assert result[0]["tier_key"] == "starter"
    assert result[0]["price_range_usd"] == [1000, 1500]


def test_mailto_parser_extracts_clean_addresses_and_removes_query():
    html = (
        '<a href="mailto:info%40clinic.example?subject=Inquiry">Email</a>'
        '<a href="mailto:sales@logistics.example?subject=Quote&body=Hello">Sales</a>'
    )
    assert hunter_discovery.DomainContactCrawler.extract_emails(html) == [
        "info@clinic.example", "sales@logistics.example"
    ]


def test_discord_report_has_thirteen_stage_structure_and_eight_agent_health():
    report = build_production_sales_cycle_report({
        "run_id": "test-run", "status": "PARTIAL", "discovered": 4, "rejected": 1,
        "staged": 3, "mx_verified": 3, "cold_sent": 0, "replies_sent": 0,
        "suppressed": 0, "duplicates_dropped": 1,
        "agents": {name: "OK" for name in ("Scout", "Crawler", "Gatekeeper", "Strategist", "Copywriter", "Sentinel", "Closer", "Settlement","Booster","Catalyst")},
        "stages": {"stage_" + str(i): "HEALTHY" for i in range(1, 14)},
        "payment_events": [{"status": "PAID_CONFIRMED", "amount_usd": 199, "payment_id": "tx-123"}],
    })
    embed = report["embeds"][0]
    assert embed["title"] == "📊 [PRODUCTION SALES CYCLE REPORT]"
    fields = embed["fields"]
    assert len(fields) == 15
    names = {field["name"] for field in fields}
    for name in ("🏹 Hunter Discovery", "⚖️ Lawful Basis", "Rejection breakdown", "🛡️ Scraper Gate", "📊 Strategist & Pricing",
                 "✍️ Copywriter & Dispatch", "🤝 Closer & Negotiation", "💰 Settled Revenue"):
        assert name in names
    assert "10-Agent Health" in names
    assert "📊 RESEARCH QUEUE" in names
    assert "🚦 Dispatch diagnostics" in names
    health = next(x["value"] for x in fields if x["name"] == "10-Agent Health")
    for name in ("Scout", "Crawler", "Gatekeeper", "Strategist", "Copywriter", "Sentinel", "Closer", "Settlement","Booster","Catalyst"):
        assert name + ": OK" in health
    assert "UNKNOWN" not in health
    stage_field = next(x["value"] for x in fields if x["name"] == "13-Stage Pipeline")
    assert all("Stage {0:02d}: HEALTHY".format(i) in stage_field for i in range(1, 14))
    revenue = next(x["value"] for x in fields if x["name"] == "💰 Settled Revenue")
    assert "$199.00" in revenue and "tx-123" in revenue


def test_crawler_stages_two_mock_commercial_leads_with_mx_and_price_floor(monkeypatch):
    db = FakeDB()
    pages = {
        "clinic.example": '<footer><a href="mailto:contact@clinic.example?subject=Booking">Contact</a></footer>',
        "dental.example": '<a href="mailto:info@dental.example?subject=Appointments">Email</a>',
    }
    def http_get(url, *, timeout):
        host = url.split("/")[2]
        return pages.get(host, "")
    engine = hunter_discovery.HunterDiscoveryEngine(
        db=db, env={"ENABLE_AUTONOMOUS_OUTREACH": "true"}, http_get=http_get
    )
    engine.CATALOG_BUDGET_SECONDS = 45
    monkeypatch.setattr(engine, "_sources", lambda: [
        {"url": "https://clinic.example", "title": "Clinic Example", "country": "UK",
         "source": "seed_catalog", "public_listing": True},
        {"url": "https://dental.example", "title": "Dental Example", "country": "US",
         "source": "seed_catalog", "public_listing": True},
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


def test_discord_report_renders_clickable_staged_and_rejected_lead_links():
    report = build_production_sales_cycle_report({
        "run_id": "links-test",
        "status": "PARTIAL",
        "staged": 1,
        "staged_leads": [{
            "business": "ABC Corp Ltd",
            "website": "https://abc.example",
            "source_url": "https://abc.example/contact",
            "email": "info@abc.example",
            "jurisdiction": "UK (PECR)",
            "legal_basis": "legitimate_interest_pecr",
            "tier": "Custom Enterprise",
            "crawler_evidence_captured": True,
        }],
        "rejected_leads": [{
            "business": "Rejected Ltd",
            "website": "https://rejected.example",
            "reason": "CORPORATE_SUBSCRIBER_NOT_VERIFIED",
        }],
        "websites_crawled": 3,
        "crawler_pages": 5,
        "crawler_evidence_count": 1,
        "pending_review_count": 36,
        "contacts_extracted": 2,
        "research_queue_size": 44,
        "candidate_queue": 1,
        "queue_diagnostics": {"eligible": 1, "permission_rejected": 2},
        "dispatch_errors": ["RESEND_TEST_NOT_RUN"],
        "resend_message_ids": ["re_test_message_id"],
    })
    fields = {item["name"]: item["value"] for item in report["embeds"][0]["fields"]}
    assert "[https://abc.example](https://abc.example)" in fields["🟢 STAGED LEAD #1"]
    assert "[Open source](https://abc.example/contact)" in fields["🟢 STAGED LEAD #1"]
    assert "info@abc.example" in fields["🟢 STAGED LEAD #1"]
    assert "[https://rejected.example](https://rejected.example)" in fields["🔴 REJECTED LEADS (first 10)"]
    assert "Total records: 44" in fields["📊 RESEARCH QUEUE"]
    assert "Websites crawled: 3" in fields["📊 RESEARCH QUEUE"]
    assert "Crawler pages: 5" in fields["📊 RESEARCH QUEUE"]
    assert "Pending review: 36" in fields["📊 RESEARCH QUEUE"]
    assert "re_test_message_id" in fields["🚦 Dispatch diagnostics"]
