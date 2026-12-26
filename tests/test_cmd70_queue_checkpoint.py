import logging
import re

from core.cmd67_pipeline import process_researched_queue


class QueueDB:
    def __init__(self, rows):
        self.rows = rows
        self.flush_count = 0
        self.queries = []

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if method == "GET":
            self.queries.append(query)
            match = re.search(r"(?:^|&)limit=(\d+)", query)
            return self.rows[:int(match.group(1))] if match else self.rows
        return [body] if method == "PATCH" else []

    def flush(self):
        self.flush_count += 1


def test_queue_progress_checkpoints_every_ten_records_and_flushes(caplog):
    db = QueueDB([
        {"id": str(index), "status": "RESEARCHED", "domain": ""}
        for index in range(25)
    ])
    with caplog.at_level(logging.INFO):
        result = process_researched_queue(db, {}, limit=50, http_get=lambda _url: "")

    checkpoints = [record.getMessage() for record in caplog.records if "[CHECKPOINT]" in record.getMessage()]
    assert len(checkpoints) == 2
    assert "processed=10" in checkpoints[0]
    assert "processed=20" in checkpoints[1]
    assert "db_writes=flushed" in checkpoints[0]
    assert db.flush_count == 2
    assert result["processed"] == 20
    assert any("limit=20" in query for query in db.queries)


def test_queue_enrichment_error_logs_operation_and_actual_safe_message(monkeypatch, caplog):
    import core.cmd67_pipeline as pipeline

    class BrokenCrawler:
        last_evidence = {}
        def __init__(self, _http_get, *, deadline=None):
            pass
        def crawl(self, _domain):
            raise RuntimeError("provider returned diagnostic failure")

    monkeypatch.setattr(pipeline, "DomainContactCrawler", BrokenCrawler)
    db = QueueDB([{"id": "row-1", "status": "RESEARCHED", "domain": "example.test"}])
    with caplog.at_level(logging.WARNING):
        result = process_researched_queue(db, {}, limit=1, http_get=lambda _url: "")

    message = " ".join(record.getMessage() for record in caplog.records)
    assert "operation=crawl_public_contact_pages" in message
    assert "error_type=RuntimeError" in message
    assert "provider returned diagnostic failure" in message
    assert "record_id=row-1" in message
    assert "domain=example.test" in message
    assert "traceback=" in message
    assert "BrokenCrawler" in message
    assert result["incomplete"] == 1



def test_queue_enrichment_uses_twenty_record_batch_and_sixty_second_deadline(monkeypatch, caplog):
    import core.cmd67_pipeline as pipeline

    observed = {}

    class DeadlineCrawler:
        last_evidence = {}
        def __init__(self, _http_get, *, deadline=None):
            observed["deadline"] = deadline
        def crawl(self, _domain):
            raise TimeoutError("crawler deadline reached")

    monkeypatch.setattr(pipeline, "DomainContactCrawler", DeadlineCrawler)
    db = QueueDB([{"id": "timeout-row", "status": "RESEARCHED", "domain": "example.test"}])
    with caplog.at_level(logging.WARNING):
        result = process_researched_queue(db, {}, limit=50, http_get=lambda _url: "")

    assert pipeline.BATCH_SIZE == 20
    assert pipeline.PER_RECORD_TIMEOUT == 60
    assert observed["deadline"] is not None
    assert "timeout after 60s" in " ".join(record.getMessage() for record in caplog.records)
    assert result["incomplete"] == 1
    assert result["processed"] == 1


def test_queue_lifecycle_requires_evidence_backed_au_role_relevance(monkeypatch):
    import core.cmd67_pipeline as pipeline

    class EvidenceCrawler:
        def __init__(self, _http_get, *, deadline=None):
            self.last_evidence = {}

        def crawl(self, _domain):
            self.last_evidence = {
                "domain": "example.au",
                "pages_crawled": 5,
                "contact_page_urls": ["https://example.au/contact"],
                "published_emails": ["info@example.au"],
                "no_unsolicited_statement": True,
            }
            return ["info@example.au"]

    class EvidenceDB:
        def __init__(self):
            self.row = {
                "id": "au-queue-1", "status": "RESEARCHED",
                "domain": "example.au", "website_url": "https://example.au",
                "business_name": "Example", "country": "AU", "niche": "unknown",
                "source_reference": "https://example.au/contact",
            }
            self.patches = []

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table != "prospect_research_queue":
                return []
            if method == "GET":
                return [dict(self.row)]
            if method == "PATCH":
                self.patches.append(dict(body or {}))
                self.row.update(body or {})
                return [dict(self.row)]
            return []

    monkeypatch.setattr(pipeline, "DomainContactCrawler", EvidenceCrawler)
    staged = []
    monkeypatch.setattr(
        pipeline, "stage_candidate_lead",
        lambda candidate, **kwargs: staged.append(dict(candidate)) or {
            "lead": {"id": "lead-1"}, "mx_hosts": ["mx.example.au"]
        },
    )
    db = EvidenceDB()
    result = pipeline.process_researched_queue(
        db, {"UNSUBSCRIBE_HMAC_SECRET": "x" * 40}, limit=1,
        http_get=lambda _url: "",
    )

    assert result["incomplete"] == 1
    assert result["ready"] == 0
    assert staged == []
    assert not any(patch.get("status") == "READY_FOR_DISPATCH" for patch in db.patches)


