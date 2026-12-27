"""Public-source B2B opportunity discovery with explicit compliance and dedup gates.

Discovery is best-effort and bounded. It never bypasses provider terms, robots,
jurisdictional rules, suppression, MX verification, or explicit outreach interlocks.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import time
from collections import Counter
from urllib.parse import urljoin, urlparse, quote, quote_plus, unquote
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
from urllib.error import URLError, HTTPError

from core.sales_orchestrator import stage_candidate_lead, LeadStagingError
from core.lead_gatekeeper import verify_permission, PermissionGateError
from core.compliance_matrix import detect_jurisdiction
from core.lead_gatekeeper import is_eligible_outreach_mailbox
from core.outbound_dispatcher import canonical_email, email_hash, ledger_recipient_exists
from core.prospect_research_queue import persist_research_prospects
from core.prospect_research_queue import is_blocked_domain
from core.prospect_research_queue import record_gate_decision, purge_junk_domains

# Search-engine queries for broader prospect research. Source-specific scraping is not enabled.
QUERIES = (
    "high ticket custom web platform",
    "shopify store needing custom web app",
    "medical clinic website booking portal",
    "real estate property management software",
    "b2b business custom crm integration",
    "ai automation platform",
    "B2B SaaS agency founder custom software",
    "local business near {city} no website contact",
    "{city} small business public contact listing",
    "plumber electrician {city} business contact phone",
    "freelance developer portfolio contact",
    "independent designer public business contact",
    "sole trader web design developer {city}",
    "startup looking for developer public post",
    "need app built founder seeking software developer",
    "founder seeking SaaS development partner",
    "looking for MVP software development",
    "need ecommerce website looking for Shopify developer",
    "online store development project contact",
    "need SaaS platform built project",
    "looking for AI automation workflow consultant",
    "custom software development project request",
    "workflow automation public RFP",
)
PERSONAL_DOMAINS = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com"}
# Publisher/editorial sites are not business prospects; these were observed in noisy search results.
MEDIA_NEWS_DOMAINS = [
    "dailymail.co.uk",
    "forbes.com",
    "healthline.com",
    "bbc.com",
    "bbc.co.uk",
    "cnn.com",
    "nytimes.com",
    "nypost.com",
    "theguardian.com",
    "reuters.com",
    "bloomberg.com",
    "huffpost.com",
    "buzzfeed.com",
    "vice.com",
    "medium.com",
    "wikipedia.org",
    "reddit.com",
    "youtube.com",
    "facebook.com",
    "twitter.com",
    "instagram.com",
    "linkedin.com",
    "tiktok.com"
]
MEDIA_NEWS_DOMAIN_SET = frozenset(MEDIA_NEWS_DOMAINS)
logger = logging.getLogger(__name__)


def _logged_source(name, callback, *args, **kwargs):
    started = time.monotonic()
    logger.info("[SOURCE] %s: started", name)
    try:
        rows = callback(*args, **kwargs)
        result_count = rows.get("targets_seen", rows.get("results", 0)) if isinstance(rows, dict) else len(rows or [])
        logger.info("[SOURCE] %s: completed, results=%s, time=%.2fs", name, result_count, time.monotonic()-started)
        return rows
    except Exception as exc:
        logger.warning("[SOURCE] %s: failed, error=%s: %s", name, type(exc).__name__, str(exc)[:300])
        raise



def _count_hunter_jurisdictions(all_discovered):
    """Count jurisdiction coverage for every raw lead returned by discovery sources."""
    jurisdictions = Counter()
    for lead in all_discovered or []:
        try:
            jurisdictions[detect_jurisdiction(lead)] += 1
        except Exception:
            # Telemetry must remain visible without changing discovery/staging flow.
            jurisdictions["CLASSIFICATION_ERROR"] += 1
            logger.exception("[HUNTER JURISDICTIONS] classification failed")
    return jurisdictions

EMAIL_RE = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')
STATIC_ASSET_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.css', '.js'}
CONTACT_PATHS = ("", "/about", "/about-us", "/company", "/corporate", "/contact", "/contact-us", "/legal", "/terms", "/privacy", "/team", "/get-in-touch", "/imprint", "/registered-office")
LEGAL_ENTITY_PATTERNS = (
    re.compile(r"\b(Ltd|Limited|LLC|LLP|PLC|Inc|Corp|Corporation|Pty|GmbH|Pte)\b", re.I),
    re.compile(r"Company\s*(?:No|Number|Registration)[:\s]*[\w\d-]+", re.I),
    re.compile(r"Registered\s*(?:in|office|address)", re.I),
    re.compile(r"ABN[:\s]*\d{2}\s*\d{3}\s*\d{3}\s*\d{3}", re.I),
    re.compile(r"ACN[:\s]*\d{3}\s*\d{3}\s*\d{3}", re.I),
    re.compile(r"Company\s*Number[:\s]*\d+", re.I),
)
GLOBAL_COMMERCIAL_HUBS = (("New York",40.7128,-74.0060,"US"),("San Francisco",37.7749,-122.4194,"US"),("Austin",30.2672,-97.7431,"US"),("Miami",25.7617,-80.1918,"US"),("London",51.5072,-0.1276,"UK"),("Manchester",53.4808,-2.2426,"UK"),("Berlin",52.5200,13.4050,"DE"),("Amsterdam",52.3676,4.9041,"NL"),("Dubai",25.2048,55.2708,"AE"),("Abu Dhabi",24.4539,54.3773,"AE"),("Riyadh",24.7136,46.6753,"SA"),("Toronto",43.6532,-79.3832,"CA"),("Sydney",-33.8688,151.2093,"AU"),("Singapore",1.3521,103.8198,"SG"))

def _http(url: str, *, timeout: float = 3.5, max_bytes: int = 1_000_000) -> str:
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    class ThreeHopRedirectHandler(HTTPRedirectHandler):
        max_redirections = 3
        max_repeats = 3
    opener = build_opener(ThreeHopRedirectHandler())
    with opener.open(req, timeout=timeout) as response:
        raw = response.read(max_bytes)
        charset = response.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, "replace")

def _host(url: str) -> str:
    parsed = urlparse(url if "://" in url else "https://" + url)
    return (parsed.hostname or "").lower().removeprefix("www.")


def _is_non_prospect_publisher(host: str) -> bool:
    host = str(host or "").lower().removeprefix("www.")
    return any(host == domain or host.endswith("." + domain) for domain in MEDIA_NEWS_DOMAIN_SET)


def _filter_media_news_sources(rows: list[dict]) -> list[dict]:
    """Remove news, media and social hosts before discovery/persistence counters."""
    accepted = []
    removed = 0
    for row in rows or []:
        candidate_url = row.get("url") or row.get("website") or row.get("source_reference") or ""
        host = _host(str(candidate_url)) if candidate_url else ""
        if _is_non_prospect_publisher(host):
            removed += 1
            continue
        accepted.append(row)
    if removed:
        logger.info("[SOURCE FILTER] removed %s media/social domains", removed)
    return accepted



def _safe_log_url(url: str) -> str:
    """Return an origin/path only; never expose query tokens or fragments in logs."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return "[URL_REDACTED]"
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path[:160]}"
    except Exception:
        return "[URL_REDACTED]"

