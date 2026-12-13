"""Production qualification standard (QS) for leads before CRM/SAE delivery.

Principles:

* Every fact carries evidence: value, verification status, source, method
  and a UTC timestamp. Missing data is recorded as ``missing``, never as a
  negative finding.
* Website condition is one explicit, mutually exclusive class (see
  ``WEBSITE_CLASSES``). "No website", "website is down", "we could not
  inspect it" and "we could not tie it to this business" are different
  classes and are never merged.
* A digital-deficiency score is only computed from sufficient evidence:
  a confirmed absence, a measured homepage-level failure, or a rendered
  desktop **and** mobile inspection of a site verified to belong to the
  business. Otherwise the score is ``None``.
* Four independent scores (viability, deficiency, suitability, confidence)
  instead of one blended number, and explicit quality gates that list every
  failed requirement.

The network-facing ``gather`` step is separated from the pure ``assess``
step so the standard itself is testable offline.
"""

import datetime as dt
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from . import config
from .lead import Lead, name_key
from .net import registrable_domain
from .verify import domain_matches, guess_domains

VERSION = "QS-1.0"

# Verification statuses for evidence records.
VERIFIED = "verified"  # confirmed by an independent source or measurement
OBSERVED = "observed"  # measured directly by our own inspection
REPORTED = "reported"  # stated by a single data source, not cross-checked
MISSING = "missing"  # no data; NOT a negative finding
CONFLICTING = "conflicting"

# Website classes (mutually exclusive).
NONE_CONFIRMED = "no_website_confirmed"  # discovery + web search found none
NONE_LIKELY = "no_website_likely"  # discovery found none; no web search
NONE_UNCONFIRMED = "no_website_unconfirmed"  # discovery could not be completed
DEFUNCT = "website_defunct"  # listed domain dead/404/hosting error/parked
INSPECTED = "website_inspected"  # rendered desktop+mobile, ownership verified
UNVERIFIED = "website_ownership_unverified"  # reached, not tied to business
INACCESSIBLE = "website_inaccessible"  # blocked, TLS/5xx, timeout after retries
INSPECTION_FAILED = "inspection_failed"  # tool/proxy failure or partial render
NOT_INSPECTED = "website_not_inspected"  # inspection not attempted
WEBSITE_CLASSES = (
    NONE_CONFIRMED,
    NONE_LIKELY,
    NONE_UNCONFIRMED,
    DEFUNCT,
    INSPECTED,
    UNVERIFIED,
    INACCESSIBLE,
    INSPECTION_FAILED,
    NOT_INSPECTED,
)

# Quality gate thresholds (proposed production values; see the audit report).
GATES = {
    "activity_months": 24,
    "min_dated_sources": 1,
    "min_deficiency": 50,
    "min_viability": 55,
    "min_confidence": 70,
    "accept_no_website_likely": False,  # True only once validated by audit
    # A listing alone is not identity evidence: in the 50-lead audit 5 of 12
    # dead-domain leads could not be tied to a real, operating business.
    "require_identity_corroboration": True,
}

_INACCESSIBLE_KINDS = {
    "blocked",
    "tls",
    "tls_or_upstream",
    "upstream_error",
    "timeout",
    "connection",
    "empty",
}
_FREE_MAIL = {
    "gmail.com",
    "yahoo.com",
    "hotmail.com",
    "outlook.com",
    "aol.com",
    "icloud.com",
    "comcast.net",
    "att.net",
    "sbcglobal.net",
    "live.com",
    "msn.com",
    "ymail.com",
    "me.com",
    "verizon.net",
    "charter.net",
    "bellsouth.net",
    "protonmail.com",
}
_TRADE_TERMS = (
    "contract",
    "construct",
    "build",
    "roof",
    "remodel",
    "renovat",
    "repair",
    "install",
    "home",
    "kitchen",
    "bath",
    "basement",
    "waterproof",
    "plumb",
    "hvac",
    "heating",
    "cooling",
    "electric",
    "paint",
    "floor",
    "concrete",
    "cement",
    "gutter",
    "siding",
    "window",
    "door",
    "deck",
    "fence",
    "landscap",
    "drain",
    "foundation",
    "cabinet",
    "countertop",
    "restor",
    "service",
)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