def test_queue_lifecycle_accepts_au_role_only_with_category_and_source_evidence(monkeypatch):
    import core.cmd67_pipeline as pipeline

    class EvidenceCrawler:
        def __init__(self, _http_get, *, deadline=None):
            self.last_evidence = {}

        def crawl(self, _domain):
            self.last_evidence = {
                "domain": "example.au",
                "pages_crawled": 5,
                "contact_page_urls": ["https://example.au/contact"],
                "published_emails": ["info@example.au"],
                "no_unsolicited_statement": True,
            }
            return ["info@example.au"]

    class EvidenceDB:
        def __init__(self):
            self.row = {
                "id": "au-queue-2", "status": "RESEARCHED",
                "domain": "example.au", "website_url": "https://example.au",
                "business_name": "Example", "country": "AU", "niche": "b2b_saas",
                "source_reference": "https://example.au/contact",
            }
            self.patches = []

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table != "prospect_research_queue":
                return []
            if method == "GET":
                return [dict(self.row)]
            if method == "PATCH":
                self.patches.append(dict(body or {}))
                self.row.update(body or {})
                return [dict(self.row)]
            return []

    monkeypatch.setattr(pipeline, "DomainContactCrawler", EvidenceCrawler)
    staged = []
    monkeypatch.setattr(
        pipeline, "stage_candidate_lead",
        lambda candidate, **kwargs: staged.append(dict(candidate)) or {
            "lead": {"id": "lead-2"}, "mx_hosts": ["mx.example.au"]
        },
    )
    db = EvidenceDB()
    result = pipeline.process_researched_queue(
        db, {"UNSUBSCRIBE_HMAC_SECRET": "x" * 40}, limit=1,
        http_get=lambda _url: "",
    )

    assert result["ready"] == 1
    assert len(staged) == 1
    assert staged[0]["business_role_relevance_confirmed"] is True
    assert staged[0]["business_role_relevance_evidence"]["category_match"] is True
    assert staged[0]["business_role_relevance_evidence"]["published_business_contact"] is True


def test_au_and_casl_revalidation_rejects_legacy_boolean_only_role_evidence():
    import pytest
    from core.lead_gatekeeper import PermissionGateError, verify_permission

    for country, expected in (("AU", "AU_ROLE_RELEVANCE_NOT_CONFIRMED"),
                              ("CA", "CASL_ROLE_RELEVANCE_NOT_CONFIRMED")):
        candidate = {
            "email": "info@example.com",
            "country": country,
            "website": "https://example.com",
            "source_reference": "https://example.com/contact",
            "public_business_context": True,
            "business_relevance_score": 0.8,
            "unsubscribe_functional": True,
            "publicly_published": True,
            "no_unsolicited_statement": True,
            "business_role_relevance_confirmed": True,
            "business_role_relevance_evidence": {
                "mailbox_role": "info", "role_match": True,
                "business_category": "b2b_saas",
            },
        }
        with pytest.raises(PermissionGateError, match=expected):
            verify_permission(candidate)


def test_au_and_casl_revalidation_accepts_complete_same_site_role_evidence():
    from core.lead_gatekeeper import verify_permission

    for country, expected_basis in (("AU", "inferred_consent_spam_act"),
                                    ("CA", "implied_consent_casl")):
        candidate = {
            "email": "info@example.com",
            "country": country,
            "website": "https://example.com",
            "source_reference": "https://example.com/contact",
            "public_business_context": True,
            "business_relevance_score": 0.8,
            "unsubscribe_functional": True,
            "publicly_published": True,
            "no_unsolicited_statement": True,
            "business_role_relevance_confirmed": True,
            "business_role_relevance_evidence": {
                "source_url": "https://example.com/contact",
                "business_category": "b2b_saas",
                "category_match": True,
                "published_business_contact": True,
                "no_unsolicited_statement": True,
            },
        }
        audit = verify_permission(candidate)
        assert audit["legal_basis"] == expected_basis


def test_crawled_record_without_any_eligible_role_becomes_terminal(monkeypatch):
    import core.cmd67_pipeline as pipeline

    class NoRoleCrawler:
        def __init__(self, _http_get, *, deadline=None):
            self.last_evidence = {
                "domain": "example.com",
                "pages_crawled": 2,
                "contact_page_urls": ["https://example.com/contact"],
                "published_emails": ["sales@example.com"],
                "no_unsolicited_statement": True,
            }

        def crawl(self, _domain):
            return ["sales@example.com"]

    class NoRoleDB:
        def __init__(self):
            self.row = {
                "id": "stuck-crawled-1", "status": "CRAWLED",
                "domain": "example.com", "website_url": "https://example.com",
                "business_name": "Example Studio", "country": "US",
                "niche": "software startup", "employee_count": 8,
            }
            self.patches = []

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table != "prospect_research_queue":
                return []
            if method == "GET":
                return [dict(self.row)]
            if method == "PATCH":
                patch = dict(body or {})
                self.patches.append(patch)
                self.row.update(patch)
                return [dict(self.row)]
            return []

    monkeypatch.setattr(pipeline, "DomainContactCrawler", NoRoleCrawler)
    db = NoRoleDB()
    result = pipeline.process_researched_queue(
        db, {"UNSUBSCRIBE_HMAC_SECRET": "x" * 40}, limit=1,
        http_get=lambda _url: "",
    )

    assert result["no_eligible_contact"] == 1
    assert db.row["status"] == "NO_ELIGIBLE_CONTACT"
    assert any(patch.get("status") == "NO_ELIGIBLE_CONTACT" for patch in db.patches)