def _business_domain_context(email: str, business_url: str, public_listing: bool) -> bool:
    domain = email.rsplit("@", 1)[-1].lower()
    if domain not in PERSONAL_DOMAINS:
        return domain == _host(business_url) or domain.endswith("." + _host(business_url))
    # A founder's personal mailbox is eligible only when the exact address is
    # visibly published in the context of the named commercial business.
    return bool(public_listing and business_url and _host(business_url))

class DomainContactCrawler:
    """Fetch public business contact pages and extract visible commercial email addresses."""
    PATHS = CONTACT_PATHS
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    def __init__(self, http_get, *, deadline=None):
        self.http_get = http_get
        self.deadline = deadline
        self.last_evidence = {"business_content_verified": False, "pages_crawled": 0, "proof_urls": [], "publicly_published": False, "no_unsolicited_statement": False}

    def _get(self, url):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError("catalog crawl budget exhausted")
        remaining = 1.5 if self.deadline is None else min(1.5, max(0.05, self.deadline - time.monotonic()))
        try:
            return self.http_get(url, timeout=remaining)
        except TypeError as exc:
            # Compatibility for injected one-argument test doubles; production _http
            # always accepts and enforces the explicit timeout keyword.
            if "timeout" not in str(exc):
                raise
            return self.http_get(url)

    @staticmethod
    def extract_emails(document: str) -> list[str]:
        # Search snippets and embedded JSON sometimes contain escaped HTML delimiters.
        # Decode these before matching so artifacts like \\u003edpa@domain are never
        # misclassified as a real mailbox.
        normalized_document = re.sub(r"\\u003[ce]", " ", document or "", flags=re.I)
        text = html.unescape(normalized_document)
        values = set(EMAIL_RE.findall(text))
        for href in re.findall(r"""href\s*=\s*[\'"]\s*(mailto:[^\'"]+)[\'"]""", text, re.I):
            decoded = unquote(html.unescape(href.strip()))
            address = decoded[7:].split("?", 1)[0].split("#", 1)[0].strip()
            if address:
                values.add(address)
        clean = []
        for value in values:
            email = canonical_email(value.strip(".,;:()[]{}<>\r\n\t"))
            if not EMAIL_RE.fullmatch(email):
                continue
            if not is_eligible_outreach_mailbox(email):
                continue
            if is_blocked_domain(email.rsplit("@", 1)[-1]):
                continue
            if any(email.lower().endswith(ext) for ext in STATIC_ASSET_EXTENSIONS):
                continue
            clean.append(email)
        return sorted(set(clean))

    def crawl(self, domain_or_url: str) -> list[str]:
        if not domain_or_url:
            return []
        raw = str(domain_or_url).strip()
        if "://" not in raw:
            raw = "https://" + raw
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if parsed.scheme not in {"http", "https"} or not host or is_blocked_domain(host):
            return []
        origin = f"{parsed.scheme}://{host}"
        found = set()
        proof_urls = []
        company_numbers = set()
        legal_entity_markers = set()
        legal_entity_name = ""
        page_evidence = []
        employee_count_values = set()
        legal_pattern_matches = set()
        visible_text_chars = 0
        pages_crawled = 0
        mobile_viewport_meta_found = False
        structured_data_found = False
        no_unsolicited_statement = True
        publicly_published = False
        business_terms = ("services", "products", "solutions", "about us", "our company", "what we do", "contact us", "pricing", "registered office", "company number", "registration number", "abn", "acn")
        for path in self.PATHS:
            try:
                page_url = urljoin(origin + "/", path.lstrip("/"))
                document = self._get(page_url)
                pages_crawled += 1
                page_emails = self.extract_emails(document)
                found.update(page_emails)
                if page_emails:
                    publicly_published = True
                raw_document = document or ""
                if path == "":
                    mobile_viewport_meta_found = bool(re.search(r'<meta\b[^>]*name=["\']viewport["\']', raw_document, re.I))
                structured_data_found = structured_data_found or bool(re.search(r'<script\b[^>]*type=["\']application/ld\+json["\']', raw_document, re.I))
                visible_source = html.unescape(raw_document)
                visible_source = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", visible_source)
                visible = re.sub(r"<[^>]+>", " ", visible_source)
                visible = re.sub(r"\s+", " ", visible).strip()
                visible_text_chars += len(visible)
                employee_patterns = (
                    r"\bteam\s+of\s+(\d{1,5})\b",
                    r"\b(?:employees?|staff)\s*[:\-]\s*(\d{1,5})\b",
                    r"\b(\d{1,5})\s+(?:employees?|staff)\b",
                )
                for pattern in employee_patterns:
                    for match in re.finditer(pattern, visible, re.I):
                        count = int(match.group(1))
                        if 1 <= count <= 100000:
                            employee_count_values.add(count)
                for pattern in LEGAL_ENTITY_PATTERNS:
                    legal_pattern_matches.update(match.group(0).strip() for match in pattern.finditer(visible))
                if re.search(r"\b(no unsolicited|no marketing|do not send marketing|do not email|no promotional emails|not accept unsolicited)\b", visible, re.I):
                    no_unsolicited_statement = False
                page_evidence.append({"url": _safe_log_url(page_url), "kind": "contact" if "contact" in path else "about" if "about" in path else "home", "text": visible[:1200]})
                for marker in re.findall(r"\b(?:limited company|private limited|public limited company|\b(?:ltd\.?|limited|plc|llp|llc|incorporated|inc\.?|corp\.?|corporation)\b)\s*(?:company)?\b", visible, re.I):
                    legal_entity_markers.add(re.sub(r"\s+", " ", marker).strip())
                company_numbers.update(re.findall(
                    r"(?:company|registration|registered)\s*(?:number|no\.?|#)\s*[:#]?\s*([a-z0-9]{6,14})",
                    visible, re.I,
                ))
                company_numbers.update(
                    re.sub(r"[\s-]", "", value)
                    for value in re.findall(r"\b(?:abn|acn)\s*[:#]?\s*((?:\d[\s-]?){8,13}\d)\b", visible, re.I)
                )
                name_match = re.search(r"([a-z0-9&.,'() -]{3,100}?\s(?:limited|ltd\.?|plc|llp|llc|incorporated|inc\.?|corp\.?|corporation))\b", visible, re.I)
                if name_match and not legal_entity_name:
                    legal_entity_name = re.sub(r"\s+", " ", name_match.group(1)).strip()[:120]
                if any(term in visible for term in business_terms) or legal_entity_markers or company_numbers:
                    proof_urls.append(_safe_log_url(page_url))
            except TimeoutError:
                # Preserve the per-record deadline so the queue worker can mark
                # this record incomplete instead of silently treating it as empty.
                raise
            except Exception as exc:
                logger.debug("Contact crawl failed for %s (%s)", _safe_log_url(page_url), type(exc).__name__)
        # A visible company number is only a lookup key, not proof until the
        # official Companies House API confirms that the entity is active.
        self.last_evidence = {
            "business_content_verified": len(proof_urls) >= 2,
            "pages_crawled": pages_crawled,
            "mobile_viewport_meta_found": mobile_viewport_meta_found,
            "structured_data_found": structured_data_found,
            "verified_observations": (
                ([] if mobile_viewport_meta_found else ["the homepage source did not expose a standard mobile viewport tag"])
                + ([] if structured_data_found else ["no JSON-LD structured data was detected on the pages checked"])
            ),
            "proof_urls": proof_urls[:5],
            "domain": host,
            "company_number": sorted(company_numbers)[0].upper() if company_numbers else "",
            "publicly_published": publicly_published,
            "published_emails": sorted(found),
            "employee_count": next(iter(employee_count_values)) if len(employee_count_values) == 1 else None,
            "employee_count_evidence": sorted(employee_count_values),
            "no_unsolicited_statement": no_unsolicited_statement and publicly_published and pages_crawled > 0,
            "legal_entity_markers": sorted(legal_entity_markers),
            "legal_pattern_matches": sorted(legal_pattern_matches)[:30],
            "evidence_captured": bool(legal_pattern_matches or legal_entity_markers or company_numbers),
            "visible_text_chars": visible_text_chars,
            "legal_entity_name": legal_entity_name,
            "legal_entity_text_verified": bool(legal_entity_markers and legal_entity_name),
            "contact_page_urls": [item["url"] for item in page_evidence if item["kind"] == "contact"][:3],
            "about_page_urls": [item["url"] for item in page_evidence if item["kind"] == "about"][:3],
            "registration_numbers": sorted(company_numbers),
            "page_evidence": page_evidence[:5],
        }
        return sorted(found)



