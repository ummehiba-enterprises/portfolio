"""Unit tests for the non-destructive runtime secrets validator."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "validate_runtime_secrets.py"
SPEC = importlib.util.spec_from_file_location("validate_runtime_secrets", MODULE_PATH)
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


def test_email_validation():
    assert validator.email_ok("ops@example.com")
    assert not validator.email_ok("not-an-email")


def test_supabase_probe_uses_read_only_get():
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    with patch.object(validator, "urlopen", return_value=Response()) as mocked:
        assert validator.supabase_probe("https://project.supabase.co", "service-key", "suppression_list")
        request = mocked.call_args.args[0]
        assert request.get_method() == "GET"
        assert request.full_url.endswith("/rest/v1/suppression_list?select=*&limit=1")


def test_supabase_probe_fails_closed():
    with patch.object(validator, "urlopen", side_effect=validator.URLError("offline")):
        assert not validator.supabase_probe("https://project.supabase.co", "service-key", "outbound_delivery_ledger")


def test_validator_never_prints_secret_values(capsys):
    env = {
        "SUPABASE_URL": "https://project.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "SUPABASE_SECRET_SENTINEL",
        "RESEND_API_KEY": "re_SECRET_SENTINEL",
        "GMAIL_USER": "ummehiba290@gmail.com",
        "GMAIL_APP_PASSWORD": "GMAIL_APP_PASSWORD_SENTINEL",
        "SENDER_EMAIL": "ops@example.com",
        "RESEND_FROM_EMAIL": "sales@example.com",
        "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/123/token",
        "DISCORD_DEAL_WEBHOOK_URL": "https://discord.com/api/webhooks/456/token",
        "SERPAPI_API_KEY": "SERPAPI_SECRET_SENTINEL_12345",
        "NOWPAYMENTS_API_KEY": "NOWPAYMENTS_SECRET_SENTINEL",
        "NOWPAYMENTS_IPN_SECRET": "NOWPAYMENTS_IPN_SENTINEL",
        "DEAL_APPROVAL_HMAC_SECRET": "H" * 40,
    }
    with patch.dict("os.environ", env, clear=True), patch.object(validator, "supabase_probe", return_value=True), patch.object(validator, "supabase_exact_count", return_value=0), patch.object(validator, "report_queue_constraint", return_value=True), patch.object(validator, "gmail_imap_probe", return_value=True):
        assert validator.main() == 0
    output = capsys.readouterr().out
    for secret in env.values():
        assert secret not in output
    assert "Runtime secrets preflight: PASS" in output



def test_supabase_exact_count_uses_postgrest_count_header():
    class Response:
        headers = {"Content-Range": "0-0/37"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    with patch.object(validator, "urlopen", return_value=Response()) as mocked:
        assert validator.supabase_exact_count("https://project.supabase.co", "service-key", "prospect_research_queue") == 37
        request = mocked.call_args.args[0]
        assert request.get_method() == "GET"
        assert request.get_header("Prefer") == "count=exact"



def test_queue_constraint_requires_every_lifecycle_status():
    definition = "CHECK (status IN ('RESEARCHED','CRAWLED','VERIFIED','READY_FOR_DISPATCH','QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','NO_ELIGIBLE_CONTACT','OUTREACH_READY','ARCHIVED'))"
    assert validator.queue_constraint_allows_required_statuses(definition)


def test_queue_constraint_fails_closed_when_status_is_missing():
    definition = "CHECK (status IN ('RESEARCHED','CRAWLED','VERIFIED'))"
    assert not validator.queue_constraint_allows_required_statuses(definition)
    assert not validator.queue_constraint_allows_required_statuses(None)


def test_queue_constraint_rpc_is_read_only_post_request():
    import json

    definition = "CHECK (status IN ('RESEARCHED','CRAWLED','VERIFIED','READY_FOR_DISPATCH','QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','NO_ELIGIBLE_CONTACT','OUTREACH_READY','ARCHIVED'))"

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps(definition).encode("utf-8")

    with patch.object(validator, "urlopen", return_value=Response()) as mocked:
        result = validator.supabase_queue_status_constraint("https://project.supabase.co", "service-key")
        request = mocked.call_args.args[0]
        assert request.get_method() == "POST"
        assert request.full_url.endswith("/rest/v1/rpc/get_queue_status_constraint")
        assert request.data == b"{}"
        assert validator.queue_constraint_allows_required_statuses(result)



def test_queue_constraint_preflight_logs_allowed_statuses(capsys):
    definition = "CHECK (status IN ('RESEARCHED','CRAWLED','VERIFIED','READY_FOR_DISPATCH','QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','NO_ELIGIBLE_CONTACT','OUTREACH_READY','ARCHIVED'))"
    with patch.object(validator, "supabase_queue_status_constraint", return_value=definition):
        assert validator.report_queue_constraint("https://project.supabase.co", "service-key")
    output = capsys.readouterr().out
    assert "[PREFLIGHT] queue_status_constraint: PASS" in output
    assert "CRAWLED" in output
    assert "READY_FOR_DISPATCH" in output


def test_queue_constraint_preflight_logs_fail_and_missing_statuses(capsys):
    definition = "CHECK (status IN ('RESEARCHED','CRAWLED'))"
    with patch.object(validator, "supabase_queue_status_constraint", return_value=definition):
        assert not validator.report_queue_constraint("https://project.supabase.co", "service-key")
    output = capsys.readouterr().out
    assert "[PREFLIGHT] queue_status_constraint: FAIL" in output
    assert "RESEARCHED" in output


def test_gmail_primary_does_not_require_resend_key(capsys):
    env = {
        "SUPABASE_URL": "https://project.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "SUPABASE_SECRET_SENTINEL",
        "RESEND_API_KEY": "",
        "GMAIL_USER": "ummehiba290@gmail.com",
        "GMAIL_APP_PASSWORD": "GMAIL_APP_PASSWORD_SENTINEL",
        "SENDER_EMAIL": "",
        "RESEND_FROM_EMAIL": "",
        "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/123/token",
        "DISCORD_DEAL_WEBHOOK_URL": "https://discord.com/api/webhooks/456/token",
        "SERPAPI_API_KEY": "SERPAPI_SECRET_SENTINEL_12345",
        "NOWPAYMENTS_API_KEY": "NOWPAYMENTS_SECRET_SENTINEL",
        "NOWPAYMENTS_IPN_SECRET": "NOWPAYMENTS_IPN_SENTINEL",
        "DEAL_APPROVAL_HMAC_SECRET": "H" * 40,
    }
    with patch.dict("os.environ", env, clear=True), patch.object(validator, "supabase_probe", return_value=True), patch.object(validator, "supabase_exact_count", return_value=0), patch.object(validator, "report_queue_constraint", return_value=True), patch.object(validator, "gmail_imap_probe", return_value=True) as imap_probe:
        assert validator.main() == 0
        imap_probe.assert_called_once_with("ummehiba290@gmail.com", "GMAIL_APP_PASSWORD_SENTINEL", "imap.gmail.com", 993)
    output = capsys.readouterr().out
    assert "PASS EMAIL_PROVIDER: Gmail SMTP and IMAP credentials present" in output
    assert "PASS RESEND_API_KEY: optional; Gmail SMTP is primary" in output
    assert "PASS SENDER_EMAIL_RESOLUTION" in output


def test_missing_all_email_providers_fails_closed(capsys):
    env = {
        "SUPABASE_URL": "https://project.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "SUPABASE_SECRET_SENTINEL",
        "RESEND_API_KEY": "",
        "GMAIL_USER": "",
        "GMAIL_APP_PASSWORD": "",
        "SENDER_EMAIL": "",
        "RESEND_FROM_EMAIL": "",
        "DISCORD_BOSS_WEBHOOK_URL": "https://discord.com/api/webhooks/123/token",
        "DISCORD_DEAL_WEBHOOK_URL": "https://discord.com/api/webhooks/456/token",
        "SERPAPI_API_KEY": "SERPAPI_SECRET_SENTINEL_12345",
        "NOWPAYMENTS_API_KEY": "NOWPAYMENTS_SECRET_SENTINEL",
        "NOWPAYMENTS_IPN_SECRET": "NOWPAYMENTS_IPN_SENTINEL",
        "DEAL_APPROVAL_HMAC_SECRET": "H" * 40,
    }
    with patch.dict("os.environ", env, clear=True), patch.object(validator, "supabase_probe", return_value=True), patch.object(validator, "supabase_exact_count", return_value=0), patch.object(validator, "report_queue_constraint", return_value=True):
        assert validator.main() == 1
    output = capsys.readouterr().out
    assert "FAIL EMAIL_PROVIDER" in output


def test_gmail_imap_probe_authenticates_and_checks_inbox_without_fetching():
    class Mailbox:
        def __init__(self):
            self.calls = []
            self.logged_out = False
        def login(self, user, password):
            self.calls.append(("login", user, password))
            return "OK", [b"authenticated"]
        def select(self, mailbox, readonly=False):
            self.calls.append(("select", mailbox, readonly))
            return "OK", [b"0"]
        def search(self, charset, criteria):
            self.calls.append(("search", charset, criteria))
            return "OK", [b""]
        def logout(self):
            self.logged_out = True
            return "BYE", []

    mailbox = Mailbox()
    assert validator.gmail_imap_probe(
        "sender@gmail.com", "app-password",
        imap_factory=lambda *_: mailbox,
    )
    assert [call[0] for call in mailbox.calls] == ["login", "select", "search"]
    assert mailbox.calls[1] == ("select", "INBOX", True)
    assert mailbox.calls[2] == ("search", None, "UNSEEN")
    assert mailbox.logged_out


def test_gmail_imap_probe_fails_closed_on_authentication_error():
    class Mailbox:
        def login(self, *_):
            return "NO", [b"denied"]
        def logout(self):
            return "BYE", []

    assert not validator.gmail_imap_probe(
        "sender@gmail.com", "wrong-password",
        imap_factory=lambda *_: Mailbox(),
    )


def test_queue_constraint_requires_no_eligible_contact_terminal_status():
    definition = "CHECK (status IN ('RESEARCHED','CRAWLED','VERIFIED','READY_FOR_DISPATCH','QUALIFIED','NO_WEBSITE','NO_PUBLIC_CONTACT','OUTREACH_READY','ARCHIVED'))"
    assert not validator.queue_constraint_allows_required_statuses(definition)
    assert validator.queue_constraint_allows_required_statuses(
        definition.replace("'NO_PUBLIC_CONTACT'", "'NO_PUBLIC_CONTACT','NO_ELIGIBLE_CONTACT'")
    )
