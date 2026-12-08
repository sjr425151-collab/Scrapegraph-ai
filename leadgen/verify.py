"""Website verification: never assume a business has no site from one listing.

For each candidate we (1) test any listed website (DNS, HTTP status, parked
page, mobile-readiness, copyright year, HTTPS), (2) probe likely domains built
from the business name, and (3) cross-reference a name search and a phone
search. Only facts observed here end up in the lead.
"""

import datetime as dt
import re
import time
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from . import config
from .lead import Lead, name_key, phone_display
from .net import (
    Page,
    behind_proxy,
    dns_status,
    fetch,
    plain_http_available,
    registrable_domain,
)
from .net import search as web_search
from .net import search_provider

NO_WEBSITE = "No website"
SOCIAL_ONLY = "Social media only"
BROKEN = "Website broken"
PARKED = "Website parked/placeholder"
FREE_SUBDOMAIN = "Free builder page only"
OUTDATED = "Website outdated"
ACTIVE = "Active modern website"
UNCHECKABLE = "Website not checkable"  # site exists but blocked/unreachable
UNCONFIRMED = "No website listed (unconfirmed)"  # no search ran to confirm
UNVERIFIED = UNCHECKABLE  # backwards-compatible name
# Export without site audit (LEADGEN_VERIFY=0): listing data only.
NO_SITE_UNCHECKED = "No website listed (not checked)"
LISTED_UNCHECKED = "Website listed (not checked)"
QUALIFYING = {NO_WEBSITE, SOCIAL_ONLY, BROKEN, PARKED, FREE_SUBDOMAIN, OUTDATED}
# Volume mode also accepts these (clearly labelled) statuses.
QUALIFYING_VOLUME = QUALIFYING | {UNCONFIRMED, UNCHECKABLE}

_GENERIC = set(
    "roofing roof roofers construction contracting contractor contractors builders "
    "builder building home homes improvement improvements exteriors exterior "
    "remodeling renovation renovations services service siding gutters general "
    "company group enterprises solutions custom residential commercial llc inc "
    "and the of michigan mi repair repairs pro pros quality best top premier "
    "affordable reliable great lakes north south east west american midwest "
    "brothers bros sons son family new metal design designs corp corporation "
    "incorporated contractors construct".split()
)
_CLOSED = re.compile(
    r"permanently closed|closed permanently|out of business|no longer in business",
    re.I,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_FREE_MAIL = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com",
    "comcast.net", "att.net", "sbcglobal.net", "icloud.com", "live.com", "msn.com",
    "charter.net", "frontier.com", "chartermi.net", "wowway.com",
}  # fmt: skip


def distinctive_tokens(name: str, city: str = "") -> list[str]:
    """Name words that identify the business (trade words and the city of a
    location-suffixed name like "Roof Giant Sterling Heights" are dropped)."""
    skip = _GENERIC | set(city.lower().split())
    words = re.findall(r"[a-z0-9]+", name.lower().replace("'", ""))
    return [w for w in words if len(w) >= 3 and w not in skip]


def name_matches(name: str, text: str, city: str = "") -> bool:
    """True if ``text`` mentions the business (all distinctive words, or the
    whole normalised name when the name is purely generic)."""
    t = text.lower()
    toks = distinctive_tokens(name, city)
    if toks:
        return all(tok in t for tok in toks)
    return name_key(name) in re.sub(r"[^a-z0-9]", "", t)


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def visible_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)


def copyright_year(html: str) -> int:
    """Newest year in a copyright notice, 0 if none."""
    years = re.findall(
        r"(?:©|&copy;|copyright)\s*(?:[^<\d]{0,20})?(?:\d{4}\s*[-–]\s*)?((?:19|20)\d\d)",
        html.lower(),
    )
    return max((int(y) for y in years), default=0)


