"""Candidate discovery: OpenStreetMap (free, ODbL) and Google Places (optional)."""

import datetime as dt
import json
import logging
import os
import re
import time

import requests

from . import config
from .lead import Lead, classify, off_target, phone_digits
from .net import session

log = logging.getLogger("leadgen")

_NAME_RX = (
    "roof|construct|exterior|remodel|siding|builder|contracting|"
    "home improvement|renovat|gutter"
)
_OSM_BODY = (
    # Trade-tagged contractors, plus untagged businesses whose name says what
    # they do. Phone numbers are required downstream.
    'nw[craft~"^(roofer|builder|carpenter|gutters|window_construction|insulation)$"];'
    'nw[office~"^(construction_company|contractor)$"];'
    f'nw[phone][name~"{_NAME_RX}",i];nw["contact:phone"][name~"{_NAME_RX}",i];'
)
_BAD_OFFICE = {"association", "architect", "government", "estate_agent", "ngo"}


def _overpass(bbox: tuple, body: str = _OSM_BODY, depth: int = 0) -> list[dict] | None:
    """Query one bbox. Returns None if every endpoint failed. Tiles that time
    out are split into quarters (one level) to stay within server limits."""
    s, w, n, e = bbox
    q = f"[out:json][timeout:120][bbox:{s},{w},{n},{e}];({body});out tags center meta;"
    for attempt in range(3):  # public endpoints are busy; retry politely
        for url in config.OVERPASS_URLS:
            try:
                r = session().post(url, data={"data": q}, timeout=180)
                if r.status_code == 200:
                    j = r.json()
                    if "timed out" in j.get("remark", "") and depth == 0:
                        break
                    return j.get("elements", [])
                log.warning("overpass %s -> HTTP %s", url, r.status_code)
            except (requests.RequestException, ValueError) as e:
                log.warning("overpass %s failed: %s", url, type(e).__name__)
        else:
            time.sleep(20 * (attempt + 1))
            continue
        break  # timed out: split
    if depth == 0:
        ms, mw = (s + n) / 2, (w + e) / 2
        parts = [
            _overpass(b, body, 1)
            for b in ((s, w, ms, mw), (s, mw, ms, e), (ms, w, n, mw), (ms, mw, n, e))
        ]
        if all(p is None for p in parts):
            return None
        return [el for p in parts if p for el in p]
    return None


def _state_of(t: dict, phone: str) -> str:
    """US state code for an OSM element, '' if unknown, 'XX' if not US."""
    st = t.get("addr:state", "").strip()
    if st:
        st = (
            st.upper()
            if st.upper() in config.US_STATES
            else config.STATE_BY_NAME.get(st.lower(), "XX")
        )
        return st
    country = t.get("addr:country", "").upper()
    if country and country != "US":
        return "XX"
    if phone[:3] in config.CANADA_AREA_CODES:
        return "XX"
    return config.state_from_zip(t.get("addr:postcode", ""))


