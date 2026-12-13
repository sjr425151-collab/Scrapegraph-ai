"""Tier B screen: live websites with measurable weaknesses.

Definitions (SAE-01A lead-qualification.md, as agreed):
    W3 not secure: no HTTPS, or an invalid/expired certificate.
    W4 not mobile-ready: no viewport meta, or horizontal overflow at 412 px.
    W5 slow on mobile: PageSpeed Insights mobile performance below 50.
    Tier B = two or more of W3-W5, excluding sites with a "website by ..."
    agency credit dated within the last 18 months.

Columns added to the CSV (all from public pages; nothing is sent):
    tier, https_ok, viewport_ok, overflow_px, tel_link, form_present,
    copyright_year, cms_version, psi_mobile_score, screened_on.

W4 overflow needs Node + Playwright (``mobile_probe.js``); without them the
viewport tag alone decides W4. W5 needs a PageSpeed key (``PSI_API_KEY``; a
dummy value works where an egress proxy injects the real header); without
it W5 is unknown and one-signal sites are tiered ``B-candidate``.
"""

import datetime as dt
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import verify
from .lead import Lead
from .net import fetch, session

log = logging.getLogger("leadgen")
PROBE = os.path.join(os.path.dirname(__file__), "mobile_probe.js")
GAP = {
    verify.NO_WEBSITE, verify.SOCIAL_ONLY, verify.BROKEN, verify.PARKED,
    verify.FREE_SUBDOMAIN, verify.OUTDATED, verify.UNCONFIRMED, verify.NO_SITE_UNCHECKED,
}  # fmt: skip
LIVE = {verify.ACTIVE, verify.OUTDATED}
AGENCY = re.compile(
    r"\b(website|web site|web design|site|designed|developed|built)\s+(by|with)\b", re.I
)
PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


def _host(lead: Lead) -> str:
    url = lead.website_url or lead.listed_website
    return (urlparse(url if "//" in url else "https://" + url).hostname or "").lower()


def _page_signals(lead: Lead) -> dict:
    host = _host(lead)
    cert_bad = "certificate" in lead.website_detail or "no HTTPS" in lead.website_detail
    page = fetch(f"https://{host}/")
    https_ok = page.status is not None and page.status < 400 and not cert_bad
    html = page.text if https_ok else ""
    low = html.lower()
    gen = re.search(r'name="generator"\s+content="([^"]+)"', low)
    return {
        "https_ok": https_ok,
        "viewport_ok": (
            bool(re.search(r"name\s*=\s*[\"']?viewport", low)) if html else None
        ),
        "tel_link": ("tel:" in low) if html else None,
        "form_present": ("<form" in low) if html else None,
        "copyright_year": verify.copyright_year(html) or "",
        "cms_version": gen.group(1) if gen else "",
        "agency_credit": (
            bool(AGENCY.search(verify.visible_text(html)[-3000:])) if html else False
        ),
    }


def _probe(leads: list[Lead]) -> dict:
    """Run the headless 412 px probe; returns {source_id: result} or {}."""
    if not (shutil.which("node") and os.path.exists(PROBE)):
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        src, out = os.path.join(tmp, "in.json"), os.path.join(tmp, "out.jsonl")
        with open(src, "w") as f:
            json.dump(
                [{"id": x.source_id, "url": f"https://{_host(x)}/"} for x in leads], f
            )
        try:
            subprocess.run(["node", PROBE, src, out, "8"], check=True, timeout=3600)
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("mobile probe unavailable (%s); W4 uses viewport only", e)
            return {}
        with open(out) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    return {r["id"]: r for r in rows if "error" not in r}


def _psi(url: str) -> int | None:
    key = os.getenv("PSI_API_KEY")
    if not key:
        return None
    try:
        r = session().get(
            PSI_URL,
            params={"url": url, "strategy": "mobile", "category": "performance"},
            headers={"X-Goog-Api-Key": key},
            timeout=120,
        )
        score = r.json()["lighthouseResult"]["categories"]["performance"]["score"]
        return round(score * 100) if score is not None else None
    except Exception:  # noqa: BLE001 - PSI is best effort
        return None


def assign_tier(website_status: str, w3, w4, w5, excluded: bool) -> str:
    """A = website gap (existing rule, incl. outdated); B = 2+ of W3-W5;
    B-candidate = exactly one of W3/W4 while W5 is unknown; '' otherwise.
    W values of None mean "not measured"."""
    if website_status in GAP:
        return "A"
    if excluded:
        return ""
    hits = sum(bool(w) for w in (w3, w4, w5) if w is not None)
    if hits >= 2:
        return "B"
    if hits == 1 and w5 is None:
        return "B-candidate"
    return ""


def screen(leads: list[Lead], today: dt.date | None = None) -> None:
    """Fill Tier B columns on ``leads`` (website check must have run)."""
    today = today or dt.date.today()
    live = [x for x in leads if x.website_status in LIVE and _host(x)]
    log.info("Tier B screen: %d live sites", len(live))
    with ThreadPoolExecutor(16) as pool:
        signals = dict(zip((x.source_id for x in live), pool.map(_page_signals, live)))
    probe = _probe(live)
    with ThreadPoolExecutor(4) as pool:
        psi = dict(
            zip(
                (x.source_id for x in live),
                pool.map(lambda x: _psi(f"https://{_host(x)}/"), live),
            )
        )
    for x in leads:
        s = signals.get(x.source_id, {})
        pr = probe.get(x.source_id, {})
        viewport_ok = pr.get("vp", s.get("viewport_ok"))
        overflow = max(0, pr["sw"] - 412) if "sw" in pr else ""
        w3 = (not s["https_ok"]) if s else None
        w4 = None if viewport_ok is None else (not viewport_ok or (overflow or 0) > 1)
        score = psi.get(x.source_id)
        w5 = None if score is None else score < 50
        recent_credit = bool(s.get("agency_credit")) and (
            int(s.get("copyright_year") or 0) >= today.year - 1
        )
        excluded = recent_credit or (
            score is not None and score >= 80 and not w3 and not w4
        )
        x.extra.update(
            {
                "tier": assign_tier(x.website_status, w3, w4, w5, excluded),
                "https_ok": "" if w3 is None else (not w3),
                "viewport_ok": "" if viewport_ok is None else viewport_ok,
                "overflow_px": overflow,
                "tel_link": "" if s.get("tel_link") is None else s.get("tel_link"),
                "form_present": (
                    "" if s.get("form_present") is None else s.get("form_present")
                ),
                "copyright_year": s.get("copyright_year", ""),
                "cms_version": s.get("cms_version", ""),
                "psi_mobile_score": "" if score is None else score,
                "screened_on": today.isoformat() if s else "",
            }
        )
