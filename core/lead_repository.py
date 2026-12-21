"""Repository interface plus deterministic in-memory implementation for tests."""
from dataclasses import dataclass, field
from threading import RLock
from core.email_normalizer import canonical_email_hash

@dataclass
class Lead:
    business_name: str
    email: str
    status: str = "NEW_LEAD"
    metadata: dict = field(default_factory=dict)

class LeadRepository:
    def __init__(self):
        self._rows = {}
        self._lock = RLock()
    def upsert(self, lead: Lead):
        key = canonical_email_hash(lead.email)
        with self._lock:
            if key in self._rows:
                return self._rows[key], False
            self._rows[key] = lead
            return lead, True
    def get_by_email(self, email: str):
        with self._lock:
            return self._rows.get(canonical_email_hash(email))
