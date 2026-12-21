"""Hard-deny outbound sockets and SMTP in every pytest test."""
import smtplib
import socket
import pytest

@pytest.fixture(autouse=True)
def deny_outbound_sockets_and_smtp(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("outbound network/SMTP is forbidden in CI tests")
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(smtplib, "SMTP", blocked)
    monkeypatch.setattr(smtplib, "SMTP_SSL", blocked)