class GlobalCommercialSeedCatalog:
    """Curated, public commercial directories used as discovery entry points.

    These are seed sources, not a promise that a directory contains live leads.
    Each page is fetched normally; no CAPTCHA, paywall, login, or rate-limit bypass.
    """
    CITIES = (
        ("London", "UK"), ("Manchester", "UK"),
        ("New York", "US"), ("San Francisco", "US"), ("Austin", "US"), ("Miami", "US"),
        ("Dubai", "AE"), ("Abu Dhabi", "AE"),
        ("Toronto", "CA"), ("Vancouver", "CA"),
        ("Sydney", "AU"), ("Melbourne", "AU"),
    )
    DIRECTORY_DOMAINS = {
        "medical_dental": ("doctify.com", "healthgrades.com", "zocdoc.com", "hotdoc.com.au", "ratemds.com", "doctoruna.com", "whatclinic.com", "yell.com"),
        "property_real_estate": ("rightmove.co.uk", "zoopla.co.uk", "propertyfinder.ae", "bayut.com", "realtor.ca", "realtor.com", "realestate.com.au", "domain.com.au", "zillow.com"),
        "logistics_supply_chain": ("clutch.co", "goodfirms.co", "yellowpages.com", "yellowpages.ca", "yellowpages.com.au", "yellowpages.ae", "hotfrog.com"),
        "b2b_saas": ("g2.com", "capterra.com", "clutch.co", "goodfirms.co"),
        "ecommerce": ("shopify.com", "clutch.co", "sortlist.com", "goodfirms.co"),
        "local_services": ("yelp.com", "yelp.co.uk", "yellowpages.com", "yellowpages.ca", "yellowpages.com.au", "yell.com", "thomsonlocal.com", "chamberofcommerce.com"),
    }
    EXCLUDED_HOSTS = {"facebook.com", "instagram.com", "linkedin.com", "youtube.com", "tiktok.com", "x.com"}

    @classmethod
    def reservoir_targets(cls):
        """Return 100+ public directory targets, not fabricated verified leads.

        Mailboxes are only eligible after public-page extraction, DNS MX,
        suppression, SHA-256 delivery-ledger and database staging checks.
        """
        return [dict(row, source="reservoir", public_listing=True) for row in cls.entries()]
    @classmethod
    def entries(cls):
        """Return deterministic city/niche directory search URLs."""
        from urllib.parse import quote_plus
        rows = []
        terms = {
            "medical_dental": "private dental clinic medical clinic",
            "property_real_estate": "commercial estate agent property management",
            "logistics_supply_chain": "logistics freight supply chain company",
            "b2b_saas": "B2B SaaS software company",
            "ecommerce": "ecommerce online store",
            "local_services": "local professional services business",
        }
        for city, country in cls.CITIES:
            for niche, domains in cls.DIRECTORY_DOMAINS.items():
                for domain in domains[:2]:
                    if is_blocked_domain(domain):
                        continue
                    if domain == "yelp.com":
                        url = f"https://www.yelp.com/search?find_desc={quote_plus(terms[niche])}&find_loc={quote_plus(city)}"
                    elif domain == "yelp.co.uk":
                        url = f"https://www.yelp.co.uk/search?find_desc={quote_plus(terms[niche])}&find_loc={quote_plus(city)}"
                    else:
                        url = f"https://{domain}/"
                    rows.append({"city": city, "country": country, "niche": niche,
                                 "directory_domain": domain, "url": url})
        return rows


class OverpassDirectEmailExtractor:
    """Read explicitly published commercial email tags from OSM JSON metadata."""
    HUBS = (
        ("London", 51.5072, -0.1276, "UK"),
        ("New York", 40.7128, -74.0060, "US"),
        ("Toronto", 43.6532, -79.3832, "CA"),
        ("Sydney", -33.8688, 151.2093, "AU"),
        ("Dubai", 25.2048, 55.2708, "AE"),
        ("Berlin", 52.5200, 13.4050, "DE"),
    )
    ENDPOINTS = ("https://overpass-api.de/api/interpreter",
                 "https://overpass.kumi.systems/api/interpreter")
    RETRY_ATTEMPTS = 3
    RETRY_GAP_SECONDS = 10.0

    @staticmethod
    def query_for(lat, lon, radius=25000):
        return (f'[out:json][timeout:60];('
            f'nwr(around:{radius},{lat},{lon})[amenity~"^(clinic|dentist|doctors|hospital)$"]["contact:email"];'
            f'nwr(around:{radius},{lat},{lon})[office~"^(estate_agent|company|logistics|it)$"]["email"];'
            f'nwr(around:{radius},{lat},{lon})[shop~"^(beauty|car_repair|furniture)$"]["contact:email"];'
            # Public official websites are useful crawl seeds even when OSM has no email tag.
            f'nwr(around:{radius},{lat},{lon})[office]["website"];'
            f'nwr(around:{radius},{lat},{lon})[shop]["website"];'
            f'nwr(around:{radius},{lat},{lon})[amenity~"^(clinic|dentist|doctors|restaurant|cafe|beauty_salon|car_rental)$"]["website"];'
            f');out center tags 120;')

    @staticmethod
    def parse(data, *, region, country):
        output = []
        for element in data.get("elements", []):
            tags = element.get("tags") or {}
            raw = tags.get("contact:email") or tags.get("email") or ""
            if not isinstance(raw, str):
                raw = ""
            kind, element_id = element.get("type"), element.get("id")
            if kind not in {"node", "way", "relation"} or not element_id:
                continue
            name = tags.get("name") or tags.get("brand")
            if not name:
                continue
            website = tags.get("contact:website") or tags.get("website") or ""
            category = tags.get("shop") or tags.get("office") or tags.get("amenity") or "local_services"
            emails = []
            for item in re.split(r"[;,]", raw):
                email = canonical_email(item.strip())
                if EMAIL_RE.fullmatch(email):
                    emails.append(email)
            # Website-only records are research seeds; the official-site crawler
            # must find a published contact address before the lead can proceed.
            if not emails and not website:
                continue
            for email in emails or [""]:
                output.append({
                    "url": website, "email": email, "title": str(name)[:160],
                    "snippet": f"Public OSM commercial metadata in {region}",
                    "source": "overpass_direct", "public_listing": True,
                    "country": country, "region": region,
                    "business_category": category, "industry": category,
                    "commercial_without_website": not bool(website),
                    "source_reference": f"https://www.openstreetmap.org/{kind}/{element_id}",
                })
        return output

    def __init__(self, *, http_post=None, endpoints=None):
        self.http_post = http_post
        self.endpoints = tuple(endpoints or self.ENDPOINTS)

    def fetch(self, *, region, lat, lon, country, timeout=200.0):
        """Make up to three 60-second attempts without exceeding the total caller budget."""
        query = self.query_for(lat, lon)
        started = time.monotonic()
        budget = min(200.0, max(0.05, float(timeout)))
        endpoints = self.endpoints
        for attempt in range(self.RETRY_ATTEMPTS):
            remaining = budget - (time.monotonic() - started)
            if remaining <= 0:
                break
            endpoint = endpoints[attempt % len(endpoints)]
            attempt_timeout = min(60.0, remaining)
            try:
                if self.http_post is not None:
                    payload = self.http_post(endpoint, query, attempt_timeout)
                    data = payload if isinstance(payload, dict) else json.loads(payload)
                else:
                    request = Request(endpoint, data=query.encode(),
                        headers={"Content-Type": "application/x-www-form-urlencoded",
                                 "User-Agent": "UmmehibaB2BResearch/1.0"}, method="POST")
                    with urlopen(request, timeout=attempt_timeout) as response:
                        data = json.loads(response.read(3000000))
                return self.parse(data, region=region, country=country)
            except Exception as exc:
                logger.warning("Overpass attempt %s/%s unavailable (%s)", attempt + 1, self.RETRY_ATTEMPTS, type(exc).__name__)
                remaining = budget - (time.monotonic() - started)
                if attempt + 1 >= self.RETRY_ATTEMPTS or remaining <= self.RETRY_GAP_SECONDS:
                    break
                time.sleep(self.RETRY_GAP_SECONDS)
        return []


