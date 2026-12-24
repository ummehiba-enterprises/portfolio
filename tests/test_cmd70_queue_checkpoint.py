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