@dataclass
class Evidence:
    field: str
    value: object
    status: str
    source: str
    method: str
    observed_at: str

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Facts:
    """Raw observations gathered for one lead (network results)."""

    listed_url: str = ""
    listed_kind: str = ""  # own | social | directory | none
    listed_dns: str = ""  # ok | nxdomain | noaddr | unknown | ''
    listed_render: dict | None = None
    root_render: dict | None = None  # listed URL had a path: its homepage
    candidates: list = field(default_factory=list)  # [(source, domain, dns, rec)]
    guesses_checked: bool = False
    search_ran: bool = False
    search_site: str = ""  # own site found by web search ('' = none)
    observed_at: str = ""


@dataclass
class Assessment:
    website_class: str
    website_url: str
    deficiency: int | None
    viability: int
    suitability: int
    confidence: int
    gate: str  # PASS | HOLD
    failures: list
    flags: list
    signals: dict
    evidence: list


# --------------------------------------------------------------------- gather


def _kind_of_listed(url: str) -> str:
    if not url:
        return "none"
    dom = registrable_domain(url)
    if dom in config.SOCIAL_DOMAINS:
        return "social"
    if dom in config.DIRECTORY_DOMAINS or dom in config.LOW_TRUST_DOMAINS:
        return "directory"
    return "own"


def _has_path(url: str) -> bool:
    return urlparse(url if "//" in url else "https://" + url).path.strip("/") != ""


def _origin(url: str) -> str:
    p = urlparse(url if "//" in url else "https://" + url)
    return f"https://{p.netloc}/"


def email_domain(lead: Lead) -> str:
    dom = lead.email.rsplit("@", 1)[-1].lower() if "@" in lead.email else ""
    return "" if not dom or dom in _FREE_MAIL else dom


_TRAILING = re.compile(
    r"\b(work|works|construction|contracting|contractors?|services?|company|"
    r"co|llc|inc|corp|group|enterprises?|solutions|and)\b\.?\s*$",
    re.I,
)


def discovery_domains(name: str, city: str = "", limit: int = 8) -> list[str]:
    """Candidate own domains: the full-name guesses plus shortened names.

    "Olson Cement Work & Construction" -> olsoncementworkconstruction.com,
    ..., olsoncementwork.com, olsoncement.com.
    """
    out = list(guess_domains(name, city))
    base = re.split(r"\s(?:&|and|\+)\s|[,(|/-]", name, maxsplit=1)[0].strip()
    variants = [base]
    while True:
        shorter = _TRAILING.sub("", variants[-1]).strip()
        if shorter == variants[-1] or not shorter:
            break
        variants.append(shorter)
    for v in variants:
        key = name_key(v)
        if len(key) >= 6 and f"{key}.com" not in out:
            out.append(f"{key}.com")
    return out[:limit]


def _free_host(url: str) -> bool:
    host = urlparse(url if "//" in url else "https://" + url).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in config.FREE_SITE_HOSTS)


