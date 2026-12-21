"""Immediate in-memory suppression reference; production adapter must persist atomically."""
from core.email_normalizer import normalize_email

class SuppressionManager:
    def __init__(self): self.recipients=set(); self.domains=set()
    def suppress_recipient(self,email:str): self.recipients.add(normalize_email(email))
    def suppress_domain(self,domain:str):
        value=domain.strip().lower().rstrip(".")
        if not value or "." not in value: raise ValueError("invalid domain")
        self.domains.add(value)
    def is_suppressed(self,email:str)->bool:
        try: value=normalize_email(email)
        except ValueError: return True
        return value in self.recipients or value.rsplit("@",1)[1] in self.domains
