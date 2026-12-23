"""Read-only production smoke checks for the Ummehiba website.

This script deliberately does not submit an inquiry or create a payment.
"""
import os
import sys

import requests

BASE_URL = os.getenv("E2E_BASE_URL", "https://ummehiba-enterprises.vercel.app").rstrip("/")
TIMEOUT = 15


def check_homepage():
    response = requests.get(BASE_URL, timeout=TIMEOUT)
    assert response.status_code == 200, f"Homepage failed: HTTP {response.status_code}"
    body = response.text.lower()
    assert "contact" in body or "inquiry" in body, "Homepage has no contact/inquiry content"
    print("PASS: Homepage loads and contains contact/inquiry content")


def check_inquiry_api():
    # GET is intentionally used: POST would create a real production inquiry.
    response = requests.get(f"{BASE_URL}/api/inquiries", timeout=TIMEOUT)
    assert response.status_code == 405, (
        "Inquiry API route/method contract failed: "
        f"expected HTTP 405 for read-only GET, got {response.status_code}"
    )
    print("PASS: Inquiry API route is deployed (read-only GET correctly returns 405)")


def check_payment_api():
    response = requests.get(f"{BASE_URL}/api/health", timeout=TIMEOUT)
    assert response.status_code == 200, f"Health API failed: HTTP {response.status_code}"
    payload = response.json()
    assert payload.get("ok") is True, "Health API did not report ok=true"
    assert payload.get("payment_ready") is True, "Payment integration is not fully configured"
    print("PASS: Health API and payment configuration are ready")


if __name__ == "__main__":
    checks = (check_homepage, check_inquiry_api, check_payment_api)
    failed = False
    for check in checks:
        try:
            check()
        except (requests.RequestException, AssertionError, ValueError) as exc:
            failed = True
            print(f"FAIL: {check.__name__}: {exc}", file=sys.stderr)
    if failed:
        raise SystemExit(1)
    print("PASS: Production website health check complete")
