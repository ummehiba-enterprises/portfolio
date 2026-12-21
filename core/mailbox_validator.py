from dataclasses import dataclass
from collections.abc import Callable, Iterable
from core.email_normalizer import normalize_email

@dataclass(frozen=True)
class MailboxVerdict:
    syntax_valid: bool
    mx_present: bool | None
    deliverable: bool
    reason: str

def validate_mailbox(address: str, mx_lookup: Callable[[str], Iterable[str]] | None = None) -> MailboxVerdict:
    try:
        domain = normalize_email(address).rsplit("@", 1)[1]
    except ValueError:
        return MailboxVerdict(False, None, False, "INVALID_SYNTAX")
    if mx_lookup is None:
        return MailboxVerdict(True, None, False, "MX_NOT_CHECKED")
    try:
        present = bool(tuple(mx_lookup(domain)))
    except Exception:
        return MailboxVerdict(True, None, False, "MX_LOOKUP_ERROR")
    return MailboxVerdict(True, present, present, "MX_PRESENT" if present else "NO_MX")