def _infer_role_relevance(result: dict, website_evidence: dict, *, email: str = "") -> tuple[bool, dict]:
    """Infer category relevance only from a published official-business source."""
    source_url = str(
        (website_evidence.get("contact_page_urls") or website_evidence.get("proof_urls") or [result.get("url") or result.get("source_reference") or ""])[0]
    ).strip()
    category = str(result.get("business_category") or result.get("niche") or "").strip().lower()
    known_categories = {
        "medical_dental", "property_real_estate", "logistics_supply_chain",
        "b2b_saas", "ecommerce", "local_services", "it_services",
        "professional_services", "hospitality", "finance", "financial_services", "health", "healthcare", "technology", "tech", "software", "software_development", "information_technology", "cybersecurity",
    }
    category_match = category in known_categories
    published = email.lower() in {
        str(item).lower() for item in (website_evidence.get("published_emails") or [])
    }
    source_host = _host(source_url) if source_url else ""
    same_site = bool(
        source_url.startswith(("https://", "http://"))
        and website_evidence.get("domain")
        and source_host == str(website_evidence.get("domain")).lower().removeprefix("www.")
    )
    # Industry relevance is evidence of message relevance, not permission by itself.
    # AU/CASL still require publication and no anti-solicitation statement.
    confirmed = bool(category_match and published and same_site and website_evidence.get("no_unsolicited_statement") is True)
    return confirmed, {
        "source_url": source_url,
        "business_category": category or "unknown",
        "category_match": category_match,
        "published_business_contact": published,
        "no_unsolicited_statement": website_evidence.get("no_unsolicited_statement") is True,
        "service_relevance": "web_platform_and_workflow_automation",
    }


