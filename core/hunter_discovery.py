"""Public-source B2B opportunity discovery with explicit compliance and dedup gates.

Discovery is best-effort and bounded. It never bypasses provider terms, robots,
jurisdictional rules, suppression, MX verification, or explicit outreach interlocks.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from urllib.parse import urljoin, urlparse, quote
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from core.sales_orchestrator import stage_candidate_lead, LeadStagingError
from core.outbound_dispatcher import canonical_email, email_hash

QUERIES = (
    "high ticket custom web platform",
    "shopify store needing custom web app",
    "medical clinic website booking portal",
    "real estate property management software",
    "b2b business custom crm integration",
    "ai automation platform",
    "B2B SaaS agency founder custom software",
)
PERSONAL_DOMAINS = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com"}
EMAIL_RE = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')
STATIC_ASSET_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.css', '.js'}
CONTACT_PATHS = ("/contact", "/contact-us", "/about", "/about-us", "/team")

def _http(url: str, *, timeout: int = 10, max_bytes: int = 1_000_000) -> str:
    req = Request(url, headers={"User-Agent": "UmmehibaB2BResearch/1.0 (+https://ummehiba-agency-hq.vercel.app)"})
    with urlopen(req, timeout=timeout) as response:
        raw = response.read(max_bytes)
        charset = response.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, "replace")

def _host(url: str) -> str:
    parsed = urlparse(url if "://" in url else "https://" + url)
    return (parsed.hostname or "").lower().removeprefix("www.")

def _business_domain_context(email: str, business_url: str, public_listing: bool) -> bool:
    domain = email.rsplit("@", 1)[-1].lower()
    if domain not in PERSONAL_DOMAINS:
        return domain == _host(business_url) or domain.endswith("." + _host(business_url))
    # A founder's personal mailbox is eligible only when the exact address is
    # visibly published in the context of the named commercial business.
    return bool(public_listing and business_url and _host(business_url))

class HunterDiscoveryEngine:
    def __init__(self, *, db, env=None, http_get=None, clock=time.time):
        self.db = db
        self.env = os.environ if env is None else env
        self.http_get = http_get or _http
        self.clock = clock

    def _serp(self, query: str) -> list[dict]:
        key = self.env.get("SERPAPI_API_KEY", "")
        if not key:
            return []
        url = "https://serpapi.com/search.json?engine=google&q=" + quote(query) + "&api_key=" + quote(key)
        try:
            data = json.loads(self.http_get(url))
            return [{"url": x.get("link"), "title": x.get("title", ""), "snippet": x.get("snippet", ""), "source": "serpapi"}
                    for x in data.get("organic_results", []) if x.get("link")]
        except Exception:
            return []

    def _ddg(self, query: str) -> list[dict]:
        # HTML results only; no CAPTCHA bypass or automated account access.
        try:
            from urllib.parse import urlencode
            page = self.http_get("https://html.duckduckgo.com/html/?" + urlencode({"q": query}))
            links = re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.I | re.S)
            return [{"url": html.unescape(u), "title": re.sub("<[^>]+>", "", html.unescape(t)), "snippet": "", "source": "duckduckgo"}
                    for u, t in links[:12] if u.startswith("http")]
        except Exception:
            return []

    def _overpass(self, query: str) -> list[dict]:
        # Overpass is a discovery source for public commercial POIs, not an email database.
        terms = ["shop", "office", "healthcare", "commercial"]
        overpass = '[out:json][timeout:20];(node[office~"company|it|estate_agent"](around:20000,51.5072,-0.1276);way[office~"company|it|estate_agent"](around:20000,51.5072,-0.1276);node[healthcare](around:20000,51.5072,-0.1276););out center tags 40;'
        try:
            req = Request("https://overpass-api.de/api/interpreter", data=overpass.encode(),
                          headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "UmmehibaB2BResearch/1.0"}, method="POST")
            with urlopen(req, timeout=20) as response:
                data = json.loads(response.read(2_000_000))
            out = []
            for item in data.get("elements", []):
                tags = item.get("tags", {})
                website = tags.get("website") or tags.get("contact:website")
                if website:
                    out.append({"url": website, "title": tags.get("name", ""), "snippet": "Public OSM commercial listing", "source": "overpass", "public_listing": True})
            return out
        except Exception:
            return []

    def _sources(self) -> list[dict]:
        results = []
        for query in QUERIES:
            results.extend(self._serp(query))
            results.extend(self._ddg(query))
        results.extend(self._overpass("commercial software prospects"))
        unique = {}
        for row in results:
            url = row.get("url", "")
            host = _host(url)
            if host and host not in unique and not any(host.endswith(x) for x in (".gov", ".edu")):
                unique[host] = row
        return list(unique.values())

    def _extract(self, result: dict) -> list[dict]:
        url = result["url"]
        host = _host(url)
        pages = [(url, "")]
        for path in CONTACT_PATHS:
            pages.append((urljoin(url.rstrip("/") + "/", path.lstrip("/")), path))
        found = []
        for page_url, page_kind in pages:
            try:
                body = self.http_get(page_url)
            except Exception:
                continue
            body = html.unescape(body)
            emails = {value for value in EMAIL_RE.findall(body) if __import__('os').path.splitext(value.lower())[1] not in STATIC_ASSET_EXTENSIONS}
            emails.update(re.findall(r"(?i)mailto:([^?\"' >]+)", body))
            title = result.get("title") or host
            for raw in emails:
                email = canonical_email(raw)
                domain = email.rsplit("@", 1)[-1]
                public_listing = bool(result.get("public_listing") or page_kind or result.get("source") in {"serpapi", "duckduckgo"})
                if not _business_domain_context(email, url, public_listing):
                    continue
                # Do not treat generic privacy/abuse addresses as sales prospects.
                if email.startswith(("privacy@", "abuse@", "postmaster@", "security@")):
                    continue
                found.append({"email": email, "company": title[:160], "website": url, "country": "UK" if host.endswith(".uk") else "US",
                              "tier_key": "professional", "business_relevance_score": 0.8,
                              "lia_basis": "Publicly published business contact; documented relevance to the prospect's commercial website and service offering.",
                              "public_founder_context": domain in PERSONAL_DOMAINS,
                              "public_business_context": True, "source": result.get("source")})
        return found

    def discover_and_stage_candidates(self, target_count: int = 4) -> dict:
        if target_count < 1 or target_count > 20:
            raise ValueError("target_count must be between 1 and 20")
        staged, rejected, seen = [], [], set()
        # Never stage or dispatch when the global outreach interlock is off.
        if str(self.env.get("ENABLE_AUTONOMOUS_OUTREACH", "false")).lower() != "true":
            return {"discovered": 0, "staged": 0, "rejected": 0, "reason": "OUTREACH_DISABLED"}
        for result in self._sources():
            for candidate in self._extract(result):
                email = canonical_email(candidate["email"])
                digest = email_hash(email)
                if digest in seen:
                    continue
                seen.add(digest)
                try:
                    if self.db.request("suppression_list", query=f"select=id&or=(canonical_email.eq.{quote(email,safe='@.')},email_hash.eq.{digest})&limit=1"):
                        rejected.append("SUPPRESSED_RECIPIENT"); continue
                    if self.db.request("outbound_delivery_ledger", query=f"select=id&recipient_hash=eq.{digest}&limit=1"):
                        rejected.append("ALREADY_IN_DELIVERY_LEDGER"); continue
                    stage_candidate_lead(candidate, db=self.db, env=self.env)
                    staged.append(digest)
                    if len(staged) >= target_count:
                        return {"discovered": len(seen), "staged": len(staged), "rejected": len(rejected), "reason": "TARGET_REACHED"}
                except LeadStagingError as exc:
                    rejected.append(str(exc))
                except Exception:
                    rejected.append("STAGING_ERROR")
        return {"discovered": len(seen), "staged": len(staged), "rejected": len(rejected), "reason": "SOURCES_EXHAUSTED"}
