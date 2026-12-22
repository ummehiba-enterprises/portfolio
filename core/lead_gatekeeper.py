"""Fail-closed permission gate for outbound B2B dispatch."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

VALID_CONSENT_TYPES = frozenset({
    "explicit_opt_in",
    "written_permission",
    "authorized_seed_test",
})

class PermissionGateError(ValueError):
    pass

def verify_permission(candidate: dict[str, Any]) -> dict[str, str]:
    """Validate auditable permission metadata; public listing or LIA alone is insufficient."""
    if candidate.get("is_permission_verified") is not True:
        raise PermissionGateError("PERMISSION_NOT_VERIFIED")
    consent_type = str(candidate.get("consent_type") or "").strip().lower()
    if consent_type not in VALID_CONSENT_TYPES:
        raise PermissionGateError("INVALID_CONSENT_TYPE")
    source = str(candidate.get("consent_source") or "").strip()
    reference = str(candidate.get("consent_reference") or "").strip()
    granted_at = str(candidate.get("consent_granted_at") or "").strip()
    if not source or not reference or not granted_at:
        raise PermissionGateError("CONSENT_AUDIT_METADATA_INCOMPLETE")
    try:
        stamp = datetime.fromisoformat(granted_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError
        if stamp > datetime.now(timezone.utc):
            raise ValueError
    except ValueError as exc:
        raise PermissionGateError("INVALID_CONSENT_TIMESTAMP") from exc
    return {"consent_type": consent_type, "consent_source": source,
            "consent_reference": reference, "consent_granted_at": stamp.astimezone(timezone.utc).isoformat()}
