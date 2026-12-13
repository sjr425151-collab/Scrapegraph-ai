"""Daily run: discover -> dedupe -> verify -> score -> export (GoHighLevel CSV)."""

import argparse
import csv
import datetime as dt
import json
import logging
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

from . import config, net, sources, verify
from .lead import Lead, name_key, phone_digits
from .net import session

log = logging.getLogger("leadgen")

# ------------------------------------------------------------------ state


def load_state(path: str) -> dict:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"seen": {}, "google_cursor": 0}


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=0, sort_keys=True)
    os.replace(tmp, path)


def is_seen(state: dict, lead: Lead, today: dt.date) -> bool:
    """Delivered leads are never repeated; rejected ones are retried later."""
    for k in lead.keys:
        rec = state["seen"].get(k)
        if not rec:
            continue
        if rec["status"] == "delivered":
            return True
        if not config.STRICT and rec["status"] != "rejected":
            continue  # volume mode re-tries leads strict mode found too weak
        age = (today - dt.date.fromisoformat(rec["date"])).days
        if age < config.RECHECK_DAYS:
            return True
    return False


def mark(state: dict, lead: Lead, status: str, today: dt.date) -> None:
    for k in lead.keys:
        if state["seen"].get(k, {}).get("status") != "delivered":
            state["seen"][k] = {"status": status, "date": today.isoformat()}


def load_suppression(path: str) -> set[str]:
    """Manual exclusions (closed businesses, do-not-contact requests): one
    business name or phone number per line; '#' starts a comment."""
    out: set[str] = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.split("#")[0].strip()
                if line:
                    out.add(phone_digits(line) or name_key(line))
    return out


# ------------------------------------------------------------------ scoring

_STATUS_POINTS = {
    verify.NO_WEBSITE: 45,
    verify.SOCIAL_ONLY: 45,
    verify.BROKEN: 42,
    verify.PARKED: 40,
    verify.FREE_SUBDOMAIN: 35,
    verify.OUTDATED: 30,
    # No website points without inspection evidence (QS audit, Dec 2026):
    # unchecked, unconfirmed and uncheckable sites are unknown, not deficient.
    verify.UNCONFIRMED: 0,
    verify.UNCHECKABLE: 0,
    verify.NO_SITE_UNCHECKED: 0,
    verify.LISTED_UNCHECKED: 0,
    verify.ACTIVE: 0,
}


def score(lead: Lead) -> int:
    """0-100 commercial opportunity: website gap (45) + trade value (15) +
    proven demand/reputation (25) + reachability (15)."""
    pts = _STATUS_POINTS.get(lead.website_status, 0)
    pts += config.CATEGORY_WEIGHT.get(lead.category, 10)
    if lead.reviews:
        pts += min(20, round(5 * math.log2(1 + lead.reviews)))
        if lead.rating and lead.rating >= 4.0:
            pts += 5
    else:
        listings = sum(
            1 for e in lead.evidence if e.startswith(("phone listed on", "listed on"))
        )
        pts += min(10, 4 * listings + 3 * len(lead.socials))
    pts += 5  # verified phone (required to qualify)
    if lead.permits or lead.new_business:
        from .growth import growth_points

        pts += growth_points(lead.permits, lead.new_business)
    pts += 5 if lead.email else 0
    pts += 3 if lead.owner else 0
    pts += 2 if lead.address else 0
    return max(0, min(100, pts))


def has_activity(lead: Lead) -> bool:
    """Require independent evidence the business is operating."""
    if any(e.startswith("CLOSED") for e in lead.evidence):
        return False
    if lead.business_status == "OPERATIONAL":
        return True
    return bool(lead.socials) or any(
        e.startswith(("phone listed on", "listed on", "website", "own domain"))
        for e in lead.evidence
    )


