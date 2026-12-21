"""Read/write boundary for CRM persistence. No network or database client is created here."""
from typing import Protocol
from core.lead_repository import Lead

class CRM(Protocol):
    def create_or_get_lead(self, lead: Lead): ...
    def record_status_change(self, lead_id: str, old_status: str | None, new_status: str, reason: str): ...

class NullCRM:
    """Safe default: explicitly refuses persistence until a concrete adapter is injected."""
    def create_or_get_lead(self, lead: Lead):
        raise RuntimeError("CRM adapter is not configured")
    def record_status_change(self, lead_id, old_status, new_status, reason):
        raise RuntimeError("CRM adapter is not configured")
