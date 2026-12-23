"""Agent 10: direct commercial target feed with live contact verification.

The feed contains real company domains as discovery targets, not guessed mailbox
addresses. A target becomes a lead only after a public email is extracted from
its official site, DNS MX resolves, and suppression, ledger, pricing and
jurisdiction checks pass. No synthetic or fabricated leads are created.
"""
from __future__ import annotations

import os
import time
from core.prospect_research_queue import is_blocked_domain


class QueueCatalyst:
    name = "Catalyst"
    minimum_dispatch_candidates = 10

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
        """No synthetic consent fixtures are exposed to tests or production."""
        return []

    def direct_feed(self) -> list[dict]:
        categories = {
            "Sage": "financial_services", "Wise": "financial_services",
            "Monzo": "financial_services", "Starling Bank": "financial_services",
            "Octopus Energy": "professional_services",
            "Rightmove": "property_real_estate", "Zoopla": "property_real_estate",
            "Deliveroo": "hospitality", "Trainline": "hospitality",
            "Just Eat": "hospitality", "GoCardless": "financial_services",
            "Darktrace": "cybersecurity", "HubSpot": "b2b_saas",
            "Zapier": "b2b_saas", "Webflow": "software",
            "Squarespace": "software", "Calendly": "b2b_saas",
            "Intercom": "b2b_saas", "Gusto": "software",
            "Asana": "b2b_saas", "Airtable": "b2b_saas",
            "Figma": "software", "Notion": "b2b_saas",
            "monday.com": "b2b_saas", "Shopify": "ecommerce",
            "FreshBooks": "financial_services", "Clio": "software",
            "Hootsuite": "b2b_saas", "Lightspeed": "ecommerce",
            "Wealthsimple": "financial_services", "Jane App": "healthcare",
            "1Password": "cybersecurity", "Thinkific": "b2b_saas",
            "Ada": "b2b_saas", "Xero": "financial_services",
            "Atlassian": "software", "Canva": "software",
            "SafetyCulture": "software", "Deputy": "software",
            "Employment Hero": "software", "Culture Amp": "software",
            "Linktree": "software", "MYOB": "financial_services",
            "Airwallex": "financial_services", "Careem": "local_services",
            "Property Finder": "property_real_estate",
            "Bayut": "property_real_estate", "Kitopi": "hospitality",
            "Tabby": "financial_services", "noon": "ecommerce",
            "Dubizzle": "local_services", "Huspy": "property_real_estate",
            "Sarwa": "financial_services", "CAFU": "local_services",
            "Alaan": "financial_services",
        }
        return [
            {"url": url, "official_website": url, "title": company, "company": company, "country": country,
             "business_category": categories[company], "niche": categories[company],
             "source": "direct_official_site_feed", "public_listing": True}
            for company, url, country in self.DIRECT_B2B_FEED
            if not is_blocked_domain(url)
        ]

    def prime(self, engine, stage_results, *, staged_count=lambda: 0) -> dict:
        before = int(staged_count())
        goal = max(1, min(20, int(getattr(engine, "discovery_target_count", self.minimum_dispatch_candidates))))
        targets_seen = 0
        errors = []
        run_index = int(os.getenv("GITHUB_RUN_NUMBER") or os.getenv("GITHUB_RUN_ID") or "0")
        batch = get_catalyst_batch(run_index, batch_size=20)
        try:
            # Bound official-site crawling to 60 seconds so a slow directory or
            # origin cannot consume the entire Hunter cycle.
            original_deadline = engine.deadline
            feed_deadline = time.monotonic() + 60.0
            engine.deadline = min(original_deadline, feed_deadline) if original_deadline is not None else feed_deadline
            feed_started = time.monotonic()
            logger = __import__("logging").getLogger(__name__)
            logger.info("[SOURCE] direct_feed: started targets=%s budget_seconds=60", len(batch))
            try:
                for target in batch:
                    if int(staged_count()) >= goal or time.monotonic() >= engine.deadline:
                        break
                    targets_seen += 1
                    try:
                        stage_results([target])
                    except Exception as exc:
                        errors.append(type(exc).__name__)
            finally:
                elapsed = time.monotonic() - feed_started
                engine.deadline = original_deadline
                logger.info("[SOURCE] direct_feed: completed targets=%s staged=%s time=%.2fs",
                            targets_seen, max(0, int(staged_count()) - before), elapsed)
                if elapsed >= 60.0:
                    logger.warning("[SOURCE] direct_feed: timeout after 60s, collected_targets=%s", targets_seen)
            # OSM direct-email metadata is a secondary fallback if official-site
            # crawling did not produce enough eligible, registry-verified leads.
            if int(staged_count()) < goal and (engine.deadline is None or time.monotonic() < engine.deadline):
                try:
                    direct_contacts = engine._overpass("commercial contacts with explicit email tags")
                    targets_seen += len(direct_contacts)
                    if direct_contacts:
                        stage_results(direct_contacts)
                except Exception as exc:
                    errors.append("OVERPASS_" + type(exc).__name__)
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


def get_catalyst_batch(run_index: int = 0, batch_size: int = 20) -> list[dict]:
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