def gather(lead: Lead, dns_fn, render_fn, search_fn=None) -> Facts:
    """Collect DNS, rendered-inspection and discovery evidence for a lead.

    ``dns_fn(host) -> str``; ``render_fn([{id,url,name,phone}]) -> {id: rec}``;
    ``search_fn(lead) -> (own_site_url, completed)`` or None when no approved
    search provider is configured.
    """
    f = Facts(listed_url=lead.listed_website, observed_at=now_iso())
    f.listed_kind = _kind_of_listed(lead.listed_website)
    jobs = []
    if f.listed_kind == "own":
        host = urlparse(_origin(lead.listed_website)).netloc
        f.listed_dns = dns_fn(host)
        if f.listed_dns == "ok":
            jobs.append({"id": "listed", "url": lead.listed_website})
            if _has_path(lead.listed_website):
                jobs.append({"id": "root", "url": _origin(lead.listed_website)})
    listed_dom = registrable_domain(lead.listed_website) if lead.listed_website else ""
    seen = {listed_dom}
    cands = []
    edom = email_domain(lead)
    if edom and edom not in seen:
        cands.append(("email", edom))
        seen.add(edom)
    for dom in discovery_domains(lead.name, lead.city):
        if dom not in seen:
            cands.append(("guess", dom))
            seen.add(dom)
    f.guesses_checked = True
    for i, (src, dom) in enumerate(cands):
        status = dns_fn(dom)
        if status == "unknown":
            f.guesses_checked = False
        f.candidates.append([src, dom, status, None])
        if status == "ok":
            jobs.append({"id": f"c{i}", "url": f"https://{dom}/"})
    for j in jobs:
        j.update(name=lead.name, phone=lead.phone)
    recs = render_fn(jobs) if jobs else {}
    f.listed_render = recs.get("listed")
    f.root_render = recs.get("root")
    for i, c in enumerate(f.candidates):
        if c[2] == "ok":
            c[3] = recs.get(f"c{i}")
            if c[3] is None:
                f.guesses_checked = False  # render crashed: cannot rule out
    if search_fn is not None:
        f.search_site, f.search_ran = search_fn(lead)
    return f


# --------------------------------------------------------------------- assess


def _both(rec: dict | None) -> bool:
    return bool(rec and rec.get("desktop") and rec.get("mobile"))


def _kind(rec: dict | None) -> str:
    """page_kind when both viewports agree, else the failure kind."""
    if not rec:
        return "crash"
    d, m = rec.get("desktop"), rec.get("mobile")
    if d and m:
        return d["page_kind"] if d["page_kind"] == m["page_kind"] else "mixed"
    if d or m:
        return "partial"
    return rec.get("error_kind") or "other"


def _owned(rec: dict | None, lead: Lead | None = None, source: str = "") -> str:
    """verified (phone on page) | probable (name on page) | no.

    For guessed domains the name alone proves little (many businesses share
    a name), so it also needs the lead's city on the page.
    """
    if not _both(rec):
        return "no"
    pages = (rec["desktop"], rec["mobile"])
    if any(p.get("phone_hit") for p in pages):
        return "verified"
    if not any(p.get("name_hit") for p in pages):
        return "no"
    if source == "guess":
        text = " ".join(p.get("text_sample", "") for p in pages).lower()
        if not (lead and lead.city and lead.city.lower() in text):
            return "no"
    return "probable"


def _category_ok(lead: Lead, rec: dict) -> bool | None:
    """Does the site text describe a trade business? None = not enough text."""
    text = " ".join(
        (rec[v].get("title", "") + " " + rec[v].get("text_sample", ""))
        for v in ("desktop", "mobile")
    ).lower()
    if len(text) < 200:
        return None
    words = [
        w[:5]
        for w in re.findall(r"[a-z]{4,}", f"{lead.category} {lead.industry}".lower())
    ]
    return any(t in text for t in _TRADE_TERMS) or any(w in text for w in words)