def outdated_signals(html: str, final_url: str, https_ok: bool) -> list[str]:
    """Observable signs that a site is dated."""
    low = html.lower()
    signals = []
    if not re.search(r"name\s*=\s*[\"']?viewport", low):  # quoted or minified
        signals.append("not mobile-friendly (no responsive viewport)")
    years = [
        int(y)
        for y in re.findall(
            r"(?:©|&copy;|copyright)\s*(?:[^<\d]{0,20})?(?:\d{4}\s*[-–]\s*)?((?:19|20)\d\d)",
            low,
        )
    ]
    if years and max(years) <= dt.date.today().year - 3:
        signals.append(f"copyright footer last updated {max(years)}")
    if final_url.startswith("http://") and not https_ok:
        signals.append("no HTTPS (browsers mark it 'Not secure')")
    if re.search(r"<frameset|<marquee|\.swf[\"']|<font[ >]", low):
        signals.append("legacy markup (frames/font tags/Flash)")
    gen = re.search(r'name="generator"\s+content="([^"]+)"', low)
    if gen and re.search(
        r"frontpage|iweb|golive|dreamweaver|wordpress [1-4]\.", gen[1]
    ):
        signals.append(f"built with {gen[1]}")
    return signals


def extract_contacts(lead: Lead, html: str, site_domain: str) -> None:
    """Add public emails and social links found on the business's own page."""
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().startswith("mailto:") and not lead.email:
            email = href[7:].split("?")[0].strip()
            if _EMAIL.fullmatch(email):
                lead.email = email
        elif href.startswith("http") and "share" not in href and "sharer" not in href:
            lead.add_social(href)
    if not lead.email:
        for email in _EMAIL.findall(visible_text(html)):
            dom = email.split("@")[1].lower()
            if dom == site_domain or dom in _FREE_MAIL:
                lead.email = email
                break


def _get(host_url: str) -> tuple[Page | None, bool]:
    """Fetch over HTTPS, falling back to HTTP. Returns (page, https_ok)."""
    parsed = urlparse(host_url if "//" in host_url else "http://" + host_url)
    rest = parsed.path or "/"
    https = fetch(f"https://{parsed.netloc}{rest}")
    if https.status is not None:
        return https, https.status < 400
    if plain_http_available():
        http = fetch(f"http://{parsed.netloc}{rest}")
        if http.status is not None:
            return http, False
    return (https if https.error == "SSLError" else None), False