_TRADE = {  # (what homeowners look for, how we describe their business)
    "Roofing Contractor": ("a roofer", "roofing"),
    "Siding & Exterior Contractor": ("siding or gutter work", "exterior"),
    "Remodeling Contractor": ("a remodeler", "remodeling"),
    "Home Improvement Company": ("home improvement help", "home improvement"),
    "Commercial Construction Company": ("a commercial builder", "construction"),
    "Residential Construction Company": ("a home builder", "home building"),
    "General Contractor": ("a contractor", "contracting"),
}
_BROKEN_PHRASES = [
    (r"no longer resolves", "the domain no longer resolves, so nothing loads"),
    (
        r"no web server address",
        "the domain isn't pointed at a website, so nothing loads",
    ),
    (r"HTTP (40\d|410)", r"it's showing a \1 'page not found' error"),
    (r"HTTP (5\d\d)", r"it's showing a \1 server error"),
    (r"redirects to (\S+)", r"it just redirects to \1"),
    (r"does not respond", "it doesn't load at all"),
]
_OUTDATED_PHRASES = [
    (r"not mobile-friendly.*", "isn't mobile-friendly"),
    (
        r"no valid HTTPS certificate.*",
        "shows a security warning to visitors on https:// (no valid SSL certificate)",
    ),
    (r"copyright footer last updated (\d{4})", r"still says \1 in the footer"),
    (r"no HTTPS.*", "is flagged 'Not secure' by browsers"),
    (r"legacy markup.*", "uses very old web technology"),
    (r"built with (.*)", r"was built with \1"),
]


def _phrase(text: str, table) -> str:
    for pat, repl in table:
        m = re.search(pat, text)
        if m:
            return m.expand(repl) if "\\" in repl else repl
    return text


def opener(lead: Lead) -> str:
    """Personalised first line built only from verified facts."""
    hi = f"Hi {lead.owner.split()[0]}" if lead.owner else "Hi"
    where = f" in {lead.city}" if lead.city else ""
    if lead.category in _TRADE:
        looking, biz = _TRADE[lead.category]
        who = "homeowners"
    else:  # any other industry (leadgen.export)
        trade = lead.category.lower()
        looking = f"{trade} services"
        biz, who = trade, "customers"
    if lead.permits >= 2:
        proof = (
            f"I saw you've pulled {lead.permits} permits in the last 12 months - "
            "congrats on staying busy - "
        )
    elif lead.new_business:
        proof = "I saw you registered as a contractor recently - congrats - "
    elif lead.reviews and lead.rating:
        proof = (
            f"You've earned a {lead.rating:.1f}-star Google rating from "
            f"{lead.reviews} reviews, "
        )
    elif "Facebook" in lead.socials:
        proof = "I came across your Facebook page, "
    else:
        proof = "I came across your business listing, "
    url = lead.listed_website or lead.website_url
    host = (urlparse(url).hostname or "").removeprefix("www.") if url else ""
    detail = lead.website_detail.split(": ", 1)[-1]
    s = lead.website_status
    if s in (verify.UNCONFIRMED, verify.NO_SITE_UNCHECKED):
        gap = (
            f"but I couldn't find a website of your own for {lead.name}, so {who}"
            f"{where} looking for {looking} may not be able to see your work "
            "before they call."
        )
    elif s in (verify.UNCHECKABLE, verify.LISTED_UNCHECKED):
        gap = (
            "and I wanted to ask how well your website is turning visitors"
            f"{where} into calls."
        )
    elif s in (verify.NO_WEBSITE, verify.SOCIAL_ONLY):
        gap = (
            f"but I couldn't find a website for {lead.name}, so {who}{where} "
            f"looking for {looking} can't see your work before they call."
        )
    elif s == verify.BROKEN:
        gap = (
            f"but {host or 'your website'} isn't working right now - "
            f"{_phrase(detail, _BROKEN_PHRASES)}."
        )
    elif s == verify.ACTIVE:
        if "tap-to-call" in lead.website_detail:
            gap = (
                f"and I noticed {host} doesn't have a tap-to-call button for "
                "mobile visitors."
            )
        elif "slow to respond" in lead.website_detail:
            gap = f"and I noticed {host} is slow to load, which costs calls."
        else:
            gap = f"and I wanted to ask how well {host} is turning visitors into calls."
    elif s == verify.PARKED:
        gap = f"but {host} is showing a placeholder page instead of your business."
    elif s == verify.FREE_SUBDOMAIN:
        gap = (
            "but your site is on a free builder subdomain rather than your own domain."
        )
    else:  # outdated
        first = detail.split(";")[0].strip()
        gap = f"but {host} {_phrase(first, _OUTDATED_PHRASES)}."
    return (
        f"{hi}, this is [Your Name] with Spotlight Marketing. {proof}{gap} "
        f"We build fast, mobile-ready websites for {biz} businesses{where} - "
        "worth a quick 10-minute call?"
    )


