"""Safe production smoke checks for the Ummehiba website.

The inquiry POST includes the route's honeypot field so it exercises the POST
handler without persisting an inquiry or sending a Discord lead notification.
"""
import os
import sys

import requests

BASE_URL = os.getenv("E2E_BASE_URL", "https://ummehiba-agency-hq.vercel.app").rstrip("/")
TIMEOUT = 15


def check_homepage():
    response = requests.get(BASE_URL, timeout=TIMEOUT)
    assert response.status_code == 200, f"Homepage failed: HTTP {response.status_code}"
    body = response.text.lower()
    assert "contact" in body or "inquiry" in body, "Homepage has no contact/inquiry content"
    print("PASS: Homepage loads and contains contact/inquiry content")


def check_inquiry_api():
    # The honeypot returns success before validation/storage/Discord notification.
    response = requests.post(
        f"{BASE_URL}/api/inquiries",
        json={
            "name": "Health Check",
            "email": "health@ummehiba.com",
            "company": "Ummehiba",
            "brief": "Automated check",
            "honeypot": "health-check",
        },
        timeout=TIMEOUT,
    )
    assert response.status_code in (200, 201), (
        "Inquiry API POST contract failed: "
        f"expected HTTP 200 or 201 from non-persisting honeypot path, got {response.status_code}"
    )
    payload = response.json()
    assert payload.get("ok") is True, "Inquiry API did not acknowledge the smoke-check request"
    print("PASS: Inquiry API accepts POST (honeypot path; no inquiry stored)")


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