def check_site(url: str, lead: Lead | None = None) -> tuple[str, str, str]:
    """Classify one website URL. Returns (status, detail, final_url)."""
    url = url.strip()
    host = (urlparse(url if "//" in url else "http://" + url).hostname or "").lower()
    if not host:
        return NO_WEBSITE, "listed website field is empty/invalid", ""
    dom = registrable_domain(host)
    if dom in config.SOCIAL_DOMAINS:
        return (
            SOCIAL_ONLY,
            f"listed 'website' is a {config.SOCIAL_DOMAINS[dom]} page",
            url,
        )
    if dom in config.DIRECTORY_DOMAINS:
        return NO_WEBSITE, f"listed 'website' is a directory page ({dom})", url
    dns = dns_status(host)
    if dns != "ok" and host != dom and dns_status(dom) == "ok":
        host, dns = dom, "ok"
    if dns == "nxdomain":
        return BROKEN, f"{dom} no longer resolves (domain lapsed/unregistered)", url
    if dns == "noaddr":
        return BROKEN, f"{host} has no web server address in DNS", url
    page, https_ok = _get(host + (urlparse(url).path if "//" in url else ""))
    if page is None:
        if dns == "ok" and plain_http_available() and not behind_proxy():
            return BROKEN, f"{host} does not respond on HTTPS or HTTP", url
        return UNVERIFIED, f"{host} could not be reached from this network", url
    if page.status is None and page.error == "SSLError":
        # Real certificate failure; the site may still load over plain HTTP,
        # so this is "outdated", not "broken".
        return (
            OUTDATED,
            f"{host}: no valid HTTPS certificate (HTTPS visitors get a "
            "security warning)",
            url,
        )
    final = page.final_url
    fdom = registrable_domain(final)
    if fdom in config.SOCIAL_DOMAINS:
        return SOCIAL_ONLY, f"{host} redirects to {config.SOCIAL_DOMAINS[fdom]}", final
    if fdom != dom and fdom in config.DIRECTORY_DOMAINS:
        return BROKEN, f"{host} redirects to {fdom} instead of a business site", url
    if page.status in (404, 410) and urlparse(page.url).path not in ("", "/"):
        # The listing links to an inner page; judge the homepage instead.
        home, home_https = _get(host)
        if home is not None and home.status is not None:
            page, https_ok, final = home, home_https, home.final_url
    if page.status in (404, 410):
        return BROKEN, f"{host} returns HTTP {page.status} (page not found)", final
    if page.status and page.status >= 500:
        time.sleep(3)  # transient errors are common; confirm before claiming
        again = fetch(page.url)
        if again.status is not None and again.status < 400:
            page, final = again, again.final_url
        elif page.status >= 520 or "cloudflare" in (page.server + again.server):
            # Cloudflare 52x / WAF responses vary by request: not proof.
            return (
                UNCHECKABLE,
                f"{host} returned HTTP {page.status} via Cloudflare during the check "
                "(may be temporary; not claimed broken)",
                final,
            )
        else:
            # Hosts often answer automated requests with 5xx: not proof.
            return (
                UNCHECKABLE,
                f"{host} returned HTTP {page.status} during the check "
                "(may be temporary or bot protection; not claimed broken)",
                final,
            )
    if page.status == 202:
        return (
            UNCHECKABLE,
            f"{host} answered the automated check with an empty 202 (bot protection)",
            final,
        )
    if page.status and page.status >= 400:
        return (
            UNVERIFIED,
            f"{host} blocked the automated check (HTTP {page.status})",
            final,
        )
    fhost = urlparse(final).hostname or host
    if any(fhost.endswith(h) for h in config.FREE_SITE_HOSTS):
        return FREE_SUBDOMAIN, f"only a free builder page ({fhost})", final
    text = visible_text(page.text)
    if len(text) < 1500 and config.ERROR_PAGE_MARKERS.search(text):
        snippet = config.ERROR_PAGE_MARKERS.search(text).group(0)
        return BROKEN, f'{host} shows a hosting error page ("{snippet}")', final
    if len(text) < 3000 and config.PARKED_MARKERS.search(text):
        return PARKED, f"{host} shows a parked/for-sale/placeholder page", final
    if len(text) < 80:
        return (
            UNCHECKABLE,
            f"{host} returned an empty or script-only page to the automated check "
            "(content needs a browser or is bot-protected; not judged)",
            final,
        )
    if lead is not None:
        extract_contacts(lead, page.text, fdom)
        year = copyright_year(page.text)
        if year and year >= dt.date.today().year - 1:
            lead.evidence.append(f"website copyright {year}")
            lead.last_activity = max(lead.last_activity, f"{year}-01-01")
    signals = outdated_signals(page.text, final, https_ok)
    if signals and signals[0].startswith("not mobile"):
        # Confirm with a fresh HTTPS fetch before calling a site outdated.
        again = fetch(f"https://{urlparse(final).hostname or host}/")
        if again.status == 200 and len(visible_text(again.text)) >= 80:
            page, final, https_ok = again, again.final_url, True
            signals = outdated_signals(page.text, final, https_ok)
    if signals and (signals[0].startswith("not mobile") or len(signals) >= 2):
        return OUTDATED, f"{host}: " + "; ".join(signals), final
    notes = list(signals)
    if page.elapsed > 5:
        notes.append(f"slow to respond ({page.elapsed:.1f}s)")
    if "tel:" not in page.text.lower():
        notes.append("no tap-to-call phone link")
    return (
        ACTIVE,
        f"{host} is live" + (f" ({'; '.join(notes)})" if notes else ""),
        final,
    )


def light_check(lead: Lead) -> None:
    """One-request website grade for an export row (no search, no probing).
    Never blames a domain that does not look like the business's own."""
    status, detail, final = check_site(lead.listed_website, lead)
    own = registrable_domain(lead.listed_website)
    if status in (BROKEN, PARKED, OUTDATED, FREE_SUBDOMAIN) and not (
        domain_matches(lead.name, own, lead.city)
        or any(h in own for h in config.FREE_SITE_HOSTS)
    ):
        status = NO_SITE_UNCHECKED
        detail = f"listed 'website' {own} does not look like the business's own domain"
        final = ""
    elif status in (BROKEN, PARKED):
        final = lead.listed_website  # show their domain, not where it now redirects
    elif status == NO_WEBSITE:  # listed URL is a directory page
        status = NO_SITE_UNCHECKED
    lead.website_status, lead.website_detail, lead.website_url = status, detail, final