def site_signals(rec: dict, today: dt.date) -> dict:
    """Measured website deficiencies from a two-viewport inspection."""
    d, m = rec["desktop"], rec["mobile"]
    width = m.get("scroll_width") or 0
    sig = {
        "https": bool(d.get("https")) and not d.get("tls_error"),
        "viewport_meta": bool(m.get("viewport_meta")),
        "mobile_overflow_px": max(0, width - 412),
        "tel_link": bool(m.get("tel_link") or d.get("tel_link")),
        "lead_capture": bool(d.get("forms") or d.get("booking") or d.get("chat")),
        "copyright_year": d.get("copyright_year") or m.get("copyright_year"),
        "h1": bool(d.get("h1")),
        "img_missing_alt_ratio": (
            round((d.get("img_missing_alt") or 0) / d["img_count"], 2)
            if d.get("img_count")
            else None
        ),
        "mobile_load_ms": m.get("load_ms"),
    }
    pts = 0
    pts += 0 if sig["https"] else 25
    pts += 0 if sig["viewport_meta"] else 25
    pts += 15 if sig["mobile_overflow_px"] > 8 else 0
    pts += 0 if sig["tel_link"] else 10
    pts += 0 if sig["lead_capture"] else 15
    if sig["copyright_year"]:  # missing year is not evidence of staleness
        pts += 10 if sig["copyright_year"] <= today.year - 3 else 0
    pts += 0 if sig["h1"] else 5
    if sig["img_missing_alt_ratio"] is not None and sig["img_missing_alt_ratio"] > 0.5:
        pts += 5
    if (sig["mobile_load_ms"] or 0) > 8000:
        pts += 10
    sig["deficiency_points"] = min(100, pts)
    return sig


def _months_since(iso: str, today: dt.date) -> float | None:
    try:
        d = dt.date.fromisoformat(iso[:10])
    except ValueError:
        return None
    return (today - d).days / 30.44