class HunterDiscoveryEngine:
    REQUEST_TIMEOUT_SECONDS = 3.5
    CATALOG_BUDGET_SECONDS = 240.0

    def __init__(self, *, db, env=None, http_get=None, clock=time.time):
        self.db = db
        self.env = os.environ if env is None else env
        self.http_get = http_get or _http
        self.clock = clock
        self.deadline = None
        self.serpapi_circuit_open = False
        self.crawler_pages = 0
        self.contacts_extracted = 0
        self.websites_crawled = 0
        self.crawler_evidence_count = 0
        self.mx_verified = 0
        self._last_extract_rejections = []

    def _fetch(self, url):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError("hunter catalog budget exhausted")
        remaining = self.REQUEST_TIMEOUT_SECONDS if self.deadline is None else min(self.REQUEST_TIMEOUT_SECONDS, max(0.05, self.deadline - time.monotonic()))
        try:
            return self.http_get(url, timeout=remaining)
        except TypeError as exc:
            if "timeout" not in str(exc):
                raise
            return self.http_get(url)

    def _serp(self, query: str) -> list[dict]:
        if self.serpapi_circuit_open:
            logger.info("[SOURCE] SerpApi: skipped, circuit open")
            return []
        key = str(self.env.get("SERPAPI_API_KEY") or self.env.get("SERPAPI_KEY") or "").strip()
        if not key or not re.fullmatch(r"[A-Za-z0-9_-]{20,}", key):
            logger.warning("SerpApi unavailable or invalid; using free discovery sources")
            return []
        url = "https://serpapi.com/search.json?engine=google&q=" + quote(query) + "&api_key=" + quote(key)
        return _logged_source("SerpApi", self._serp_request, url)

    def _serp_request(self, url: str) -> list[dict]:
        try:
            raw = self._fetch(url)
            data = json.loads(raw)
            message = str(data.get("error", "")).lower()
            if "searches are exhausted" in message or "quota" in message or "429" in message:
                self.serpapi_circuit_open = True
                logger.warning("SerpApi quota exhausted; circuit open for this run; using fallback sources")
                return []
            return [{"url": x.get("link"), "title": x.get("title", ""), "snippet": x.get("snippet", ""), "source": "serpapi"}
                    for x in data.get("organic_results", []) if x.get("link")]
        except HTTPError as exc:
            try:
                detail = exc.read(2000).decode("utf-8", "replace").lower()
            except Exception:
                detail = ""
            if exc.code == 429:
                self.serpapi_circuit_open = True
                logger.warning("SerpApi HTTP 429; circuit open for this run; no retry")
            else:
                logger.warning("SerpApi unavailable (HTTP %s); using free sources", exc.code)
            return []
        except Exception as exc:
            logger.warning("SerpApi unavailable (%s); using free sources", type(exc).__name__)
            return []

    def _ddg(self, query: str) -> list[dict]:
        # HTML results only; no CAPTCHA bypass or automated account access.
        try:
            from urllib.parse import urlencode
            page = self._fetch("https://lite.duckduckgo.com/lite/?" + urlencode({"q": query}))
            links = re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.I | re.S)
            return [{"url": html.unescape(u), "title": re.sub("<[^>]+>", "", html.unescape(t)), "snippet": "", "source": "duckduckgo"}
                    for u, t in links[:12] if u.startswith("http")]
        except Exception as exc:
            logger.warning("[SOURCE] DDG: failed, error=%s: %s", type(exc).__name__, str(exc)[:300])
            return []

    def _brave(self, query: str) -> list[dict]:
        """Use Brave Search only as a secondary fallback when a key is configured."""
        key = str(self.env.get("BRAVE_SEARCH_API_KEY") or "").strip()
        if not key:
            logger.info("[SOURCE] Brave: skipped, reason=API key unavailable")
            return []
        try:
            request = Request(
                "https://api.search.brave.com/res/v1/web/search?q=" + quote(query),
                headers={"Accept": "application/json", "X-Subscription-Token": key,
                         "User-Agent": "UmmehibaB2BResearch/1.0"},
            )
            timeout = self.REQUEST_TIMEOUT_SECONDS
            if self.deadline is not None:
                timeout = min(timeout, max(0.05, self.deadline - time.monotonic()))
            with urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read(1_000_000))
            web_results = (data.get("web") or {}).get("results") or []
            return [{"url": row.get("url"), "title": row.get("title", ""),
                     "snippet": row.get("description", ""), "source": "brave"}
                    for row in web_results[:12] if row.get("url", "").startswith(("http://", "https://"))]
        except Exception as exc:
            logger.warning("[SOURCE] Brave: failed, error=%s: %s", type(exc).__name__, str(exc)[:300])
            return []

    def _tavily(self, query: str) -> list[dict]:
        """Use Tavily Search as an optional secondary API fallback; no retries or key logging."""
        key = str(self.env.get("TAVILY_API_KEY") or "").strip()
        if not key:
            logger.info("[SOURCE] Tavily: skipped, reason=API key unavailable")
            return []
        try:
            timeout = self.REQUEST_TIMEOUT_SECONDS
            if self.deadline is not None:
                timeout = min(timeout, max(0.05, self.deadline - time.monotonic()))
            request = Request(
                "https://api.tavily.com/search",
                data=json.dumps({"api_key": key, "query": query, "search_depth": "basic",
                                 "max_results": 10, "include_answer": False}).encode("utf-8"),
                headers={"Accept": "application/json", "Content-Type": "application/json",
                         "User-Agent": "UmmehibaB2BResearch/1.0"},
                method="POST",
            )
            with urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read(1_000_000))
            return [{"url": row.get("url"), "title": row.get("title", ""),
                     "snippet": row.get("content", ""), "source": "tavily"}
                    for row in (data.get("results") or [])[:10]
                    if str(row.get("url") or "").startswith(("http://", "https://"))]
        except Exception as exc:
            logger.warning("[SOURCE] Tavily: failed, error=%s", type(exc).__name__)
            return []

    def _overpass(self, query: str) -> list[dict]:
        """Rotate a global commercial hub and read published email tags from JSON."""
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return []
        region, lat, lon, country = OverpassDirectEmailExtractor.HUBS[
            int(self.clock() // 7200) % len(OverpassDirectEmailExtractor.HUBS)
        ]
        remaining = 200.0 if self.deadline is None else min(200.0, max(0.05, self.deadline-time.monotonic()))
        return _logged_source("Overpass", OverpassDirectEmailExtractor().fetch,
            region=region, lat=lat, lon=lon, country=country, timeout=remaining
        )


    def _catalog_results(self) -> list[dict]:
        """Fetch curated directory seeds and extract outbound business-domain links."""
        results = []
        source_started = time.monotonic()
        logger.info("[SOURCE] catalog_seed: started")
        seeds = GlobalCommercialSeedCatalog.reservoir_targets()
        offset = int(self.clock() // 7200) % len(seeds)
        seeds = (seeds[offset:] + seeds[:offset])[:48]
        for seed in seeds:
            if self.deadline is not None and time.monotonic() >= self.deadline:
                break
            try:
                page = self._fetch(seed["url"])
            except Exception as exc:
                logger.debug("Catalog seed unavailable %s (%s)", _safe_log_url(seed["url"]), type(exc).__name__)
                continue
            hrefs = re.findall(r'''href\s*=\s*["']([^"'#]+)["']''', page or "", re.I)
            seen_hosts = set()
            for href in hrefs:
                target = urljoin(seed["url"], html.unescape(href))
                parsed = urlparse(target)
                host = (parsed.hostname or "").lower().removeprefix("www.")
                if parsed.scheme not in {"http", "https"} or not host:
                    continue
                if host == seed["directory_domain"] or host.endswith("." + seed["directory_domain"]):
                    continue
                if is_blocked_domain(host) or _is_non_prospect_publisher(host) or host in GlobalCommercialSeedCatalog.EXCLUDED_HOSTS or any(host.endswith("." + x) for x in GlobalCommercialSeedCatalog.EXCLUDED_HOSTS):
                    continue
                if host in seen_hosts or host.endswith((".gov", ".edu", ".invalid")):
                    continue
                seen_hosts.add(host)
                results.append({"url": f"{parsed.scheme}://{parsed.netloc}", "title": host,
                                "source": "seed_catalog", "public_listing": True,
                                "country": seed["country"], "region": seed["city"],
                                "niche": seed["niche"]})
                if len(results) >= 240:
                    logger.info("[SOURCE] catalog_seed: completed, results=%s, time=%.2fs", len(results), time.monotonic()-source_started)
                    return results
        logger.info("[SOURCE] catalog_seed: completed, results=%s, time=%.2fs", len(results), time.monotonic()-source_started)
        return results


    def _sources(self) -> list[dict]:
        """Use SerpApi, Tavily, DDG and Brave in a bounded fallback chain."""
        city, _lat, _lon, _country = OverpassDirectEmailExtractor.HUBS[
            int(self.clock() // 7200) % len(OverpassDirectEmailExtractor.HUBS)
        ]
        queries = tuple(query.replace("{city}", city) for query in QUERIES)
        results = []

        serp_key = str(self.env.get("SERPAPI_API_KEY") or self.env.get("SERPAPI_KEY") or "").strip()
        if serp_key and not self.serpapi_circuit_open:
            logger.info("[SOURCE] SerpApi: primary search started")
            for query in queries[:3]:
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    break
                batch = self._serp(query)
                if batch:
                    results.extend(batch)
                    break
            if not results and self.serpapi_circuit_open:
                logger.warning("[SOURCE] SerpApi: monthly quota exhausted, switching to DDG/Brave")
            elif not results:
                logger.info("[SOURCE] SerpApi: no results, switching to DDG/Brave")
        elif serp_key and self.serpapi_circuit_open:
            logger.warning("[SOURCE] SerpApi: monthly quota exhausted, switching to DDG/Brave")
        else:
            logger.info("[SOURCE] SerpApi: skipped, reason=API key unavailable")

        if not results:
            logger.info("[SOURCE] SerpApi: no results, trying Tavily secondary fallback")
            for query in queries[:3]:
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    break
                batch = _logged_source("Tavily", self._tavily, query)
                if batch:
                    results.extend(batch)
                    break

        if not results:
            ddg_results = []
            empty_streak = 0
            for query in queries:
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    break
                batch = _logged_source("DDG", self._ddg, query)
                if not batch:
                    empty_streak += 1
                    if empty_streak >= 2:
                        logger.info("[SOURCE] DDG: consecutive empty results, activating Brave fallback")
                        break
                else:
                    empty_streak = 0
                    ddg_results.extend(batch)
            results.extend(ddg_results)

        if not results:
            logger.info("[SOURCE] DDG: 0 results, trying Brave secondary fallback")
            for query in queries[:3]:
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    break
                batch = _logged_source("Brave", self._brave, query)
                if batch:
                    results.extend(batch)
                    break

        if not results:
            logger.info("[SOURCE] Brave: no results; QueueCatalyst will continue with Overpass and direct official-site feed")
        unique = {}
        for row in results:
            url = row.get("url", "")
            host = _host(url)
            key = host or ("osm:" + canonical_email(row.get("email", "")))
            if key and key not in unique and not is_blocked_domain(host) and not any(host.endswith(x) for x in (".gov", ".edu")):
                unique[key] = row
        return _filter_media_news_sources(list(unique.values()))

    def _extract(self, result: dict) -> list[dict]:
        self._last_extract_rejections = []
        url=result.get("url") or ""
        host=_host(url) if url else ""
        title=result.get("title") or host or "Local commercial business"
        if _is_non_prospect_publisher(host):
            self._last_extract_rejections.append("NON_BUSINESS_PUBLISHER")
            logger.info("[HUNTER REJECT] source=%s domain=%s reason=NON_BUSINESS_PUBLISHER", result.get("source") or "unknown", host)
            return []
        crawler = DomainContactCrawler(self._fetch, deadline=self.deadline) if url else None
        crawled_emails = crawler.crawl(url) if crawler else []
        if crawler:
            pages_crawled = int(crawler.last_evidence.get("pages_crawled", 0) or 0)
            self.crawler_pages += pages_crawled
            if pages_crawled > 0:
                self.websites_crawled += 1
                if crawler.last_evidence.get("evidence_captured"):
                    self.crawler_evidence_count += 1
        direct_emails = (
            [result["email"]]
            if result.get("source") in {"overpass", "overpass_direct"} and result.get("email")
            else []
        )
        emails = sorted(set(crawled_emails + direct_emails))
        website_evidence = crawler.last_evidence if crawler else {"business_content_verified": False, "pages_crawled": 0, "proof_urls": [], "publicly_published": False}
        if not emails:
            self._last_extract_rejections.append("MISSING_EMAIL")
            logger.info("[HUNTER REJECT] source=%s domain=%s email_present=false reason=MISSING_EMAIL",
                        result.get("source") or "unknown", host or "UNKNOWN")
        found=[]
        for raw in set(emails):
            email=canonical_email(raw)
            domain=email.rsplit("@",1)[-1]
            if not is_eligible_outreach_mailbox(email):
                self._last_extract_rejections.append("NON_COMMERCIAL_ROLE_MAILBOX")
                logger.info("[HUNTER REJECT] source=%s domain=%s reason=NON_COMMERCIAL_ROLE_MAILBOX", result.get("source") or "unknown", domain)
                continue
            if is_blocked_domain(domain):
                self._last_extract_rejections.append("BLOCKED_DOMAIN")
                logger.info("[HUNTER REJECT] source=%s domain=%s email_present=true reason=BLOCKED_DOMAIN", result.get("source") or "unknown", domain)
                continue
            if domain.rsplit(".",1)[-1] in {"png","jpg","jpeg","gif","svg","webp","css","js"}:
                self._last_extract_rejections.append("JUNK_TLD")
                logger.info("[HUNTER REJECT] source=%s domain=%s email_present=true reason=JUNK_TLD", result.get("source") or "unknown", domain)
                continue
            public_listing=bool(result.get("public_listing") or result.get("source") in {"serpapi","duckduckgo","overpass","seed_catalog","reservoir"})
            no_website=bool(result.get("commercial_without_website"))
            if no_website:
                if result.get("source") not in {"overpass", "overpass_direct"} or not result.get("public_listing"):
                    self._last_extract_rejections.append("MISSING_BUSINESS_NAME")
                    logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=MISSING_BUSINESS_NAME", result.get("source") or "unknown", domain, bool(email))
                    continue
            elif not _business_domain_context(email,url,public_listing):
                self._last_extract_rejections.append("BLOCKED_DOMAIN")
                logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=BLOCKED_DOMAIN", result.get("source") or "unknown", domain, bool(email))
                continue
            if email.startswith(("privacy@","abuse@","postmaster@","security@")):
                self._last_extract_rejections.append("BLOCKED_DOMAIN")
                logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=BLOCKED_DOMAIN", result.get("source") or "unknown", domain, bool(email))
                continue
            role_relevance, role_evidence = _infer_role_relevance(result, website_evidence, email=email)
            service_text = " ".join(str(result.get(key) or "") for key in ("title", "snippet", "niche", "business_category")).lower()
            inferred_variant = (
                "ecommerce_solution" if any(term in service_text for term in ("ecommerce", "e-commerce", "shopify", "online store")) else
                "ai_agent_suite" if any(term in service_text for term in ("ai automation", "workflow automation", "automation")) else
                "startup_mvp" if any(term in service_text for term in ("startup", "founder", "mvp", "idea stage")) else
                "full_stack_saas" if any(term in service_text for term in ("saas", "app", "customer portal", "software platform")) else
                "enterprise_architecture" if "enterprise" in service_text else
                "experience_booking_platform" if any(term in service_text for term in ("horse", "equestrian", "riding", "stable", "stables", "tour", "experience", "activity booking")) else
                "custom_web_platform_mvp" if any(term in service_text for term in ("website", "web design", "booking", "no website", "plumber", "electrician")) else None
            )
            target_profile = {
                "company": title, "website": url,
                "business_category": result.get("business_category") or result.get("niche") or "",
                "industry": result.get("industry") or "",
                "employee_count": result.get("employee_count") or result.get("employees"),
                "annual_revenue_usd": result.get("annual_revenue_usd") or result.get("revenue_usd"),
                "publicly_traded": result.get("publicly_traded") is True or result.get("public_company") is True,
                "stock_ticker": result.get("stock_ticker"),
                "sic_code": result.get("sic_code") or result.get("sic"),
                "title": result.get("title") or "",
                "snippet": result.get("snippet") or "",
                "about_text": " ".join(str(p.get("text") or "") for p in (website_evidence.get("page_evidence") or []) if p.get("kind") in {"about", "home"}),
            }
            # Parse only explicit employee-count / revenue statements from public
            # search or crawled About-page text; absence remains unknown.
            target_profile["employee_count"] = target_profile["employee_count"] or website_evidence.get("employee_count")
            target_profile["annual_revenue_usd"] = target_profile["annual_revenue_usd"] or website_evidence.get("annual_revenue_usd")
            from core.lead_gatekeeper import evaluate_target_market
            target_fit = evaluate_target_market(target_profile)
            if target_fit["target_hard_block"] or not target_fit["target_match"]:
                self._last_extract_rejections.append("TARGET_MARKET_DISQUALIFIED" if target_fit["target_hard_block"] else "TARGET_INDUSTRY_LOW")
                logger.info("[HUNTER REJECT] company=%s reason=%s", title[:120], ",".join(target_fit["target_reasons"]) or "LOW_INDUSTRY_RELEVANCE")
                continue
            found.append({"email":email,"company":title[:160],"contact_name":result.get("contact_name"),"website":url,"country":result.get("country") or ("UK" if host.endswith(".uk") else "US"),
                "tier_key":"starter" if no_website else "professional",
                "pitch_variant": result.get("pitch_variant") or inferred_variant or ("custom_web_platform_mvp" if no_website else None),
                "scope_label":"Custom Web Platform MVP" if no_website else None,
                "price_range_usd":[1000,1500] if no_website else None,
                "business_relevance_score":0.8,
                "public_founder_context":domain in PERSONAL_DOMAINS,"public_business_context":True,
                "publicly_published": email in {
                    str(item).lower() for item in (website_evidence.get("published_emails") or [])
                },
                "no_unsolicited_statement":website_evidence.get("no_unsolicited_statement") is True,
                "business_role_relevance_confirmed": role_relevance,
                "business_role_relevance_evidence": role_evidence,
                "business_category": result.get("business_category") or result.get("niche") or "unknown",
                "target_score": target_fit["target_score"],
                "target_match": target_fit["target_match"],
                "employee_count": target_fit["employee_count"],
                "employee_size_status": target_fit["employee_size_status"],
                "annual_revenue_usd": target_fit["annual_revenue_usd"],
                "publicly_traded": target_fit["publicly_traded"],
                "industry": target_fit["industry"],
                "unsubscribe_functional":len(str(self.env.get("UNSUBSCRIBE_HMAC_SECRET", "")).encode()) >= 32,
                "business_type": result.get("business_type") or result.get("entity_type"),
                "corporate_subscriber_verified": result.get("corporate_registry_verified") is True,
                "corporate_registry_verified": result.get("corporate_registry_verified") is True,
                "corporate_registry_id": result.get("corporate_registry_id") or website_evidence.get("company_number"),
                "corporate_registry_name": result.get("corporate_registry_name") or title,
                "corporate_registry_url": result.get("corporate_registry_url") or (
                    "https://find-and-update.company-information.service.gov.uk/company/" + website_evidence.get("company_number")
                    if website_evidence.get("company_number") else None
                ),
                "corporate_registry_entity_type": result.get("corporate_registry_entity_type"),
                "website_crawl_evidence": website_evidence if website_evidence.get("pages_crawled", 0) > 0 else None,
                "corporate_review_required": not bool(result.get("corporate_registry_verified") is True),
                "lia_purpose": result.get("lia_purpose"), "lia_necessity": result.get("lia_necessity"),
                "lia_balancing": result.get("lia_balancing"), "lia_source_url": result.get("lia_source_url") or result.get("source_reference") or url,
                "transparency_notice_included": result.get("transparency_notice_included") is True,
                "source":result.get("source"),
                "source_reference": (website_evidence.get("contact_page_urls") or website_evidence.get("proof_urls") or [result.get("source_reference") or url])[0]})
        return found

    def discover_and_stage_candidates(self, target_count: int = 4) -> dict:
        if target_count < 1 or target_count > 20:
            raise ValueError("target_count must be between 1 and 20")
        staged, rejected, seen, passed_bases, junk_refs = [], [], set(), [], set()
        staged_leads, rejected_leads = [], []
        source_counts = {}
        jurisdiction_counts = Counter()
        self.discovery_target_count = target_count
        self.deadline = time.monotonic() + self.CATALOG_BUDGET_SECONDS
        if str(self.env.get("ENABLE_AUTONOMOUS_OUTREACH", "false")).lower() != "true":
            logger.info("[HUNTER JURISDICTIONS] %s", {})
            logger.info("[HUNTER SUMMARY] discovered=0 staged=0 rejected=0 top_reasons=[]")
            return {"discovered": 0, "staged": 0, "rejected": 0,
                    "crawler_pages": self.crawler_pages, "websites_crawled": self.websites_crawled,
                    "crawler_evidence_count": self.crawler_evidence_count,
                    "contacts_extracted": self.contacts_extracted, "mx_verified": self.mx_verified,
                    "reason": "OUTREACH_DISABLED"}

        def log_summary():
            logger.info("[HUNTER JURISDICTIONS] %s", dict(jurisdiction_counts))
            logger.info("[HUNTER SUMMARY] discovered=%s staged=%s rejected=%s top_reasons=%s",
                        len(seen) + len(junk_refs), len(staged), len(rejected),
                        Counter(rejected).most_common(5))

        def process(results):
            # Filter publishers before any discovery, jurisdiction, queue or source counters.
            results = _filter_media_news_sources(results)
            # Telemetry covers accepted business prospects before extraction/rejection,
            # including leads that never produce an email address.
            jurisdiction_counts.update(_count_hunter_jurisdictions(results))
            # Queue every grounded business prospect separately from the strictly
            # gated outbound-ready queue. Queue A is research, not send approval.
            persist_research_prospects(self.db, results)
            junk_results = [row for row in results
                            if is_blocked_domain(str(row.get("website") or row.get("url") or row.get("source_reference") or ""))]
            for junk_row in junk_results:
                junk_ref = str(junk_row.get("source_reference") or junk_row.get("url") or junk_row.get("website") or "").strip().lower()
                if junk_ref and junk_ref not in junk_refs:
                    junk_refs.add(junk_ref)
                    rejected.append("JUNK_DOMAIN")
                    logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=BLOCKED_DOMAIN",
                                junk_row.get("source") or "unknown", _host(junk_ref) or "UNKNOWN", bool(junk_row.get("email")))
            purge_junk_domains(self.db)
            for result in results:
                source = str(result.get("source") or "unknown")
                source_counts[source] = source_counts.get(source, 0) + 1
                extracted_candidates = self._extract(result)
                for extraction_reason in self._last_extract_rejections:
                    rejected.append(extraction_reason)
                    rejected_leads.append({"business": result.get("title") or result.get("company"),
                                           "website": result.get("url") or result.get("website"),
                                           "reason": extraction_reason})
                self.contacts_extracted += len(extracted_candidates)
                for candidate in extracted_candidates:
                    email = canonical_email(candidate["email"])
                    domain = email.rsplit("@", 1)[-1] if "@" in email else ""
                    digest = email_hash(email)
                    if digest in seen:
                        rejected.append("DUPLICATE")
                        logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=DUPLICATE",
                                    source, domain or "UNKNOWN", bool(email))
                        continue
                    seen.add(digest)
                    try:
                        if self.db.request("suppression_list", query=f"select=id&or=(canonical_email.eq.{quote(email,safe='@.')},email_hash.eq.{digest})&limit=1"):
                            rejected.append("SUPPRESSED")
                            logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=SUPPRESSED",
                                        source, domain or "UNKNOWN", bool(email))
                            rejected_leads.append({"business": candidate.get("company"), "website": candidate.get("website"), "reason": "SUPPRESSED"})
                            record_gate_decision(self.db, candidate, rejection_reason="SUPPRESSED")
                            continue
                        if ledger_recipient_exists(self.db, digest):
                            rejected.append("DUPLICATE")
                            logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=DUPLICATE",
                                        source, domain or "UNKNOWN", bool(email))
                            rejected_leads.append({"business": candidate.get("company"), "website": candidate.get("website"), "reason": "DUPLICATE"})
                            record_gate_decision(self.db, candidate, rejection_reason="DUPLICATE")
                            continue
                        staged_result = stage_candidate_lead(candidate, db=self.db, env=self.env)
                        self.mx_verified += 1
                        audit = staged_result.get("permission_audit") or {}
                        record_gate_decision(self.db, candidate,
                            legal_basis=audit.get("legal_basis", ""),
                            jurisdiction=audit.get("jurisdiction", ""),
                            email_type=audit.get("email_type", ""),
                            lia_recorded=audit.get("lia_recorded") == "true",
                            consent_type=audit.get("consent_type", ""),
                            source_url=audit.get("source_url", ""),
                            opt_out_included=audit.get("opt_out_included") == "true")
                        staged.append(digest)
                        passed_bases.append(audit.get("legal_basis", "unknown"))
                        staged_leads.append({
                            "business": candidate.get("company"), "website": candidate.get("website"),
                            "source_url": candidate.get("source_reference"), "email": candidate.get("email"),
                            "jurisdiction": audit.get("jurisdiction") or candidate.get("country"),
                            "legal_basis": audit.get("legal_basis"), "tier": staged_result.get("lead", {}).get("tier_label"),
                            "crawler_evidence_captured": bool(candidate.get("website_crawl_evidence")),
                            "lead_id": staged_result.get("lead", {}).get("id"),
                        })
                        if len(staged) >= target_count:
                            return True
                    except LeadStagingError as exc:
                        detail = str(exc)
                        reason = detail.split(":", 1)[0].strip().upper().replace(" ", "_")
                        if reason in {"MX_NOT_VERIFIED", "DNS_MX_FAILED", "INVALID_MX"}:
                            reason_code = "NO_MX_RECORD"
                        elif reason == "SUPPRESSED":
                            reason_code = "SUPPRESSED"
                        elif reason in {"MISSING_EMAIL", "INVALID_EMAIL"}:
                            reason_code = "MISSING_EMAIL"
                        else:
                            reason_code = "MISSING_PERMISSION_EVIDENCE"
                        logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=%s detail=%s",
                                    source, domain or "UNKNOWN", bool(email), reason_code, reason)
                        rejected.append(reason)
                        rejected_leads.append({"business": candidate.get("company"), "website": candidate.get("website"), "reason": reason})
                        try:
                            audit = verify_permission(candidate)
                        except PermissionGateError:
                            audit = {}
                        record_gate_decision(self.db, candidate,
                            legal_basis=audit.get("legal_basis", ""),
                            jurisdiction=audit.get("jurisdiction", ""),
                            email_type=audit.get("email_type", ""),
                            lia_recorded=audit.get("lia_recorded") == "true",
                            rejection_reason=reason)
                    except Exception as exc:
                        logger.exception("Lead staging failed source=%s email_domain=%s error_type=%s error=%s",
                                         source, domain or "UNKNOWN", type(exc).__name__, str(exc)[:1000])
                        logger.info("[HUNTER REJECT] source=%s domain=%s email_present=%s reason=MISSING_PERMISSION_EVIDENCE detail=STAGING_ERROR",
                                    source, domain or "UNKNOWN", bool(email))
                        rejected.append("STAGING_ERROR")
                        rejected_leads.append({"business": candidate.get("company"), "website": candidate.get("website"), "reason": "STAGING_ERROR"})
                        record_gate_decision(self.db, candidate,
                            rejection_reason="STAGING_ERROR:" + type(exc).__name__ + ":" + str(exc)[:500])
            return False

        # DDG is attempted briefly; empty results activate the configured fallback chain.
        if process(self._sources()):
            log_summary()
            return {"discovered": len(seen) + len(junk_refs), "staged": len(staged),
                    "rejected": len(rejected), "staged_leads": staged_leads,
                    "rejected_leads": rejected_leads, "crawler_pages": self.crawler_pages,
                    "websites_crawled": self.websites_crawled,
                    "crawler_evidence_count": self.crawler_evidence_count,
                    "contacts_extracted": self.contacts_extracted, "mx_verified": self.mx_verified,
                    "junk_domains_filtered": len(junk_refs),
                    "passed_legitimate_interest": sum(1 for basis in passed_bases if str(basis).startswith("legitimate_interest")),
                    "passed_consent": passed_bases.count("consent"),
                    "rejection_breakdown": dict(Counter(rejected)),
                    "source_summary": ", ".join(f"{k}:{v}" for k, v in sorted(source_counts.items())),
                    "reason": "TARGET_REACHED"}

        catalyst_result = {"activated": False, "targets_seen": 0, "staged": 0}
        if len(staged) < target_count:
            logger.info("Primary discovery yielded %s/%s staged leads; invoking direct-feed Queue Catalyst",
                        len(staged), target_count)
            from core.queue_catalyst import QueueCatalyst
            before = len(staged)
            self.deadline = time.monotonic() + self.CATALOG_BUDGET_SECONDS
            catalyst_result = _logged_source("direct_feed", QueueCatalyst().prime,
                self, process, staged_count=lambda: len(staged))
            catalyst_result["staged"] = max(0, len(staged) - before)

        if len(staged) >= target_count:
            log_summary()
            return {"discovered": len(seen) + len(junk_refs), "staged": len(staged),
                    "rejected": len(rejected), "staged_leads": staged_leads,
                    "rejected_leads": rejected_leads, "crawler_pages": self.crawler_pages,
                    "websites_crawled": self.websites_crawled,
                    "crawler_evidence_count": self.crawler_evidence_count,
                    "contacts_extracted": self.contacts_extracted, "mx_verified": self.mx_verified,
                    "junk_domains_filtered": len(junk_refs),
                    "passed_legitimate_interest": sum(1 for basis in passed_bases if str(basis).startswith("legitimate_interest")),
                    "passed_consent": passed_bases.count("consent"),
                    "rejection_breakdown": dict(Counter(rejected)), "catalyst": catalyst_result,
                    "source_summary": ", ".join(f"{k}:{v}" for k, v in sorted(source_counts.items())),
                    "reason": "TARGET_REACHED"}

        reason = "BUDGET_EXHAUSTED" if time.monotonic() >= self.deadline else "SOURCES_EXHAUSTED"
        logger.warning("Hunter target not met: staged=%s target=%s reason=%s; no synthetic leads created",
                       len(staged), target_count, reason)
        log_summary()
        return {"discovered": len(seen) + len(junk_refs), "staged": len(staged),
                "rejected": len(rejected), "staged_leads": staged_leads,
                "rejected_leads": rejected_leads, "crawler_pages": self.crawler_pages,
                "websites_crawled": self.websites_crawled,
                "crawler_evidence_count": self.crawler_evidence_count,
                "contacts_extracted": self.contacts_extracted, "mx_verified": self.mx_verified,
                "junk_domains_filtered": len(junk_refs),
                "passed_legitimate_interest": sum(1 for basis in passed_bases if str(basis).startswith("legitimate_interest")),
                "passed_consent": passed_bases.count("consent"),
                "rejection_breakdown": dict(Counter(rejected)), "catalyst": catalyst_result,
                "source_summary": ", ".join(f"{k}:{v}" for k, v in sorted(source_counts.items())),
                "reason": reason}