# ------------------------------------------------------------------ geocode

_last_geo = [0.0]


def in_region(state: str) -> bool:
    if state == "XX":
        return False
    return config.REGION == "US" or state == config.REGION


def fill_location(lead: Lead) -> bool:
    """Fill missing city/ZIP/state from coordinates via Nominatim (<=1 req/s).
    Returns True if a lookup was made."""
    if (lead.city and lead.zip and lead.state) or lead.lat is None:
        return False
    wait = 1.1 - (time.time() - _last_geo[0])
    if wait > 0:
        time.sleep(wait)
    try:
        r = session().get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": lead.lat, "lon": lead.lon, "format": "jsonv2", "zoom": 16},
            headers={"User-Agent": "SpotlightLeadgen/1.0 (lead verification)"},
            timeout=15,
        )
        addr = r.json().get("address", {})
    except Exception:  # noqa: BLE001 - best effort enrichment
        return True
    finally:
        _last_geo[0] = time.time()
    if addr.get("country_code") and addr["country_code"] != "us":
        lead.state = "XX"  # not in the US: caller drops it
        return True
    iso = addr.get("ISO3166-2-lvl4", "")
    if iso.startswith("US-"):
        if lead.state and lead.state != iso[3:]:
            log.info("state mismatch for %s: %s vs %s", lead.name, lead.state, iso)
        lead.state = lead.state or iso[3:]
    lead.city = lead.city or (
        addr.get("city")
        or addr.get("town")
        or addr.get("village")
        or addr.get("hamlet")
        or ""
    )
    lead.zip = lead.zip or (addr.get("postcode") or "")[:5]
    return True


# ------------------------------------------------------------------ export

GHL_COLUMNS = [
    "Company Name", "First Name", "Last Name", "Phone", "Email", "Address",
    "City", "State", "Postal Code", "Country", "Website", "Tags", "Source",
    "Business Category", "Lead Priority", "Opportunity Score", "Website Status",
    "Website Evidence",
    "Google Rating", "Google Review Count", "Google Business Profile", "Facebook",
    "Instagram", "LinkedIn", "Other Social", "Owner / Decision Maker",
    "Activity Evidence", "Permits (12 mo)", "Growth Signal", "Sales Opener",
    "Source URLs", "Discovery Date", "Lead Batch", "Lead ID",
]  # fmt: skip


def to_ghl(lead: Lead) -> dict:
    """Flat row matching GoHighLevel's contact CSV import (standard fields
    first, then custom fields). Also the payload basis for a future API push."""
    from .ghl import priority, tags_for

    first, _, last = lead.owner.partition(" ")
    other = {
        k: v
        for k, v in lead.socials.items()
        if k not in ("Facebook", "Instagram", "LinkedIn")
    }
    return {
        "Company Name": lead.name,
        "First Name": first,
        "Last Name": last,
        "Phone": f"+1{lead.phone}",
        "Email": lead.email,
        "Address": lead.address,
        "City": lead.city,
        "State": lead.state,
        "Postal Code": lead.zip,
        "Country": "US",
        "Website": (
            ""
            if lead.website_status
            in (
                verify.NO_WEBSITE,
                verify.SOCIAL_ONLY,
                verify.UNCONFIRMED,
                verify.NO_SITE_UNCHECKED,
            )
            else lead.website_url or lead.listed_website
        ),
        "Tags": ",".join(tags_for(lead)),
        "Source": f"Spotlight Leadgen ({lead.source})",
        "Business Category": lead.category,
        "Lead Priority": priority(lead.score),
        "Opportunity Score": lead.score,
        "Website Status": lead.website_status,
        "Website Evidence": lead.website_detail,
        "Google Rating": lead.rating if lead.rating is not None else "",
        "Google Review Count": lead.reviews if lead.reviews is not None else "",
        "Google Business Profile": lead.gbp_url,
        "Facebook": lead.socials.get("Facebook", ""),
        "Instagram": lead.socials.get("Instagram", ""),
        "LinkedIn": lead.socials.get("LinkedIn", ""),
        "Other Social": " | ".join(other.values()),
        "Owner / Decision Maker": lead.owner,
        "Activity Evidence": "; ".join(dict.fromkeys(lead.evidence)),
        "Permits (12 mo)": lead.permits or "",
        "Growth Signal": lead.growth,
        "Sales Opener": lead.opener,
        "Source URLs": " | ".join(lead.source_urls),
        "Discovery Date": lead.discovered,
        "Lead Batch": lead.batch
        or f"{lead.category} | {lead.state} | {lead.discovered}",
        "Lead ID": lead.source_id,
    }


