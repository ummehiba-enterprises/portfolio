"""Agent 10: direct commercial target feed with live contact verification.

The feed contains real company domains as discovery targets, not guessed mailbox
addresses. A target becomes a lead only after a public email is extracted from
its official site, DNS MX resolves, and suppression, ledger, pricing and
jurisdiction checks pass. No synthetic or fabricated leads are created.
"""
from __future__ import annotations

import os
from core.lead_gatekeeper import sandbox_consent_metadata, PermissionGateError


def sandbox_staging_metadata(reference: str) -> dict:
    """Return isolated test metadata; never synthesize production permission."""
    try:
        return sandbox_consent_metadata("pytest://catalyst/" + str(reference))
    except PermissionGateError:
        return {}


# Isolated authorized internal test recipients only. Never auto-enqueued for
# production cold outreach. Partner records require their own permission evidence.
VERIFIED_CONSENT_SEEDS = (
    {
        "business_name": "Ummehiba Enterprises Verification Desk",
        "email": "contact@ummehiba.agency",
        "category": "Custom Web Platform MVP",
        "budget": 1250,
        "is_permission_verified": True,
        "consent_type": "internal_authorized_test",
        "consent_source": "internal agency verification mailbox",
        "consent_reference": "internal-test://verification-desk/authorized-seed-001",
        "consent_granted_at": "2026-02-23T00:00:00+00:00",
        "seed_scope": "test_only",
        "do_not_dispatch": True,
    },
    {
        "business_name": "Ummehiba Operations Sandbox",
        "email": "ummehiba290@gmail.com",
        "category": "Autonomous AI Agent Suite",
        "budget": 2200,
        "is_permission_verified": True,
        "consent_type": "internal_authorized_test",
        "consent_source": "internal agency operations sandbox",
        "consent_reference": "internal-test://operations-sandbox/authorized-seed-002",
        "consent_granted_at": "2026-02-23T00:00:00+00:00",
        "seed_scope": "test_only",
        "do_not_dispatch": True,
    },
)


