from core.prospect_research_queue import persist_research_prospects


class FakeDB:
    def __init__(self):
        self.rows = {}

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        assert table == "prospect_research_queue"
        if method == "GET":
            digest = query.split("source_hash=eq.", 1)[1].split("&", 1)[0]
            return [{"id": "existing"}] if digest in self.rows else []
        if method == "POST":
            self.rows[body["source_hash"]] = dict(body)
            return [body]
        if method == "PATCH":
            self.rows["updated"] = dict(body)
            return [body]
        raise AssertionError(method)


def test_research_queue_keeps_website_and_does_not_require_email():
    db = FakeDB()
    count = persist_research_prospects(db, [{
        "title": "Example Studio",
        "url": "https://example.test",
        "source": "seed_catalog",
        "country": "UK",
        "region": "London",
        "niche": "design",
    }])
    assert count == 1
    row = next(iter(db.rows.values()))
    assert row["business_name"] == "Example Studio"
    assert row["website_url"] == "https://example.test"
    assert row["status"] == "RESEARCHED"
    assert "email" not in row
    assert "permission" not in row


def test_research_queue_ignores_ungrounded_rows():
    db = FakeDB()
    assert persist_research_prospects(db, [{"title": "No source"}]) == 0
    assert db.rows == {}