def write_csv(path: str, leads: list[Lead], append: bool = False) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not (append and os.path.exists(path))
    with open(path, "a" if append else "w", newline="", encoding="utf-8") as f:
        extra = list(dict.fromkeys(k for lead in leads for k in lead.extra))
        w = csv.DictWriter(f, fieldnames=GHL_COLUMNS + extra)
        if new:
            w.writeheader()
        w.writerows({**to_ghl(lead), **lead.extra} for lead in leads)


# ------------------------------------------------------------------ run


def has_recent_activity(lead: Lead, today: dt.date) -> bool:
    """Volume-mode rule: a dated activity signal within RECENT_MONTHS."""
    if any(e.startswith("CLOSED") for e in lead.evidence):
        return False
    cutoff = today - dt.timedelta(days=round(config.RECENT_MONTHS * 30.44))
    return lead.last_activity >= cutoff.isoformat()


def qualifies(lead: Lead, today: dt.date) -> bool:
    if lead.reviews is not None and lead.reviews >= config.MAX_REVIEWS:
        return False
    if not config.VERIFY:
        return has_recent_activity(lead, today)
    if config.STRICT:
        return lead.website_status in verify.QUALIFYING and has_activity(lead)
    return lead.website_status in verify.QUALIFYING_VOLUME and has_recent_activity(
        lead, today
    )


