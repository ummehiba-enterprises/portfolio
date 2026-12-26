from core.email_normalizer import normalize_email, canonical_email_hash
from core.mailbox_validator import validate_mailbox
from core.pricing_engine import quote, TIERS
from core.lead_repository import LeadRepository, Lead

def test_gmail_dot_plus_aliases_share_hash():
    assert normalize_email("First.Last+sales@gmail.com") == "firstlast@gmail.com"
    assert canonical_email_hash("first.last@gmail.com") == canonical_email_hash("firstlast+tag@googlemail.com")

def test_non_gmail_plus_is_preserved():
    assert normalize_email("A+B@example.org") == "a+b@example.org"

def test_all_six_tiers_and_floor():
    assert len(TIERS) == 6
    assert quote("starter") == 1000
    assert quote("professional", sprint=True) == 2250

def test_unknown_tier_rejected():
    try: quote("unknown")
    except ValueError: return
    assert False, "unknown tier accepted"

def test_mx_not_assumed_without_resolver():
    verdict = validate_mailbox("person@example.org")
    assert verdict.syntax_valid and verdict.mx_present is None and not verdict.deliverable

def test_mx_resolver_is_injected():
    verdict = validate_mailbox("person@example.org", lambda domain: ["mx.example.org"])
    assert verdict.deliverable and verdict.reason == "MX_PRESENT"

def test_lead_repository_deduplicates_gmail_aliases():
    repo = LeadRepository()
    first, created = repo.upsert(Lead("Acme", "first.last@gmail.com"))
    second, created_again = repo.upsert(Lead("Other", "firstlast+tag@gmail.com"))
    assert created and not created_again and first is second
