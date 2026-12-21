import hashlib
import re

def normalize_email(value: str) -> str:
    if not isinstance(value, str) or value.count("@") != 1:
        raise ValueError("invalid email")
    local, domain = (part.strip() for part in value.strip().rsplit("@", 1))
    domain = domain.lower().rstrip(".")
    if not local or not domain or "." not in domain or re.search(r"\\s", local):
        raise ValueError("invalid email")
    if domain in {"gmail.com", "googlemail.com"}:
        local, domain = local.split("+", 1)[0].replace(".", "").lower(), "gmail.com"
    else:
        local = local.lower()
    if not local:
        raise ValueError("invalid email")
    return f"{local}@{domain}"

def canonical_email_hash(value: str) -> str:
    return hashlib.sha256(normalize_email(value).encode("utf-8")).hexdigest()