def _belongs(lead: Lead, page: Page) -> bool:
    """Does a fetched page belong to this business? Phone match, or name in
    the page title plus the city/state in the text."""
    if not page.text:
        return False
    if lead.phone in _digits(visible_text(page.text)):
        return True
    m = re.search(r"<title[^>]*>(.*?)</title>", page.text, re.I | re.S)
    title = m.group(1) if m else ""
    low = page.text.lower()
    place = (
        (lead.city.lower() in low)
        if lead.city
        else (" mi " in low or "michigan" in low)
    )
    return name_matches(lead.name, title, lead.city) and place


def seo_style_name(name: str, city: str, state: str) -> bool:
    """'Roofing Contractor Phoenix AZ'-style names (trade words + place only)
    are typical of lead-generation sites rather than real businesses."""
    place = f"{city} {state} {config_state_name(state)}".strip()
    low = name.lower()
    mentions_place = any(
        re.search(rf"\b{re.escape(p.lower())}\b", low)
        for p in (city, state, config_state_name(state))
        if p and len(p) >= 2
    )
    toks = distinctive_tokens(name, place)
    if mentions_place and not toks:
        return True
    # "Roofing Contractor Phoenix" listed in a suburb: only a big-city name left.
    return (
        bool(toks)
        and all(t in _CITY_WORDS for t in toks)
        and (len(toks) < len(re.findall(r"[a-z0-9]+", name.lower())))
    )


_CITY_WORDS = {
    w
    for c in config.US_CITIES + config.MI_CITIES
    for w in re.findall(r"[a-z]+", c.split(",")[0].lower())
    if len(w) >= 4
}


def config_state_name(code: str) -> str:
    return config.US_STATES.get(code.upper(), "") if code else ""


def domain_matches(name: str, domain: str, city: str = "") -> bool:
    """Could ``domain`` be the business's own? (name word in the domain label)"""
    if domain in config.DIRECTORY_DOMAINS or domain.endswith(".gov"):
        return False
    label = domain.split(".")[0]
    toks = distinctive_tokens(name, city)
    if toks:
        return any(tok in label for tok in toks)
    return name_key(name)[:8] in label


def name_query(lead: Lead) -> str:
    city = f" {lead.city}" if lead.city else ""
    return f'"{lead.name}"{city} Michigan'


def guess_domains(name: str, city: str = "") -> list[str]:
    if city:  # "Roof Giant Sterling Heights" -> roofgiant.com
        name = re.sub(re.escape(city), " ", name, flags=re.I)
    key = name_key(name)
    if len(key) < 6 or not distinctive_tokens(name):
        return []
    out = [f"{key}.com", f"{key}llc.com", f"{key}mi.com", f"{key}.net"]
    toks = distinctive_tokens(name)
    if len(toks) == 1 and len(toks[0]) >= 6 and f"{toks[0]}.com" not in out:
        out.append(f"{toks[0]}.com")  # e.g. "Policicchio Building" -> policicchio.com
    return out