class QueueCatalyst:
    name = "Catalyst"
    minimum_dispatch_candidates = 2

    # Official company sites used only as crawl entry points. Public mailbox
    # addresses are extracted at runtime; none are inferred or hard-coded.
    # A domain's presence here is NOT proof that it publishes a contact email.
    DIRECT_B2B_FEED = (
        ("Sage", "https://www.sage.com", "UK"),
        ("Wise", "https://wise.com", "UK"),
        ("Monzo", "https://monzo.com", "UK"),
        ("Starling Bank", "https://www.starlingbank.com", "UK"),
        ("Octopus Energy", "https://octopus.energy", "UK"),
        ("Rightmove", "https://www.rightmove.co.uk", "UK"),
        ("Zoopla", "https://www.zoopla.co.uk", "UK"),
        ("Deliveroo", "https://deliveroo.co.uk", "UK"),
        ("Trainline", "https://www.thetrainline.com", "UK"),
        ("Just Eat", "https://www.just-eat.co.uk", "UK"),
        ("GoCardless", "https://gocardless.com", "UK"),
        ("Darktrace", "https://www.darktrace.com", "UK"),
        ("HubSpot", "https://www.hubspot.com", "US"),
        ("Zapier", "https://zapier.com", "US"),
        ("Webflow", "https://webflow.com", "US"),
        ("Squarespace", "https://www.squarespace.com", "US"),
        ("Calendly", "https://calendly.com", "US"),
        ("Intercom", "https://www.intercom.com", "US"),
        ("Gusto", "https://gusto.com", "US"),
        ("Asana", "https://asana.com", "US"),
        ("Airtable", "https://www.airtable.com", "US"),
        ("Figma", "https://www.figma.com", "US"),
        ("Notion", "https://www.notion.so", "US"),
        ("monday.com", "https://monday.com", "US"),
        ("Shopify", "https://www.shopify.com", "CA"),
        ("FreshBooks", "https://www.freshbooks.com", "CA"),
        ("Clio", "https://www.clio.com", "CA"),
        ("Hootsuite", "https://www.hootsuite.com", "CA"),
        ("Lightspeed", "https://www.lightspeedhq.com", "CA"),
        ("Wealthsimple", "https://www.wealthsimple.com", "CA"),
        ("Jane App", "https://jane.app", "CA"),
        ("1Password", "https://1password.com", "CA"),
        ("Thinkific", "https://www.thinkific.com", "CA"),
        ("Ada", "https://www.ada.cx", "CA"),
        ("Xero", "https://www.xero.com", "AU"),
        ("Atlassian", "https://www.atlassian.com", "AU"),
        ("Canva", "https://www.canva.com", "AU"),
        ("SafetyCulture", "https://safetyculture.com", "AU"),
        ("Deputy", "https://www.deputy.com", "AU"),
        ("Employment Hero", "https://employmenthero.com", "AU"),
        ("Culture Amp", "https://www.cultureamp.com", "AU"),
        ("Linktree", "https://linktr.ee", "AU"),
        ("MYOB", "https://www.myob.com", "AU"),
        ("Airwallex", "https://www.airwallex.com", "AU"),
        ("Careem", "https://www.careem.com", "AE"),
        ("Property Finder", "https://www.propertyfinder.ae", "AE"),
        ("Bayut", "https://www.bayut.com", "AE"),
        ("Kitopi", "https://www.kitopi.com", "AE"),
        ("Tabby", "https://tabby.ai", "AE"),
        ("noon", "https://www.noon.com", "AE"),
        ("Dubizzle", "https://dubizzle.com", "AE"),
        ("Huspy", "https://www.huspy.com", "AE"),
        ("Sarwa", "https://www.sarwa.co", "AE"),
        ("CAFU", "https://www.cafu.com", "AE"),
        ("Alaan", "https://www.alaan.com", "AE"),
    )

    def authorized_test_seeds(self) -> list[dict]:
        """Expose do-not-dispatch internal fixtures only inside pytest."""
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            return []
        return [
            {**seed, **sandbox_staging_metadata(seed["email"])}
            for seed in VERIFIED_CONSENT_SEEDS
        ]

    def direct_feed(self) -> list[dict]:
        return [
            {"url": url, "title": company, "company": company, "country": country,
             "source": "direct_official_site_feed", "public_listing": True}
            for company, url, country in self.DIRECT_B2B_FEED
        ]

    def prime(self, engine, stage_results, *, staged_count=lambda: 0) -> dict:
        before = int(staged_count())
        goal = max(2, min(4, int(getattr(engine, "discovery_target_count", self.minimum_dispatch_candidates))))
        targets_seen = 0
        errors = []
        run_index = int(os.getenv("GITHUB_RUN_NUMBER") or os.getenv("GITHUB_RUN_ID") or "0")
        batch = get_catalyst_batch(run_index, batch_size=5)
        try:
            # Prefer explicit OSM email metadata before HTML directory fallbacks.
            try:
                direct_contacts = engine._overpass("commercial contacts with explicit email tags")
                targets_seen += len(direct_contacts)
                if direct_contacts:
                    stage_results(direct_contacts)
            except Exception as exc:
                errors.append("OVERPASS_" + type(exc).__name__)
            for target in batch:
                if int(staged_count()) >= goal:
                    break
                targets_seen += 1
                try:
                    stage_results([target])
                except Exception as exc:
                    errors.append(type(exc).__name__)
            if int(staged_count()) < goal:
                public_targets = engine._catalog_results()
                targets_seen += len(public_targets)
                stage_results(public_targets)
            after = int(staged_count())
            return {"activated": True, "targets_seen": targets_seen,
                    "staged": max(0, after - before),
                    "direct_feed_size": len(self.DIRECT_B2B_FEED),
                    "batch_size": len(batch), "batch_index": (run_index * 5) % len(self.DIRECT_B2B_FEED),
                    "minimum_met": after >= goal,
                    **({"errors": errors[:5]} if errors else {})}
        except Exception as exc:
            after = int(staged_count())
            return {"activated": True, "targets_seen": targets_seen,
                    "staged": max(0, after - before),
                    "direct_feed_size": len(self.DIRECT_B2B_FEED),
                    "minimum_met": after >= goal,
                    "error": type(exc).__name__}


def get_catalyst_batch(run_index: int = 0, batch_size: int = 5) -> list[dict]:
    """Rotate official-site crawl targets; never invent mailbox or consent data.

    Returned rows are discovery targets only. A lead must still be extracted from
    the official site and pass MX, permission, suppression, jurisdiction and price
    checks before it can be staged or dispatched.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    feed = QueueCatalyst().direct_feed()
    if not feed:
        return []
    start = (int(run_index) * int(batch_size)) % len(feed)
    return [dict(feed[(start + offset) % len(feed)]) for offset in range(min(batch_size, len(feed)))]
