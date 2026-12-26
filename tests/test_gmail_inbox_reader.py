from email.message import EmailMessage

from core.gmail_inbox_reader import process_gmail_inbox
from core.outbound_dispatcher import email_hash


class FakeIMAP:
    def __init__(self, _host, _port, messages):
        self.messages = messages
        self.seen = []
        self.logged_in = False
        self.readonly = False
        self.unseen_ids = b" ".join(str(i + 1).encode() for i in range(len(messages)))

    def login(self, _user, _password):
        self.logged_in = True
        return "OK", [b"authenticated"]

    def select(self, _mailbox, readonly=False):
        self.readonly = readonly
        return "OK", [b"1"]

    def search(self, _charset, criteria):
        if criteria == "UNSEEN":
            return "OK", [self.unseen_ids]
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.messages)))]

    def fetch(self, sequence, _query):
        return "OK", [(b"RFC822", self.messages[int(sequence) - 1])]

    def store(self, sequence, _command, _flag):
        self.seen.append(sequence)
        return "OK", []

    def logout(self):
        return "BYE", []


class FakeDB:
    def __init__(self, email="info@client.example"):
        self.email = email
        self.digest = email_hash(email)
        self.ledger = [{
            "id": "ledger-1", "provider": "gmail_smtp",
            "provider_message_id": "gmail-smtp:<sent-123@example.com>",
            "recipient_hash": self.digest, "recipient_email": email, "status": "SENT",
        }]
        self.events = []
        self.suppression = []
        self.replies = []
        self.leads = [{
            "id": "lead-1", "title": "Client Studio", "tier_key": "professional",
            "recommended_quote_usd": 2500,
        }]

    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table == "outbound_delivery_ledger":
            if method == "PATCH":
                self.ledger[0].update(body or {})
                return [self.ledger[0]]
            if "recipient_hash=eq." in query:
                rows = self.ledger
                if "status=in.(" in query:
                    allowed = set(query.split("status=in.(", 1)[1].split(")", 1)[0].split(","))
                    rows = [row for row in rows if row.get("status") in allowed]
                return rows
            return []
        if table == "outbound_provider_events":
            if method == "POST":
                self.events.append(dict(body))
                return [body]
            return [event for event in self.events if event["provider_event_id"] in query]
        if table == "suppression_list" and method == "POST":
            self.suppression.append(dict(body))
            return [body]
        if table == "platform_leads":
            return self.leads
        if table == "closer_reply_events":
            return [event for event in self.replies if event["provider_event_id"] in query]
        return []


def _dsn_message(action="failed", status="5.1.1"):
    raw = f"""From: Mail Delivery Subsystem <mailer-daemon@gmail.com>
To: contact@ummehiba.agency
Subject: Delivery Status Notification
MIME-Version: 1.0
Content-Type: multipart/report; report-type=delivery-status; boundary="dsn-boundary"

--dsn-boundary
Content-Type: text/plain; charset=utf-8

Delivery status notification.

--dsn-boundary
Content-Type: message/delivery-status

Reporting-MTA: dns; mx.google.com
Final-Recipient: rfc822; info@client.example
Action: {action}
Status: {status}
Original-Message-ID: <sent-123@example.com>

--dsn-boundary--
"""
    return raw.encode()


def _reply_message():
    message = EmailMessage()
    message["From"] = "Client Studio <info@client.example>"
    message["To"] = "contact@ummehiba.agency"
    message["Subject"] = "Re: Website platform proposal"
    message["In-Reply-To"] = "<sent-123@example.com>"
    message.set_content("Interested. Please send the project scope.")
    return message.as_bytes()


def test_gmail_dsn_hard_bounce_is_persisted_and_suppressed():
    raw = _dsn_message()
    mailbox = None

    def factory(host, port):
        nonlocal mailbox
        mailbox = FakeIMAP(host, port, [raw])
        return mailbox

    db = FakeDB()
    result = process_gmail_inbox(
        db=db,
        env={"GMAIL_USER": "sender@gmail.com", "GMAIL_APP_PASSWORD": "test-app-password"},
        imap_factory=factory,
    )

    assert result["status"] == "CONNECTED"
    assert result["bounce_dsns"] == 1
    assert db.ledger[0]["status"] == "HARD_BOUNCED"
    assert db.events[0]["event_type"] == "gmail.dsn.failed"
    assert db.suppression[0]["canonical_email"] == "info@client.example"
    assert mailbox.seen == []
    assert mailbox.readonly is True
    assert result["latest_messages_fetched"] == 1


def test_gmail_dsn_positive_delivery_is_distinct_from_smtp_acceptance():
    raw = _dsn_message(action="delivered", status="2.0.0")

    def factory(host, port):
        return FakeIMAP(host, port, [raw])

    db = FakeDB()
    result = process_gmail_inbox(
        db=db,
        env={"GMAIL_USER": "sender@gmail.com", "GMAIL_APP_PASSWORD": "test-app-password"},
        imap_factory=factory,
    )

    assert result["delivered_dsns"] == 1
    assert db.ledger[0]["status"] == "DELIVERED"
    assert db.events[0]["event_type"] == "gmail.dsn.delivered"


def test_gmail_reply_is_forwarded_to_signed_closer_and_not_sent_by_reader():
    raw = _reply_message()

    def factory(host, port):
        return FakeIMAP(host, port, [raw])

    db = FakeDB()
    captured = []
    result = process_gmail_inbox(
        db=db,
        env={"GMAIL_USER": "sender@gmail.com", "GMAIL_APP_PASSWORD": "test-app-password"},
        imap_factory=factory,
        closer_post=lambda payload, _env: captured.append(payload) or True,
    )

    assert result["replies_processed"] == 1
    assert captured[0]["provider"] == "gmail"
    assert captured[0]["from"] == "info@client.example"
    assert captured[0]["lead"]["id"] == "lead-1"
    assert "project scope" in captured[0]["text"].lower()


def test_gmail_inbox_does_not_connect_without_credentials():
    calls = []
    result = process_gmail_inbox(
        db=FakeDB(), env={}, imap_factory=lambda *_: calls.append(True),
    )
    assert result["status"] == "NOT_CONFIGURED"
    assert calls == []


def test_gmail_delivered_dsn_can_upgrade_a_previous_soft_bounce():
    raw = _dsn_message(action="delivered", status="2.0.0")

    def factory(host, port):
        return FakeIMAP(host, port, [raw])

    db = FakeDB()
    db.ledger[0]["status"] = "SOFT_BOUNCED"
    result = process_gmail_inbox(
        db=db,
        env={"GMAIL_USER": "sender@gmail.com", "GMAIL_APP_PASSWORD": "test-app-password"},
        imap_factory=factory,
    )

    assert result["delivered_dsns"] == 1
    assert db.ledger[0]["status"] == "DELIVERED"
    assert db.events[0]["event_type"] == "gmail.dsn.delivered"


def test_gmail_dsn_is_reconciled_even_if_already_marked_read():
    raw = _dsn_message(action="delivered", status="2.0.0")

    def factory(host, port):
        mailbox = FakeIMAP(host, port, [raw])
        mailbox.unseen_ids = b""
        return mailbox

    db = FakeDB()
    result = process_gmail_inbox(
        db=db,
        env={"GMAIL_USER": "sender@gmail.com", "GMAIL_APP_PASSWORD": "test-app-password"},
        imap_factory=factory,
    )

    assert result["unseen"] == 0
    assert result["latest_messages_fetched"] == 1
    assert result["delivered_dsns"] == 1
    assert db.ledger[0]["status"] == "DELIVERED"