def assess(
    lead: Lead,
    f: Facts,
    today: dt.date,
    ledger_match: dict | None = None,
    gates: dict | None = None,
) -> Assessment:
    g = {**GATES, **(gates or {})}
    ts = f.observed_at or now_iso()
    ev: list[Evidence] = []
    flags: list[str] = []
    signals: dict = {}

    def add(fld, value, status, source, method):
        ev.append(Evidence(fld, value, status, source, method, ts))

    # ---- identity / contact / activity (from the listing data)
    add("name", lead.name, REPORTED, lead.source, "listing")
    add(
        "phone", lead.phone, REPORTED if lead.phone else MISSING, lead.source, "listing"
    )
    add(
        "address",
        lead.address,
        REPORTED if lead.address else MISSING,
        lead.source,
        "listing",
    )
    add(
        "email", lead.email, REPORTED if lead.email else MISSING, lead.source, "listing"
    )
    datasets = list(getattr(lead, "datasets", []) or [])
    add(
        "last_activity",
        lead.last_activity,
        REPORTED if lead.last_activity else MISSING,
        "/".join(datasets) or lead.source,
        "dated listing update",
    )
    add(
        "gbp",
        lead.gbp_url,
        REPORTED if lead.gbp_url else MISSING,
        "Google Places",
        "api",
    )
    add(
        "rating",
        lead.rating,
        REPORTED if lead.rating else MISSING,
        "Google Places",
        "api",
    )

    # ---- website classification
    cls, url = NOT_INSPECTED, ""
    found = None  # a discovered own site (source, domain, rec, ownership)
    for src, dom, dns, rec in f.candidates:
        own = _owned(rec, lead, src)
        if own != "no" and _kind(rec) == "ok":
            found = (src, dom, rec, own)
            break
        if _kind(rec) in _INACCESSIBLE_KINDS | {
            "crash",
            "partial",
            "mixed",
            "other",
            "proxy",
        }:
            # A bare one-word .com (kitchen.com, plumbing.com) is almost never
            # the business's own domain, so its failure does not block.
            words = re.findall(r"[a-z0-9]+", lead.name.lower())
            weak = src == "guess" and dom.removesuffix(".com") in words
            if dns == "ok" and not weak:
                flags.append(f"candidate_{dom}_not_inspectable")
    if f.search_site and not found:
        flags.append("web_search_found_site")

    listed_rec = f.listed_render
    if (
        f.listed_kind == "own"
        and listed_rec
        and _kind(listed_rec) == "not_found"
        and f.root_render
    ):
        if _kind(f.root_render) == "ok":
            listed_rec = f.root_render  # dead deep link; judge the homepage
            flags.append("listed_deep_link_404")

    if f.listed_kind == "own":
        url = f.listed_url
        k = _kind(listed_rec)
        if f.listed_dns in ("nxdomain", "noaddr"):
            cls = DEFUNCT
            add("website", url, OBSERVED, "DNS-over-HTTPS", f"dns {f.listed_dns}")
        elif f.listed_dns == "unknown":
            cls = INSPECTION_FAILED
            add("website", url, MISSING, "DNS-over-HTTPS", "dns lookup failed")
        elif k in ("not_found", "hosting_error", "parked"):
            cls = DEFUNCT
            add("website", url, OBSERVED, "rendered inspection", f"homepage {k}")
        elif k == "ok":
            own = _owned(listed_rec, lead, "listed")
            if own == "verified" or (
                own == "probable"
                and domain_matches(lead.name, registrable_domain(url), lead.city)
            ):
                cls = INSPECTED
                add("website_ownership", own,
                    VERIFIED if own == "verified" else OBSERVED,
                    "rendered inspection", "phone/name on page")  # fmt: skip
            else:
                cls = UNVERIFIED
                add("website_ownership", own, MISSING, "rendered inspection",
                    "business phone and name not found on page")  # fmt: skip
        elif k in _INACCESSIBLE_KINDS:
            cls = INACCESSIBLE
            add("website", url, OBSERVED, "rendered inspection", f"inaccessible: {k}")
        else:
            cls = INSPECTION_FAILED
            add("website", url, MISSING, "rendered inspection", f"failed: {k}")
        if found and cls in (DEFUNCT, UNVERIFIED, INACCESSIBLE, INSPECTION_FAILED):
            flags.append(f"other_own_site_{found[1]}")
            if cls != INSPECTED:  # the business has another working site
                cls, url, listed_rec = INSPECTED, f"https://{found[1]}/", found[2]
                add("website", url, VERIFIED, f"discovery ({found[0]})",
                    f"ownership {found[3]}")  # fmt: skip
    else:
        if f.listed_kind in ("social", "directory"):
            flags.append(f"listed_url_is_{f.listed_kind}")
        if found:
            src, dom, listed_rec, own = found
            url = f"https://{dom}/"
            cls = INSPECTED
            add("website", url, VERIFIED, f"discovery ({src})", f"ownership {own}")
        elif f.search_ran and f.guesses_checked and not f.search_site:
            cls = NONE_CONFIRMED
            add("website", "", VERIFIED, "domain discovery + web search", "none found")
        elif f.guesses_checked and not any(
            fl.endswith("_not_inspectable") for fl in flags
        ):
            cls = NONE_LIKELY
            add(
                "website",
                "",
                OBSERVED,
                "domain discovery (no web search)",
                "none found",
            )
        else:
            cls = NONE_UNCONFIRMED
            add("website", "", MISSING, "domain discovery incomplete", "not confirmed")

    # ---- identity corroboration and contact usability
    corroboration = []
    if lead.gbp_url:
        corroboration.append("Google Business Profile")
    corroboration += [
        e for e in lead.evidence if e.startswith(("phone listed on", "listed on"))
    ]
    corroboration += list(lead.extra.get("identity_sources", []) or [])
    if cls == INSPECTED and any(
        (e.field == "website_ownership" and e.value == "verified")
        or e.method == "ownership verified"
        for e in ev
    ):
        corroboration.append("own website shows the listed phone")
    add(
        "identity",
        "; ".join(corroboration),
        VERIFIED if corroboration else REPORTED,
        "independent sources" if corroboration else lead.source,
        "cross-source corroboration",
    )
    edom = email_domain(lead)
    email_ok = bool(lead.email)
    if edom and f.listed_kind == "own" and f.listed_dns in ("nxdomain", "noaddr"):
        if edom == registrable_domain(f.listed_url):
            email_ok = False
            flags.append("email_domain_unresolvable")
            add("email", lead.email, CONFLICTING, "DNS-over-HTTPS",
                "email domain does not resolve")  # fmt: skip

    # ---- deficiency (only from sufficient evidence)
    deficiency = None
    if cls == NONE_CONFIRMED:
        deficiency = 95
    elif cls == NONE_LIKELY:
        deficiency = 90
    elif cls == DEFUNCT:
        deficiency = 90 if f.listed_dns in ("nxdomain", "noaddr") else 85
    elif cls == INSPECTED:
        signals = site_signals(listed_rec, today)
        deficiency = signals["deficiency_points"]
        for k_, v in signals.items():
            add(
                f"site.{k_}",
                v,
                OBSERVED,
                "rendered inspection",
                "desktop 1366 + mobile 412",
            )
        cat = _category_ok(lead, listed_rec)
        if cat is False:
            flags.append("category_mismatch")
    if cls == INSPECTED and _free_host(url):
        flags.append("free_builder_subdomain")
        deficiency = max(deficiency or 0, 60)
    elif listed_rec and cls == INSPECTED and f.listed_kind == "own":
        if _has_path(f.listed_url) and "listed_deep_link_404" not in flags:
            flags.append("listed_on_parent_or_franchise_domain")

    # ---- viability (missing data adds nothing; it never subtracts)
    viability = 15 if lead.phone else 0
    age = _months_since(lead.last_activity, today) if lead.last_activity else None
    if age is not None:
        viability += 30 if age <= 12 else 20 if age <= 24 else 10 if age <= 36 else 0
    viability += 15 if len(datasets) >= 2 else 5 if datasets else 0
    viability += 10 if lead.address else 0
    viability += 10 if email_ok else 0
    if cls == INSPECTED:
        viability += 20  # a working site of their own shows the business operates
    if lead.gbp_url:
        viability += 10
    if lead.business_status == "OPERATIONAL":
        viability += 10
    if any(e.startswith("CLOSED") for e in lead.evidence):
        viability = 0
        flags.append("reported_closed")
    viability = min(100, viability)

    # ---- commercial suitability
    suitability = 60
    suitability += 10 if email_ok else 0
    suitability += 10 if lead.address else 0
    if "category_mismatch" in flags:
        suitability -= 40
    if "listed_on_parent_or_franchise_domain" in flags:
        suitability -= 40
    if lead.reviews is not None and lead.reviews > 500:
        suitability -= 20
    suitability = max(0, min(100, suitability))

    # ---- data confidence: how much of the judgement rests on evidence
    web_conf = {
        INSPECTED: 35,
        DEFUNCT: 35 if f.listed_dns in ("nxdomain", "noaddr") else 30,
        NONE_CONFIRMED: 30,
        NONE_LIKELY: 20,
        NONE_UNCONFIRMED: 5,
        UNVERIFIED: 5,
    }.get(cls, 0)
    confidence = web_conf
    confidence += 15 if lead.phone else 0
    confidence += 15 if lead.last_activity else 0
    confidence += 10 if len(datasets) >= 2 else 5 if datasets else 0
    confidence += 10 if lead.address else 0
    confidence += 15 if (cls == INSPECTED and _category_ok(lead, listed_rec)) else 0
    if cls in (DEFUNCT, NONE_CONFIRMED, NONE_LIKELY):
        confidence += 5  # category unverifiable without a site; partial credit
    if "category_mismatch" in flags:
        confidence -= 20
    confidence = max(0, min(100, confidence))

    # ---- gates
    fail = []
    if not lead.phone:
        fail.append("G1 no valid phone")
    if not lead.address:
        fail.append("G1 no street address")
    if g["require_identity_corroboration"] and not corroboration:
        fail.append("G1 identity not corroborated by an independent source")
    if age is None or age > g["activity_months"]:
        fail.append(f"G2 no dated activity within {g['activity_months']} months")
    if len(datasets) < g["min_dated_sources"]:
        fail.append("G2 no dated source")
    ok_classes = {NONE_CONFIRMED, DEFUNCT, INSPECTED}
    if g["accept_no_website_likely"]:
        ok_classes.add(NONE_LIKELY)
    if cls not in ok_classes:
        fail.append(f"G3 website evidence insufficient ({cls})")
    elif deficiency is None or deficiency < g["min_deficiency"]:
        fail.append(f"G3 deficiency {deficiency} < {g['min_deficiency']}")
    if viability < g["min_viability"]:
        fail.append(f"G4 viability {viability} < {g['min_viability']}")
    if confidence < g["min_confidence"]:
        fail.append(f"G5 confidence {confidence} < {g['min_confidence']}")
    for fl in (
        "category_mismatch",
        "listed_on_parent_or_franchise_domain",
        "reported_closed",
    ):
        if fl in flags:
            fail.append(f"G6 {fl}")
    if ledger_match:
        fail.append(f"G7 already delivered ({ledger_match.get('batch', '')})")

    return Assessment(
        website_class=cls,
        website_url=url,
        deficiency=deficiency,
        viability=viability,
        suitability=suitability,
        confidence=confidence,
        gate="HOLD" if fail else "PASS",
        failures=fail,
        flags=flags,
        signals=signals,
        evidence=[e.as_dict() for e in ev],
    )