def run(target: int, data_dir: str, out_dir: str, workers: int = 6) -> str:
    today = dt.date.today()
    state_path = os.path.join(data_dir, "state.json")
    state = load_state(state_path)
    net.load_search_cache(os.path.join(data_dir, "search_cache.json"))
    if not net.search_provider():
        log.warning(
            "No SERPER_API_KEY/BRAVE_API_KEY: only cached searches are used; "
            "no-website claims without a cached search stay unconfirmed."
        )
    log.info("region=%s strict=%s target=%d", config.REGION, config.STRICT, target)

    suppressed = load_suppression(os.path.join(data_dir, "suppress.txt"))
    cutoff = (
        today - dt.timedelta(days=round(config.RECENT_MONTHS * 30.44))
    ).isoformat()
    use = config.SOURCES
    candidates = sources.google_candidates(state) if "google" in use else []
    if "overture" in use:
        candidates += sources.overture_candidates(
            max(2000, target * 12) if target > 0 else 0, cutoff
        )
    if "osm" in use:
        candidates += sources.osm_candidates(data_dir)
    fresh, keys = [], set()
    for c in candidates:
        if config.CHAINS.search(c.name) or is_seen(state, c, today):
            continue
        if verify.seo_style_name(c.name, c.city, c.state):
            continue
        if c.phone in suppressed or name_key(c.name) in suppressed:
            continue
        if any(k in keys for k in c.keys):
            continue  # duplicate across sources within this run
        if not config.STRICT and not c.listed_website and c.last_activity < cutoff:
            continue  # volume mode: no way left to show recent activity
        keys.update(c.keys)
        fresh.append(c)
    # Most promising first: recent activity, then no site, then reviews.
    fresh.sort(
        key=lambda c: (
            c.last_activity < cutoff,
            bool(c.listed_website),
            -(c.reviews or 0),
        )
    )
    log.info("%d new candidates to verify (target %d)", len(fresh), target)
    if config.STRICT:
        # Know the city before cross-referencing, so a same-name business
        # elsewhere is never mistaken for this one.
        for c in fresh:
            fill_location(c)
        fresh = [c for c in fresh if in_region(c.state)]

    qualified: list[Lead] = []
    good = 0  # qualified leads with a substantive website finding
    stop_at = target * (1.5 if config.STRICT else 1) if target > 0 else float("inf")
    if config.VERIFY:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(verify.verify, c): c for c in fresh}
            for fut in as_completed(futures):
                lead = futures[fut]
                try:
                    fut.result()
                except (
                    Exception
                ) as e:  # noqa: BLE001 - one bad site must not kill the run
                    log.warning("verify failed for %s: %s", lead.name, e)
                    continue
                ok = qualifies(lead, today)
                if ok:
                    mark(state, lead, "pending", today)
                elif lead.website_status == verify.ACTIVE:
                    mark(state, lead, "rejected", today)  # has a modern site
                elif lead.website_status not in (
                    verify.UNCHECKABLE,
                    verify.UNCONFIRMED,
                ):
                    mark(state, lead, "weak", today)
                log.info(
                    "%-45s %-32s %s",
                    lead.name[:45],
                    lead.website_status,
                    "QUALIFIED" if ok else "",
                )
                if ok:
                    qualified.append(lead)
                    good += lead.website_status != verify.UNCHECKABLE
                if good >= stop_at:
                    for f in futures:
                        f.cancel()
                    break

    else:  # export everything that passes the listing-level rules
        for lead in fresh:
            lead.website_status = (
                verify.LISTED_UNCHECKED
                if lead.listed_website
                else verify.NO_SITE_UNCHECKED
            )
            lead.website_detail = "website not checked (export without site audit)"
            if qualifies(lead, today):
                qualified.append(lead)

    final, lookups = [], 0
    for lead in qualified:
        if lookups < config.GEOCODE_MAX:
            lookups += fill_location(lead)
        if not in_region(lead.state):
            mark(state, lead, "rejected", today)
            continue
        lead.discovered = today.isoformat()
        lead.score = score(lead)
        lead.opener = opener(lead)
        final.append(lead)
    final.sort(key=lambda x: -x.score)
    if target > 0:
        final, overflow = final[:target], final[target:]
    else:
        overflow = []
    for lead in overflow:  # verified but over today's quota: allow again tomorrow
        for k in lead.keys:
            state["seen"].pop(k, None)
    for lead in final:
        mark(state, lead, "delivered", today)

    region = "michigan" if config.REGION == "MI" else config.REGION.lower()
    out = os.path.join(out_dir, f"{region}_contractor_leads_{today.isoformat()}.csv")
    write_csv(out, final)
    write_csv(os.path.join(data_dir, "all_leads.csv"), final, append=True)
    save_state(state_path, state)
    net.save_search_cache()
    needed = os.path.join(data_dir, "search_needed.txt")
    if os.path.exists(needed):
        os.remove(needed)
    if net.missed_queries and config.STRICT:
        with open(needed, "w", encoding="utf-8") as f:
            f.write("\n".join(dict.fromkeys(net.missed_queries)) + "\n")
        log.info(
            "%d searches still needed (see search_needed.txt)", len(net.missed_queries)
        )
    log.info("Delivered %d leads -> %s", len(final), out)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="Contractor lead engine")
    p.add_argument("--target", type=int, default=config.DAILY_TARGET)
    p.add_argument("--data-dir", default=config.DATA_DIR)
    p.add_argument("--out-dir", default=config.OUTPUT_DIR)
    p.add_argument("--workers", type=int, default=6 if config.STRICT else 16)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    print(run(a.target, a.data_dir, a.out_dir, a.workers))


if __name__ == "__main__":
    main()
