from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import pytest

@pytest.fixture(autouse=True)
def mock_gatekeeper_dns(monkeypatch):
    monkeypatch.setattr("core.lead_gatekeeper.check_dns_mx", lambda _domain: True)


import core.outbound_dispatcher as dispatcher
from core.outbound_dispatcher import dispatch_batch, email_hash


def _lead(email):
    return {
        "lead_id": email, "campaign_key": email, "email": email,
        "company": "Example Software Studio", "website": "https://example.com",
        "business_category": "software startup", "industry": "software startup", "employee_count": 8,
        "tier_label": "Custom Web Platform MVP", "target_budget": 1500, "country": "US",
        "source_reference": "https://example.com/contact", "public_business_context": True,
        "corporate_subscriber_verified": True, "legal_basis": "legitimate_interest",
        "lia_purpose": "B2B software development services outreach",
        "lia_necessity": "Published business email is the available direct professional contact channel",
        "lia_balancing": "One personalized message, opt-out included, no sensitive data",
        "subject": "Relevant website platform proposal",
        "text": "A concise, relevant business proposal.",
        "html": "<p>A concise, relevant business proposal.</p>",
        "mx_verified": True, "outbound_approved": True,
        "compliance": {"client_country": "US", "legal_basis": "legitimate_interest", "corporate_subscriber_verified": True, "business_relevance_score": 0.9, "subject_is_truthful": True},
    }


def _env():
    return {
        "ENABLE_AUTONOMOUS_OUTREACH": "true", "OUTBOUND_DISPATCHER_READY": "true",
        "PUBLIC_SITE_URL": "https://example.com", "UNSUBSCRIBE_HMAC_SECRET": "u" * 40,
        "BUSINESS_POSTAL_ADDRESS": "71-75 Shelton Street, London, WC2H 9JQ",
        "RESEND_API_KEY": "test-key", "RESEND_FROM_EMAIL": "sales@example.com",
    }


def test_combined_dispatch_lifecycle_is_throttled_suppression_safe_and_bounded(monkeypatch):
    clock = {"now": datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)}
    sleeps = []
    monkeypatch.setattr(dispatcher, "_now", lambda: clock["now"])

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += timedelta(seconds=seconds)

    class SandboxDB:
        def __init__(self):
            self.rows = [{
                "id": "closer-queued-1", "recipient_email": "reply@example.com",
                "recipient_hash": email_hash("reply@example.com"),
                "subject": "Your requested follow-up", "text": "Here is the requested follow-up.",
                "html": "<p>Here is the requested follow-up.</p>", "metadata": {"thread": "thread-1"},
                "created_at": clock["now"].isoformat(), "status": "QUEUED", "source": "CLOSER_REPLY",
            }]
            self.suppressed = {"info@blocked.example.com"}
            self.mail_calls = []

        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "suppression_list":
                return [{"id": "suppressed-1"}] if any(email in query for email in self.suppressed) else []
            if table == "public_contact_rate_limits":
                return []
            if table != "outbound_delivery_ledger":
                raise AssertionError("Unexpected table: " + table)
            if "recipient_hash=eq." in query and method == "GET":
                digest = query.split("recipient_hash=eq.", 1)[1].split("&", 1)[0]
                return [row for row in self.rows if row.get("recipient_hash") == digest]
            if method == "POST":
                row = dict(body)
                row["id"] = "cold-" + str(len(self.rows))
                self.rows.append(row)
                return [row]
            if method == "PATCH":
                row_id = query.split("id=eq.", 1)[1].split("&", 1)[0] if "id=eq." in query else None
                for row in self.rows:
                    if row.get("id") == row_id:
                        row.update(body or {})
                        return [row]
                campaign = unquote(query.split("campaign_key=eq.", 1)[1].split("&", 1)[0]) if "campaign_key=eq." in query else None
                for row in self.rows:
                    if row.get("campaign_key") == campaign:
                        row.update(body or {})
                        return [row]
                return []
            if "status=eq.QUEUED" in query:
                return [row for row in self.rows if row.get("status") == "QUEUED"]
            if "status=in.(DELIVERED,HARD_BOUNCED)" in query:
                return []
            active = [row for row in self.rows if row.get("status") in {
                "CLAIMED", "SENT", "DELIVERED", "HARD_BOUNCED", "COMPLAINED"
            }]
            return [{"sent_at": row.get("sent_at"), "status": row.get("status")} for row in active]

    db = SandboxDB()

    def mock_mailer(message, headers, environment):
        db.mail_calls.append(message["email"])
        return "mock-provider-" + str(len(db.mail_calls))

    result = dispatch_batch(
        [_lead("info@blocked.example.com"), _lead("info@valid.example.com")],
        db=db, env=_env(), mailer=mock_mailer, sleep=fake_sleep, now=clock["now"],
    )

    queued = next(row for row in db.rows if row.get("id") == "closer-queued-1")
    suppressed = next(row for row in db.rows if row.get("recipient_email") == "info@blocked.example.com")
    valid = next(row for row in db.rows if row.get("recipient_email") == "info@valid.example.com")
    assert queued["status"] == "SENT"
    assert suppressed["status"] == "SUPPRESSED"
    assert suppressed["source"] == "COLD_OUTREACH"
    assert suppressed["metadata"]["reason"] == "SUPPRESSION_LIST_MATCH"
    assert valid["status"] == "SENT"
    assert db.mail_calls == ["reply@example.com", "info@valid.example.com"]
    assert sleeps == [120]
    assert result["sent"] == 2
    assert "info@blocked.example.com" not in db.mail_calls

    class BounceDB(SandboxDB):
        def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
            if table == "outbound_delivery_ledger" and "status=in.(DELIVERED,HARD_BOUNCED)" in query:
                return [{"status": "HARD_BOUNCED"}] + [{"status": "DELIVERED"} for _ in range(48)]
            if table == "outbound_delivery_ledger" and method == "GET":
                return []
            return super().request(table, method=method, query=query, body=body, prefer=prefer)

    breaker_calls = []
    blocked = dispatch_batch(
        [_lead("info@must-not-send.example.com")], db=BounceDB(), env=_env(),
        mailer=lambda *args: breaker_calls.append(args), sleep=fake_sleep, now=clock["now"],
    )
    assert blocked["reason"] == "HARD_BOUNCE_CIRCUIT_OPEN"
    assert not breaker_calls