def _osm_elements(data_dir: str) -> list[dict]:
    if config.REGION != "US":
        return _overpass(config.MI_BBOX) or []
    path = os.path.join(data_dir, "osm_us_cache.json")
    if os.path.exists(path):
        age = (time.time() - os.path.getmtime(path)) / 86400
        if age < config.OSM_CACHE_DAYS:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
    elements, failed = [], 0
    tiles = config.us_tiles()
    for k, tile in enumerate(tiles, 1):
        got = _overpass(tile)
        if got is None:
            failed += 1
        else:
            elements.extend(got)
        log.info("OSM tile %d/%d: %d elements so far", k, len(tiles), len(elements))
        time.sleep(1)  # be gentle with the public Overpass service
    if failed:
        log.error("%d OSM tiles failed; nationwide results incomplete", failed)
    else:
        os.makedirs(data_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(elements, f)
    return elements


def osm_candidates(data_dir: str = config.DATA_DIR) -> list[Lead]:
    """Contractors in the configured region from OpenStreetMap with a phone."""
    seen: set[str] = set()
    leads = []
    for el in _osm_elements(data_dir):
        oid = f"osm:{el['type']}/{el['id']}"
        if oid in seen:
            continue
        seen.add(oid)
        lead = _from_osm(el, oid)
        if lead:
            leads.append(lead)
    log.info("OSM: %d %s contractor candidates with phone", len(leads), config.REGION)
    return leads


def _from_osm(el: dict, oid: str) -> Lead | None:
    t = el.get("tags", {})
    name = t.get("name", "").strip()
    phone = phone_digits(
        t.get("phone") or t.get("contact:phone") or t.get("contact:mobile") or ""
    )
    if not name or not phone:
        return None
    if t.get("amenity") or (t.get("shop") and t.get("shop") != "trade"):
        return None
    if t.get("office") in _BAD_OFFICE or off_target(name):
        return None
    state = _state_of(t, phone)
    if config.REGION == "US":
        if state == "XX":
            return None
    elif state != config.REGION and not (
        not state and phone[:3] in config.MI_AREA_CODES and config.REGION == "MI"
    ):
        return None
    craft = t.get("craft", "")
    category = (
        (config.OSM_CRAFT_CATEGORY[craft] if craft in ("roofer", "gutters") else None)
        or classify(name)
        or config.OSM_CRAFT_CATEGORY.get(craft)
        or ("General Contractor" if t.get("office") == "construction_company" else None)
    )
    if not category:
        return None
    center = el.get("center") or el
    street = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
    lead = Lead(
        name=name,
        phone=phone,
        category=category,
        source="OpenStreetMap",
        source_id=oid,
        city=t.get("addr:city", ""),
        zip=(t.get("addr:postcode", "") or "")[:5],
        state=state or ("MI" if config.REGION == "MI" else ""),
        address=street,
        email=t.get("email") or t.get("contact:email") or "",
        owner=t.get("owner", ""),
        listed_website=t.get("website")
        or t.get("contact:website")
        or t.get("url")
        or "",
        lat=center.get("lat"),
        lon=center.get("lon"),
    )
    lead.add_source(f"https://www.openstreetmap.org/{oid[4:]}")
    for k in ("facebook", "instagram", "linkedin", "twitter", "youtube"):
        v = t.get(f"contact:{k}") or t.get(k)
        if v and v.startswith("http"):
            lead.add_social(v)
    if t.get("opening_hours"):
        lead.evidence.append("published opening hours")
    checked = t.get("check_date") or t.get("survey:date") or ""
    if checked:
        lead.evidence.append(f"OSM listing checked {checked}")
    edited = (el.get("timestamp") or "")[:10]
    if edited:
        lead.evidence.append(f"OSM listing last updated {edited}")
    lead.last_activity = max(checked[:10], edited)
    return lead


# ------------------------------------------------------------- Overture Maps
# Overture Maps Places (open data, CDLA-Permissive-2.0 / ODbL by source), read
# straight from the public S3 bucket with DuckDB. Optional: needs `duckdb`.
_OVERTURE_CATEGORY = {
    "roofing": "Roofing Contractor",
    "ceiling_and_roofing_repair_and_service": "Roofing Contractor",
    "siding": "Siding & Exterior Contractor",
    "gutter_service": "Siding & Exterior Contractor",
    "kitchen_remodeling": "Remodeling Contractor",
    "bathroom_remodeling": "Remodeling Contractor",
    "altering_and_remodeling_contractor": "Remodeling Contractor",
    "carpenter": "Remodeling Contractor",
    "insulation_installation": "Home Improvement Company",
    "waterproofing": "Home Improvement Company",
    "home_developer": "Residential Construction Company",
    "builder": "Residential Construction Company",
    "contractor": "General Contractor",
    "building_contractor": "General Contractor",
    "building_or_construction_service": "General Contractor",
    "construction_management": "Commercial Construction Company",
}


# Sources whose update_time is a real per-record date. Others (meta,
# BrightQuery, Overture) carry one bulk refresh date for every record, which
# says nothing about the business, so they are not used as activity evidence.
_DATED = "'Microsoft', 'Foursquare', 'Birdeye'"


_GENERIC_CATS = {
    "contractor",
    "building_contractor",
    "building_or_construction_service",
}


_RELEASE_CACHE = os.path.expanduser("~/.cache/leadgen/overture_release")


def _overture_release() -> str:
    """Latest Overture release; falls back to the last one seen when the
    catalogue is briefly unavailable (releases stay valid for weeks)."""
    rel = os.getenv("LEADGEN_OVERTURE_RELEASE")
    if rel:
        return rel
    for attempt in range(4):
        try:
            rel = (
                session()
                .get("https://stac.overturemaps.org/catalog.json", timeout=20)
                .json()["latest"]
            )
            os.makedirs(os.path.dirname(_RELEASE_CACHE), exist_ok=True)
            with open(_RELEASE_CACHE, "w", encoding="utf-8") as f:
                f.write(rel)
            return rel
        except Exception:  # noqa: BLE001
            time.sleep(3 * (attempt + 1))
    if os.path.exists(_RELEASE_CACHE):
        with open(_RELEASE_CACHE, encoding="utf-8") as f:
            rel = f.read().strip()
        log.warning("Overture catalogue unavailable; using cached release %s", rel)
        return rel
    raise RuntimeError("Overture release catalogue unavailable and no cached release")


def _duckdb():
    import duckdb  # optional dependency

    con = duckdb.connect()
    ext = os.getenv("LEADGEN_DUCKDB_HTTPFS")  # local extension file, if needed
    con.execute(f"LOAD '{ext}'" if ext else "INSTALL httpfs; LOAD httpfs")
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    if proxy:
        con.execute(f"SET http_proxy='{proxy.split('://')[-1].rstrip('/')}'")
    ca = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("SSL_CERT_FILE")
    if ca:
        con.execute(f"SET ca_cert_file='{ca}'")
    # The bucket is public: use unsigned requests whatever AWS_* says.
    con.execute(
        "CREATE SECRET overture (TYPE s3, PROVIDER config, KEY_ID '', SECRET '', "
        "REGION 'us-west-2')"
    )
    return con


def overture_candidates(limit: int, cutoff: str) -> list[Lead]:
    """Open, unbranded US contractors with a phone, updated since ``cutoff``.
    Businesses without a listed website come first, newest updates first."""
    try:
        release = _overture_release()
        con = _duckdb()
    except Exception as e:  # noqa: BLE001 - optional source
        log.warning("Overture source unavailable: %s", e)
        return []
    cats = ",".join(f"'{c}'" for c in _OVERTURE_CATEGORY)
    region = (
        ""
        if config.REGION == "US"
        else f"AND addresses[1].region IN ('{config.REGION}', 'US-{config.REGION}')"
    )
    path = f"s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
    sql = f"""
        SELECT id, names.primary, taxonomy.primary, phones, websites, socials, emails,
               addresses[1].freeform, addresses[1].locality, addresses[1].postcode,
               addresses[1].region, bbox.ymin, bbox.xmin,
               list_max([x.update_time FOR x IN sources IF x.dataset IN ({_DATED})])
                   AS updated,
               list_distinct([x.dataset FOR x IN sources
                   IF x.dataset IN ({_DATED}) AND x.update_time >= '{cutoff}'])
                   AS datasets
        FROM read_parquet('{path}')
        WHERE bbox.xmin BETWEEN -180 AND -65 AND bbox.ymin BETWEEN 17 AND 72
          AND addresses[1].country = 'US' {region}
          AND taxonomy.primary IN ({cats})
          AND len(phones) > 0
          AND coalesce(operating_status, 'open') = 'open'
          AND brand.wikidata IS NULL
          AND confidence >= 0.5
          AND list_max([x.update_time FOR x IN sources IF x.dataset IN ({_DATED})])
              >= '{cutoff}'
        ORDER BY coalesce(len(websites), 0) = 0 DESC, hash(id)
        {f"LIMIT {int(limit)}" if limit else ""}
    """
    try:
        rows = con.execute(sql).fetchall()
    except Exception as e:  # noqa: BLE001 - optional source
        log.warning("Overture query failed: %s", e)
        return []
    leads = [lead for row in rows if (lead := _from_overture(row, release))]
    log.info("Overture %s: %d candidates (%d rows)", release, len(leads), len(rows))
    return leads


def _from_overture(row: tuple, release: str) -> Lead | None:
    (pid, name, cat, phones, websites, socials, emails, street, city, zip_,
     region, lat, lon, updated, datasets) = row  # fmt: skip
    name = (name or "").strip()
    phone = next((d for d in (phone_digits(p) for p in phones or []) if d), "")
    if not name or not phone or phone[:3] in config.CANADA_AREA_CODES:
        return None
    if off_target(name) or config.CHAINS.search(name):
        return None
    if cat in _GENERIC_CATS and not (classify(name) or config.CORE_TRADE.search(name)):
        return None  # catch-all category: the name must show a target trade
    state = (region or "").upper().removeprefix("US-")
    if state not in config.US_STATES:
        state = config.state_from_zip(zip_ or "")
    if not state:
        return None
    lead = Lead(
        name=name,
        phone=phone,
        category=classify(name) or _OVERTURE_CATEGORY.get(cat, "General Contractor"),
        source="Overture Maps",
        source_id=f"overture:{pid}",
        city=city or "",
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
    lead.evidence.append(
        f"listing updated {updated} in {'/'.join(datasets or [])} data "
        f"(Overture Maps {release})"
    )
    lead.last_activity = updated
    return lead


# ---------------------------------------------------------------- Google Places
_FIELDS = (
    ",".join(
        "places." + f
        for f in (
            "id displayName formattedAddress addressComponents nationalPhoneNumber "
            "websiteUri rating userRatingCount googleMapsUri businessStatus "
            "primaryTypeDisplayName location"
        ).split()
    )
    + ",nextPageToken"
)
_QUERY_CATEGORY = {
    "roofing contractor": "Roofing Contractor",
    "general contractor": "General Contractor",
    "home builder": "Residential Construction Company",
    "commercial construction company": "Commercial Construction Company",
    "remodeling contractor": "Remodeling Contractor",
    "siding contractor": "Siding & Exterior Contractor",
    "home improvement contractor": "Home Improvement Company",
}


def google_candidates(state: dict) -> list[Lead]:
    """Google Places Text Search (New). Needs GOOGLE_MAPS_API_KEY; else no-op.

    Walks a persistent (query, city) cursor so each day covers new ground and
    stops after ``config.GOOGLE_MAX_CALLS`` billable requests.
    """
    key = os.getenv("GOOGLE_MAPS_API_KEY")
    if not key:
        log.info("Google Places disabled (GOOGLE_MAPS_API_KEY not set)")
        return []
    cities = (
        config.US_CITIES
        if config.REGION == "US"
        else [f"{c}, {config.REGION}" for c in config.MI_CITIES]
    )
    combos = [(q, c) for c in cities for q in config.GOOGLE_QUERIES]
    cursor = int(state.get("google_cursor", 0))
    calls, leads, seen = 0, [], set()
    for _ in range(len(combos)):
        if calls >= config.GOOGLE_MAX_CALLS:
            break
        query, city = combos[cursor % len(combos)]
        cursor += 1
        token = None
        for _page in range(3):
            body = {"textQuery": f"{query} in {city}", "pageSize": 20}
            if token:
                body["pageToken"] = token
            try:
                r = session().post(
                    "https://places.googleapis.com/v1/places:searchText",
                    json=body,
                    headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": _FIELDS},
                    timeout=20,
                )
            except requests.RequestException as e:
                log.warning("Places request failed: %s", e)
                break
            calls += 1
            if r.status_code != 200:
                log.error("Places HTTP %s: %s", r.status_code, r.text[:300])
                state["google_cursor"] = cursor % len(combos)
                return leads
            j = r.json()
            for p in j.get("places", []):
                lead = _from_place(p, query)
                if lead and lead.source_id not in seen:
                    seen.add(lead.source_id)
                    leads.append(lead)
            token = j.get("nextPageToken")
            if not token or calls >= config.GOOGLE_MAX_CALLS:
                break
    state["google_cursor"] = cursor % len(combos)
    log.info("Google Places: %d candidates from %d requests", len(leads), calls)
    return leads


def _from_place(p: dict, query: str) -> Lead | None:
    name = (p.get("displayName") or {}).get("text", "")
    phone = phone_digits(p.get("nationalPhoneNumber", ""))
    if not name or not phone or p.get("businessStatus", "OPERATIONAL") != "OPERATIONAL":
        return None
    if off_target(name):
        return None
    comp = {}
    for c in p.get("addressComponents", []):
        for t in c.get("types", []):
            comp.setdefault(t, c.get("shortText", ""))
    state = comp.get("administrative_area_level_1", "")
    if config.REGION == "US":
        if state not in config.US_STATES:
            return None
    elif state != config.REGION:
        return None
    if (p.get("userRatingCount") or 0) >= config.MAX_REVIEWS:
        return None  # established enough that a website pitch is unlikely
    category = classify(name) or _QUERY_CATEGORY[query]
    lead = Lead(
        name=name,
        phone=phone,
        category=category,
        source="Google Places",
        source_id=f"gplace:{p['id']}",
        city=comp.get("locality") or comp.get("sublocality") or "",
        zip=comp.get("postal_code", ""),
        state=state,
        address=re.sub(r",\s*USA$", "", p.get("formattedAddress", "")),
        listed_website=p.get("websiteUri", ""),
        gbp_url=p.get("googleMapsUri", ""),
        rating=p.get("rating"),
        reviews=p.get("userRatingCount"),
        business_status=p.get("businessStatus", ""),
        lat=(p.get("location") or {}).get("latitude"),
        lon=(p.get("location") or {}).get("longitude"),
    )
    lead.add_source(lead.gbp_url)
    if lead.reviews:
        lead.evidence.append(f"{lead.rating} stars from {lead.reviews} Google reviews")
    lead.last_activity = dt.date.today().isoformat()
    lead.evidence.append("Google Business Profile marked operational")
    return lead
