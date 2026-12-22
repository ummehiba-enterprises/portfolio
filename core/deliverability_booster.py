"""Deliverability preflight and bounded Resend transport adapter.

This agent validates sender identity and constructs an RFC 5322 MIME representation
before handing the structured message to Resend. Provider acceptance is never
claimed until Resend returns a message ID.
"""
from __future__ import annotations

from email.message import EmailMessage
from email.policy import SMTP
from typing import Callable, Any

from core.outbound_dispatcher import _resolve_sender, _send_resend, DispatchError

APPROVED_SENDERS = {"contact@ummehiba.agency", "ummehiba290@gmail.com"}


class DeliverabilityBooster:
    """Agent 9: sender/MIME preflight and Resend transport health boundary."""

    def __init__(self, *, env: dict, transport: Callable | None = None,
                 health_probe: Callable | None = None):
        self.env = env
        self.transport = transport or _send_resend
        self.health_probe = health_probe

    def validate_sender(self) -> str:
        sender = _resolve_sender(self.env)
        address = sender.split("<")[-1].split(">")[0].strip().lower()
        if address not in APPROVED_SENDERS:
            raise DispatchError("Sender identity is not an approved Ummehiba address")
        if not self.env.get("RESEND_API_KEY"):
            raise DispatchError("Resend API key is missing")
        return sender

    def package_mime(self, candidate: dict, headers: dict) -> EmailMessage:
        sender = self.validate_sender()
        message = EmailMessage()
        message["From"] = sender
        message["To"] = candidate["email"]
        message["Subject"] = candidate["subject"]
        for key, value in headers.items():
            message[key] = value
        message.set_content(candidate["text"])
        message.add_alternative(candidate["html"], subtype="html")
        # Serialize to validate RFC 5322 header/body construction before transport.
        serialized = message.as_bytes(policy=SMTP)
        if b"\r\n\r\n" not in serialized or not message.get("MIME-Version"):
            raise DispatchError("RFC 5322 MIME packaging validation failed")
        return message

    def health_check(self) -> dict:
        """Use an injected probe; do not perform an unrequested network probe in tests."""
        if self.health_probe is None:
            return {"status": "STANDBY", "provider": "resend", "reason": "NO_HEALTH_PROBE"}
        try:
            result = self.health_probe(self.env.get("RESEND_API_KEY", ""))
            ok = bool(result)
            return {"status": "OK" if ok else "DEGRADED", "provider": "resend"}
        except Exception as exc:
            return {"status": "DEGRADED", "provider": "resend",
                    "reason": type(exc).__name__}

    def send(self, candidate: dict, headers: dict, env: dict) -> str:
        self.package_mime(candidate, headers)
        return self.transport(candidate, headers, env)
