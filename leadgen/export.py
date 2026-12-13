"""Any-industry lead export from Overture Maps Places (no LLM, no paid APIs).

Examples::

    python -m leadgen.export --list-categories dentist
    python -m leadgen.export --industry "dentist" --region TX
    python -m leadgen.export --industry "plumbing" --region "Austin, TX" --radius 30
    python -m leadgen.export --industry "roofing" --region US --no-website-only

Rules (same as volume mode): US business, open, not a branded chain, a
dialable phone number, a dated listing update within ``--recent-months`` and
fewer than ``--max-reviews`` reviews when a count is known. Websites are not
audited; each row says whether a website is listed.
"""

import argparse
import collections
import datetime as dt
import json
import logging
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, growth, pipeline, sources, tierb, verify
from .lead import Lead, name_key, phone_digits
from .net import session

log = logging.getLogger("leadgen")
_US_BBOX = "bbox.xmin BETWEEN -180 AND -65 AND bbox.ymin BETWEEN 17 AND 72"


def _path(release: str) -> str:
    return f"s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"


def category_catalog(con, release: str, data_dir: str) -> list[dict]:
    """US category list [{primary, hierarchy, n}], cached per Overture release."""
    cache = os.path.join(data_dir, f"overture_categories_{release}.json")
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            return json.load(f)
    rows = con.execute(
        f"""SELECT taxonomy.primary, any_value(taxonomy.hierarchy), count(*)
            FROM read_parquet('{_path(release)}')
            WHERE {_US_BBOX} AND addresses[1].country = 'US'
              AND taxonomy.primary IS NOT NULL
            GROUP BY 1 ORDER BY 3 DESC"""
    ).fetchall()
    cats = [{"primary": p, "hierarchy": h or [], "n": n} for p, h, n in rows]
    os.makedirs(data_dir, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as f:
        json.dump(cats, f)
    return cats


def _stems(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z]+", text.lower()):
        if len(w) < 3 or w in ("and", "the", "for", "services", "service", "company"):
            continue
        for suf in ("ers", "ing", "ies", "es", "er", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


# Categories that rarely mean "the businesses that do X" unless asked for.
_OFF_INTENT = r"school|university|college|store|supply|supplies|supplier|wholesale|manufactur|equipment|association"


def match_categories(industry: str, catalog: list[dict]) -> list[dict]:
    """Categories for a free-text industry: exact phrase first, then all words,
    then any word. Comma-separated industries are matched independently."""
    found: dict[str, dict] = {}
    for part in [p.strip() for p in industry.split(",") if p.strip()]:
        phrase = re.sub(r"[^a-z]+", "_", part.lower()).strip("_")
        stems = _stems(part)

        def text(c):
            return " ".join([c["primary"], *c["hierarchy"]])

        tiers = [
            lambda c: re.search(rf"(^|_){phrase}", c["primary"]),
            lambda c: stems and all(s in text(c) for s in stems),
            lambda c: any(re.search(rf"(^|_){s}", c["primary"]) for s in stems),
        ]
        for test in tiers:
            hits = [c for c in catalog if test(c)]
            if hits:
                found.update({c["primary"]: c for c in hits})
                break
    by_name = {c["primary"]: c for c in catalog}
    parents: dict[str, int] = {}
    for c in found.values():
        if len(c["hierarchy"]) >= 2:
            parents[c["hierarchy"][-2]] = parents.get(c["hierarchy"][-2], 0) + 1
    for parent, kids in parents.items():  # e.g. dental_clinic for *_dentistry
        # Only specific parents (depth >= 3), never buckets like home_service.
        if kids >= 2 and parent in by_name and len(by_name[parent]["hierarchy"]) >= 3:
            found[parent] = by_name[parent]
    off = re.compile(_OFF_INTENT)
    if not off.search(industry.lower()):
        found = {k: v for k, v in found.items() if not off.search(k)}
    return sorted(found.values(), key=lambda c: -c["n"])


def region_states(region: str) -> set[str] | None:
    """State codes a region covers (None = nationwide)."""
    r = region.strip()
    if r.upper() in ("US", "USA", "NATIONWIDE", "ALL", ""):
        return None
    out = set()
    for part in [p.strip() for p in r.split(";") if p.strip()]:
        tail = part.split(",")[-1].strip()
        code = tail.upper() if tail.upper() in config.US_STATES else None
        out.add(code or config.STATE_BY_NAME.get(tail.lower(), ""))
    return {s for s in out if s}


def _probe_site(lead: Lead) -> None:
    """Government-only leads: look for an own website on name-based domains
    (DNS + one page fetch); otherwise mark the absence as unconfirmed."""
    try:
        for domain in verify.guess_domains(lead.name, lead.city):
            if verify.dns_status(domain) != "ok":
                continue
            page, _ = verify._get(domain)
            if (
                page
                and page.status
                and page.status < 400
                and verify._belongs(lead, page)
            ):
                lead.listed_website = f"https://{domain}"
                lead.website_status = verify.LISTED_UNCHECKED
                lead.website_detail = f"own site {domain} found on a name-based domain"
                return
    except Exception:  # noqa: BLE001 - best effort
        pass
    lead.website_status = verify.UNCONFIRMED
    lead.website_detail = (
        "no website in the government record or on name-based domains "
        "(not fully confirmed)"
    )


def parse_region(region: str, radius_miles: float) -> tuple[str, str]:
    """Return (SQL filter, label). Accepts US, state code/name, 'City, ST'."""
    r = region.strip()
    if r.upper() in ("US", "USA", "NATIONWIDE", "ALL", ""):
        return "", "us"
    states = []
    for part in [p.strip() for p in r.split(";") if p.strip()]:
        code = part.upper() if part.upper() in config.US_STATES else None
        code = code or config.STATE_BY_NAME.get(part.lower())
        if code:
            states.append(code)
            continue
        # "City, ST": geocode and use a radius box (catches suburbs).
        res = None
        for attempt in range(4):  # transient network errors happen
            try:
                res = (
                    session()
                    .get(
                        "https://nominatim.openstreetmap.org/search",
                        params={"q": f"{part}, USA", "format": "jsonv2", "limit": 1},
                        headers={"User-Agent": "SpotlightLeadgen/1.0 (lead export)"},
                        timeout=20,
                    )
                    .json()
                )
                break
            except Exception:  # noqa: BLE001
                time.sleep(2 * (attempt + 1))
        if not res:
            raise SystemExit(f"Could not locate region {part!r}")
        lat, lon = float(res[0]["lat"]), float(res[0]["lon"])
        dlat = radius_miles / 69.0
        dlon = radius_miles / (69.0 * max(0.2, math.cos(math.radians(lat))))
        box = (
            f"(bbox.ymin BETWEEN {lat - dlat} AND {lat + dlat} AND "
            f"bbox.xmin BETWEEN {lon - dlon} AND {lon + dlon})"
        )
        label = re.sub(r"[^a-z]+", "-", part.lower()).strip("-")
        return f"AND {box}", label
    codes = ",".join(f"'{s}','US-{s}'" for s in states)  # Overture uses both
    return f"AND addresses[1].region IN ({codes})", "-".join(states).lower()


def _clean_city(city: str) -> str:
    """'FLINT' -> 'Flint', 'Port-Huron' -> 'Port Huron'."""
    city = city.strip()
    if re.fullmatch(r"[A-Za-z]+(-[A-Za-z]+)+", city):
        city = city.replace("-", " ")
    return city.title() if city.isupper() or city.islower() else city


def _pretty(cat: str) -> str:
    return cat.replace("_", " ").title()


def fetch(con, release, cats, region_sql, cutoff, name_filter="") -> list[tuple]:
    names = ",".join("'" + c.replace("'", "''") + "'" for c in cats)
    name_sql = (
        "AND regexp_matches(lower(names.primary), '"
        + name_filter.lower().replace("'", "''")
        + "')"
        if name_filter
        else ""
    )
    dated = sources._DATED
    recency = (
        f"AND list_max([x.update_time FOR x IN sources IF x.dataset IN ({dated})])"
        f" >= '{cutoff}'"
        if cutoff
        else ""
    )
    return con.execute(f"""
        SELECT id, names.primary, taxonomy.primary, phones, websites, socials, emails,
               addresses[1].freeform, addresses[1].locality, addresses[1].postcode,
               addresses[1].region, bbox.ymin, bbox.xmin,
               list_max([x.update_time FOR x IN sources IF x.dataset IN ({dated})]),
               list_distinct([x.dataset FOR x IN sources
                   IF x.dataset IN ({dated}) AND x.update_time >= '{cutoff}'])
        FROM read_parquet('{_path(release)}')
        WHERE {_US_BBOX} AND addresses[1].country = 'US' {region_sql}
          AND taxonomy.primary IN ({names})
          AND len(phones) > 0
          AND coalesce(operating_status, 'open') = 'open'
          AND brand.wikidata IS NULL
          AND confidence >= 0.5
          {recency}
          {name_sql}
        """).fetchall()


def to_lead(row: tuple, release: str) -> Lead | None:
    (pid, name, cat, phones, websites, socials, emails, street, city, zip_,
     region, lat, lon, updated, datasets) = row  # fmt: skip
    name = (name or "").strip()
    phone = next((d for d in (phone_digits(p) for p in phones or []) if d), "")
    if not name or not phone or phone[:3] in config.CANADA_AREA_CODES:
        return None
    state = (region or "").upper().removeprefix("US-")
    if state not in config.US_STATES:
        state = config.state_from_zip(zip_ or "")
    if (city or "").lower() == config.US_STATES.get(state, "").lower():
        city = ""  # locality filled with the state name
    if config.CHAINS.search(name):
        return None
    if not state or verify.seo_style_name(name, city or "", state):
        return None
    lead = Lead(
        name=name,
        phone=phone,
        category=_pretty(cat),
        source="Overture Maps",
        source_id=f"overture:{pid}",
        city=_clean_city(city or ""),
        zip=(zip_ or "")[:5],
        state=state,
        address=street or "",
        email=(emails or [""])[0],
        listed_website=(websites or [""])[0],
        lat=lat,
        lon=lon,
    )
    for url in socials or []:
        lead.add_social(url)
        lead.add_source(url)
    updated = (updated or "")[:10]
    lead.datasets = list(datasets or [])
    lead.last_activity = updated
    if updated:
        lead.evidence.append(
            f"listing updated {updated} in {'/'.join(datasets or [])} data "
            f"(Overture Maps {release})"
        )
    else:
        lead.evidence.append(
            f"open listing in Overture Maps {release} (no dated update)"
        )
    return lead


MULTI_LOCATION = 3  # same business name at this many listings = not independent

# Rules loosened step by step until --min-leads is reached:
# (activity window in months, 0 = any; review cap).
LADDER = [(24, 100), (24, 300), (36, 500), (60, 500), (0, 500)]


def _cutoff(months: int, today: dt.date) -> str:
    if months <= 0:
        return ""
    return (today - dt.timedelta(days=round(months * 30.44))).isoformat()


def passes(lead: Lead, months: int, max_reviews: int, today: dt.date) -> bool:
    if lead.reviews is not None and lead.reviews >= max_reviews:
        return False
    return months <= 0 or lead.last_activity >= _cutoff(months, today)


def choose_tier(
    leads: list[Lead], ladder: list, min_leads: int, today: dt.date
) -> tuple[int, list[Lead], list[int]]:
    """First ladder step with at least ``min_leads`` leads (else the last).
    Returns (step index, leads kept, lead counts for each step tried)."""
    counts = []
    for i, (months, max_reviews) in enumerate(ladder):
        kept = [x for x in leads if passes(x, months, max_reviews, today)]
        counts.append(len(kept))
        if len(kept) >= min_leads or i == len(ladder) - 1:
            return i, kept, counts
    return 0, [], counts  # unreachable: ladder is never empty


# --keep-sites groups -> website statuses.
SITE_GROUPS = {
    "none": {
        verify.NO_WEBSITE,
        verify.NO_SITE_UNCHECKED,
        verify.UNCONFIRMED,
        verify.SOCIAL_ONLY,
    },
    "broken": {verify.BROKEN},
    "parked": {verify.PARKED, verify.FREE_SUBDOMAIN},
    "outdated": {verify.OUTDATED},
    "uncheckable": {verify.UNCHECKABLE},
    "ok": {verify.ACTIVE},
}


def _site_check(leads: list[Lead], opportunities_only: bool) -> list[Lead]:
    listed = [x for x in leads if x.listed_website]
    log.info("light-checking %d websites", len(listed))
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(_safe_check, listed))
    if opportunities_only:
        leads = [x for x in leads if x.website_status != verify.ACTIVE]
    for x in leads:
        x.score = pipeline.score(x)
        x.opener = pipeline.opener(x)
    log.info(
        "site grades: %s", dict(collections.Counter(x.website_status for x in listed))
    )
    return leads


def _safe_check(lead: Lead) -> None:
    try:
        verify.light_check(lead)
    except Exception as e:  # noqa: BLE001 - one bad site must not stop the export
        lead.website_status = verify.UNCHECKABLE
        lead.website_detail = f"check failed: {type(e).__name__}"


def main() -> None:
    p = argparse.ArgumentParser(description="Any-industry lead export")
    p.add_argument("--industry", help='e.g. "dentist" or "plumbing, hvac"')
    p.add_argument("--categories", help="exact Overture categories, comma-separated")
    p.add_argument(
        "--name-exclude",
        default="",
        help="regex: drop businesses whose name matches, e.g. 'waterproof|drain'",
    )
    p.add_argument(
        "--name-filter",
        default="",
        help="regex the business name must match, e.g. 'basement' (for niches "
        "without their own category; combine with broad --categories)",
    )
    p.add_argument("--list-categories", metavar="TERM", help="show matching categories")
    p.add_argument("--region", default="US", help='US | TX | Texas | "Austin, TX"')
    p.add_argument("--radius", type=float, default=25, help="miles around a city")
    p.add_argument(
        "--recent-months",
        type=int,
        help="fixed rule: dated listing update within N months (0 = any); "
        "disables the automatic ladder",
    )
    p.add_argument(
        "--max-reviews",
        type=int,
        help="fixed rule: fewer than N reviews; disables the automatic ladder",
    )
    p.add_argument(
        "--min-leads",
        type=int,
        default=100,
        help="loosen the rules step by step (LADDER) until this many leads",
    )
    p.add_argument("--no-website-only", action="store_true")
    p.add_argument(
        "--growth",
        action="store_true",
        help="add permit / new-registration growth signals and government-only leads",
    )
    p.add_argument(
        "--check-sites",
        action="store_true",
        help="light one-request grade of each listed website",
    )
    p.add_argument(
        "--keep-sites",
        default="",
        help="check sites and keep only these groups (comma-separated): "
        + ", ".join(SITE_GROUPS),
    )
    p.add_argument(
        "--tier-b",
        action="store_true",
        help="add Tier B columns (W3 not secure, W4 not mobile-ready, W5 slow) "
        "for live sites; implies --check-sites. W5 needs PSI_API_KEY",
    )
    p.add_argument(
        "--tiers",
        default="",
        help="with --tier-b: keep only these tiers, e.g. 'A,B' or 'A,B,B-candidate'",
    )
    p.add_argument(
        "--opportunities-only",
        action="store_true",
        help="with --check-sites: drop leads whose website passed the check",
    )
    p.add_argument(
        "--qualify",
        action="store_true",
        help="apply the QS production standard (DNS, rendered desktop+mobile "
        "inspection, discovery, scores, gates); writes _qs_pass/_qs_hold CSVs "
        "and an evidence JSONL",
    )
    p.add_argument(
        "--record-delivery",
        metavar="DESTINATION",
        help="with --qualify: add QS-passing leads to the dedup ledger as "
        "delivered to DESTINATION (only for an approved delivery)",
    )
    p.add_argument("--data-dir", default=config.DATA_DIR)
    p.add_argument("--out-dir", default=config.OUTPUT_DIR)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    release = sources._overture_release()
    con = sources._duckdb()
    con.execute(f"SET threads={os.cpu_count() or 4}")
    catalog = category_catalog(con, release, a.data_dir)
    if a.list_categories:
        for c in match_categories(a.list_categories, catalog):
            print(f"{c['n']:>8}  {c['primary']}  ({' > '.join(c['hierarchy'])})")
        return
    if a.categories:
        cats = [c.strip() for c in a.categories.split(",") if c.strip()]
    elif a.industry:
        cats = [c["primary"] for c in match_categories(a.industry, catalog)]
    else:
        p.error("give --industry, --categories or --list-categories")
    if not cats:
        raise SystemExit("No Overture categories matched; try --list-categories")
    log.info("categories: %s", ", ".join(cats))

    today = dt.date.today()
    if a.recent_months is not None or a.max_reviews is not None:
        ladder = [
            (
                config.RECENT_MONTHS if a.recent_months is None else a.recent_months,
                config.MAX_REVIEWS if a.max_reviews is None else a.max_reviews,
            )
        ]
    else:
        ladder = LADDER
    loosest = min(m for m, _ in ladder)
    region_sql, region_label = parse_region(a.region, a.radius)
    for attempt in range(3):  # S3 reads occasionally drop; retry the query
        try:
            rows = fetch(
                con, release, cats, region_sql, _cutoff(loosest, today), a.name_filter
            )
            break
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                raise
            log.warning("Overture query failed (%s); retrying", type(e).__name__)
            time.sleep(5 * (attempt + 1))
    rows.sort(key=lambda r: r[13] or "", reverse=True)  # newest listing wins dedup
    suppressed = pipeline.load_suppression(os.path.join(a.data_dir, "suppress.txt"))

    # Businesses listed at 3+ locations are established multi-location firms,
    # not the independent small businesses this engine targets.
    locations = collections.Counter(name_key(r[1] or "") for r in rows)
    exclude = re.compile(a.name_exclude, re.I) if a.name_exclude else None
    leads, phones, names = [], set(), set()
    for row in rows:
        if locations[name_key(row[1] or "")] >= MULTI_LOCATION:
            continue
        if exclude and exclude.search(row[1] or ""):
            continue
        lead = to_lead(row, release)
        if not lead or lead.phone in phones or lead.phone in suppressed:
            continue
        biz = f"{name_key(lead.name)}|{lead.city.lower()}|{lead.state}"
        if biz in names:
            continue  # same business listed under another number
        phones.add(lead.phone)
        names.add(biz)
        lead.website_status = (
            verify.LISTED_UNCHECKED if lead.listed_website else verify.NO_SITE_UNCHECKED
        )
        lead.website_detail = "website not checked (export without site audit)"
        lead.discovered = today.isoformat()
        lead.industry = a.industry or _pretty(cats[0])
        lead.batch = f"{lead.industry} | {a.region} | {today}"
        lead.score = pipeline.score(lead)
        lead.opener = pipeline.opener(lead)
        leads.append(lead)
    if a.growth:
        stems = _stems(a.industry or " ".join(cats))
        category = _pretty(cats[0]) if len(cats) == 1 else "Contractor"
        extra = growth.apply(leads, region_states(a.region), stems, category, today)
        log.info("checking name-based domains for %d new leads", len(extra))
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(_probe_site, extra))
        for lead in extra:
            if lead.phone in suppressed:
                continue
            lead.discovered = today.isoformat()
            lead.industry = a.industry or _pretty(cats[0])
            lead.batch = f"{lead.industry} | {a.region} | {today}"
            leads.append(lead)
        for lead in leads:
            lead.score = pipeline.score(lead)
            lead.opener = pipeline.opener(lead)
    if a.no_website_only:  # after growth matching, so listed sites are known
        leads = [x for x in leads if not x.listed_website]
    if a.keep_sites:
        a.check_sites = True
        keep = set()
        for g in a.keep_sites.split(","):
            if g.strip() not in SITE_GROUPS:
                raise SystemExit(
                    f"--keep-sites: unknown group {g!r}; use {list(SITE_GROUPS)}"
                )
            keep |= SITE_GROUPS[g.strip()]
        leads = _site_check(leads, False)
        before = collections.Counter(x.website_status for x in leads)
        leads = [x for x in leads if x.website_status in keep]
        log.info("kept site groups %s; dropped %s", a.keep_sites,
                 {k: v for k, v in before.items() if k not in keep})  # fmt: skip
    elif a.check_sites and a.opportunities_only:
        # Check first so the ladder counts only leads worth calling.
        leads = _site_check(leads, True)
    step, leads, counts = choose_tier(leads, ladder, a.min_leads, today)
    months, max_reviews = ladder[step]
    log.info(
        "rules used: %s, under %d reviews (step %d of %d; leads per step tried: %s)",
        f"activity within {months} months" if months > 0 else "any activity",
        max_reviews,
        step + 1,
        len(ladder),
        counts,
    )
    if a.tier_b and not a.check_sites:
        a.check_sites = True  # Tier B needs graded live sites
    if a.check_sites and not a.opportunities_only and not a.keep_sites:
        leads = _site_check(leads, False)
    if a.tier_b:
        tierb.screen(leads, today)
        log.info("tiers: %s", dict(collections.Counter(x.extra["tier"] for x in leads)))
        if a.tiers:
            want = {t.strip() for t in a.tiers.split(",")}
            leads = [x for x in leads if x.extra["tier"] in want]
    leads.sort(key=lambda x: (-x.score, x.state, x.city))

    slug = re.sub(r"[^a-z0-9]+", "-", (a.industry or cats[0]).lower()).strip("-")
    out = os.path.join(a.out_dir, f"{slug}_{region_label}_leads_{today}.csv")
    pipeline.write_csv(out, leads)
    nosite = sum(1 for x in leads if not pipeline.to_ghl(x)["Website"])
    log.info(
        "%d leads (%d without a listed website) from %d rows -> %s",
        len(leads),
        nosite,
        len(rows),
        out,
    )
    if a.qualify:
        _qualify(leads, today, out, a.data_dir, a.record_delivery)
    print(out)


def _qualify(leads, today, out, data_dir, destination) -> None:
    from . import ledger as ledger_mod
    from . import qualify, render
    from .net import dns_status

    if not render.available():
        raise SystemExit("--qualify needs node + Playwright for rendered inspection")
    led = ledger_mod.Ledger(os.path.join(data_dir, "ledger.jsonl"))
    results = qualify.qualify_all(leads, today, dns_status, render.render_sites, led)
    base = out[: -len(".csv")]
    passed = [x for x in leads if x.extra["QS Gate"] == "PASS"]
    held = [x for x in leads if x.extra["QS Gate"] != "PASS"]
    pipeline.write_csv(base + "_qs_pass.csv", passed)
    pipeline.write_csv(base + "_qs_hold.csv", held)
    qualify.write_evidence(base + "_qs_evidence.jsonl", leads, results)
    log.info(
        "QS %s: %d pass, %d hold; classes %s",
        qualify.VERSION,
        len(passed),
        len(held),
        dict(collections.Counter(r.website_class for r in results)),
    )
    if destination and passed:
        added = led.record(passed, passed[0].batch, destination)
        log.info("recorded %d delivered leads in the ledger", added)


if __name__ == "__main__":
    main()