def find_website(lead: Lead) -> tuple[str, bool, list[str]]:
    """Cross-reference sources for a dedicated website.

    Returns (url or '', search_completed, checks_performed). Also records
    social profiles, directory listings and presence evidence on the lead.
    """
    checks = []
    guesses = guess_domains(lead.name, lead.city)
    if guesses:
        checks.append("name-based domains (" + ", ".join(guesses) + ")")
    for domain in guesses:
        if dns_status(domain) != "ok":
            continue
        page, _ = _get(domain)
        if page and page.status and page.status < 400 and _belongs(lead, page):
            lead.evidence.append(f"own domain {domain} found by name")
            return f"https://{domain}", True, checks

    queries = [name_query(lead)]
    if search_provider():  # phone search only with a live API (cost control)
        queries.append(f'"{phone_display(lead.phone)}"')
    completed = True
    for qi, query in enumerate(queries):
        results = web_search(query)
        if results is None:
            completed = completed and qi > 0  # the name search is mandatory
            continue
        checks.append(("name" if qi == 0 else "phone") + f" search {query}")
        for r in results:
            url, dom = r["url"], registrable_domain(r["url"])
            slug = re.sub(r"[-_/+.]+", " ", urlparse(url).path)
            blob = f"{r['title']} {r['snippet']} {slug}"
            phone_hit = lead.phone in _digits(f"{r['title']} {r['snippet']}")
            name_hit = name_matches(lead.name, r["title"], lead.city) or (
                qi == 0 and name_matches(lead.name, blob, lead.city)
            )
            local = not lead.city or lead.city.lower() in blob.lower()
            if (phone_hit or (name_hit and local)) and _CLOSED.search(blob):
                lead.evidence.append(f"CLOSED: reported closed on {dom}")
            if dom in config.SOCIAL_DOMAINS:
                if (
                    name_matches(lead.name, f"{r['title']} {slug}", lead.city)
                    or phone_hit
                ):
                    lead.add_social(url)
                    lead.add_source(url)
                continue
            if not domain_matches(lead.name, dom, lead.city):
                # Third-party page (directory, news, data broker): a mention,
                # never the business's own website. Bare homepages are noise.
                if dom in config.LOW_TRUST_DOMAINS:
                    continue
                if slug.strip() and (phone_hit or (name_hit and local)):
                    lead.add_source(url)
                    lead.evidence.append(
                        f"phone listed on {dom}" if phone_hit else f"listed on {dom}"
                    )
                continue
            if not (phone_hit or name_hit):
                continue
            page = fetch(url)
            if page.status and page.status < 400 and _belongs(lead, page):
                lead.add_source(url)
                lead.evidence.append(f"website {dom} found via search")
                return url, True, checks
        if qi == 0 and lead.socials and any("phone" in e for e in lead.evidence):
            break  # name search already corroborated; skip phone search
    return "", completed, checks


def verify(lead: Lead) -> Lead:
    """Set website_status / website_detail / website_url on the lead."""
    listed = lead.listed_website
    if listed:
        status, detail, final = check_site(listed, lead)
        lead.add_source(final or listed)
        own = registrable_domain(listed)
        if status in (BROKEN, PARKED, OUTDATED, FREE_SUBDOMAIN) and not (
            domain_matches(lead.name, own, lead.city)
            or any(h in own for h in config.FREE_SITE_HOSTS)
        ):
            # Never attribute a third-party or unrelated domain to the business.
            status = NO_WEBSITE
            detail = (
                f"listed 'website' {own} does not look like the business's own "
                "domain, so no website claim is made about it"
            )
        if status in (ACTIVE, UNCHECKABLE):
            lead.website_status, lead.website_detail, lead.website_url = (
                status,
                detail,
                final,
            )
            return lead
        # The listed site is bad - make sure there isn't a newer one.
        other, completed, _ = find_website(lead)
        if other and registrable_domain(other) != registrable_domain(final or listed):
            status, detail, final = check_site(other, lead)
        elif not completed:
            lead.evidence.append("replacement-site search incomplete")
            if status in (NO_WEBSITE, SOCIAL_ONLY):
                # Only the listing was checked: absence is not confirmed.
                status = UNCONFIRMED
        lead.website_status, lead.website_detail, lead.website_url = (
            status,
            detail,
            final,
        )
        return lead

    found, completed, checks = find_website(lead)
    if found:
        status, detail, final = check_site(found, lead)
        lead.website_status, lead.website_detail, lead.website_url = (
            status,
            detail,
            final,
        )
    elif not completed:
        lead.website_status = UNCONFIRMED
        lead.website_detail = (
            "no website in the listing"
            + (f" or on {'; '.join(checks)}" if checks else "")
            + "; web search not run, so absence is not fully confirmed"
        )
    elif lead.socials:
        lead.website_status = SOCIAL_ONLY
        lead.website_detail = (
            "no website found; checked: listing, "
            + "; ".join(checks)
            + ". Online presence: "
            + ", ".join(lead.socials)
        )
    else:
        lead.website_status = NO_WEBSITE
        lead.website_detail = "no website found; checked: listing, " + "; ".join(checks)
    return lead