def to_columns(a: Assessment, inspected_at: str) -> dict:
    """CSV columns for an assessment (full evidence goes to a JSONL sidecar)."""

    def s(v):
        return "" if v is None else v

    return {
        "QS Version": VERSION,
        "QS Website Class": a.website_class,
        "QS Website URL": a.website_url,
        "QS Deficiency Score": s(a.deficiency),
        "QS Viability Score": a.viability,
        "QS Suitability Score": a.suitability,
        "QS Confidence Score": a.confidence,
        "QS Gate": a.gate,
        "QS Gate Failures": "; ".join(a.failures),
        "QS Flags": "; ".join(a.flags),
        "QS Inspected At": inspected_at,
    }


# ------------------------------------------------------------------- batch


def qualify_all(
    leads: list[Lead],
    today: dt.date,
    dns_fn,
    render_fn,
    ledger=None,
    search_fn=None,
    gates: dict | None = None,
) -> list[Assessment]:
    """Gather evidence for every lead (one render batch) and assess it.

    Sets ``lead.extra`` QS columns and returns the assessments in order.
    """
    from concurrent.futures import ThreadPoolExecutor

    pending: dict[str, dict] = {}

    def collect(i):
        def fn(jobs):
            for j in jobs:
                pending[f"{i}|{j['id']}"] = dict(j, id=f"{i}|{j['id']}")
            return {}

        return fn

    cache: dict[str, str] = {}

    def dns(host):
        if host not in cache:
            status = dns_fn(host)
            if status == "unknown":  # both resolvers failed: try once more
                status = dns_fn(host)
            cache[host] = status
        return cache[host]

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda x: gather(x[1], dns, collect(x[0])), enumerate(leads)))
    recs = render_fn(list(pending.values())) if pending else {}
    out = []
    for i, lead in enumerate(leads):

        def lookup(jobs, i=i):
            got = {j["id"]: recs.get(f"{i}|{j['id']}") for j in jobs}
            return {k: v for k, v in got.items() if v}

        facts = gather(lead, dns, lookup, search_fn)
        a = assess(lead, facts, today, ledger.match(lead) if ledger else None, gates)
        lead.extra.update(to_columns(a, facts.observed_at))
        out.append(a)
    return out


def write_evidence(path: str, leads: list[Lead], results: list[Assessment]) -> None:
    """JSON-lines sidecar: every evidence record behind each lead's verdict."""
    import json

    with open(path, "w", encoding="utf-8") as f:
        for lead, a in zip(leads, results):
            row = {
                "lead_id": lead.source_id,
                "name": lead.name,
                "qs_version": VERSION,
                "website_class": a.website_class,
                "scores": {
                    "deficiency": a.deficiency,
                    "viability": a.viability,
                    "suitability": a.suitability,
                    "confidence": a.confidence,
                },
                "gate": a.gate,
                "failures": a.failures,
                "flags": a.flags,
                "signals": a.signals,
                "evidence": a.evidence,
            }
            f.write(json.dumps(row, default=str) + "\n")
