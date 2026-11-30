"""Candidate discovery: OpenStreetMap (free, ODbL) and Google Places (optional)."""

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
_OSM_QUERIES = [
    # Trade-tagged contractors.
    'nw[craft~"^(roofer|builder|carpenter|gutters|window_construction|insulation)$"];'
    'nw[office~"^(construction_company|contractor)$"];',
    # Untagged businesses whose name says what they do (phone required).
    f'nw[phone][name~"{_NAME_RX}",i];nw["contact:phone"][name~"{_NAME_RX}",i];',
]
_BAD_OFFICE = {"association", "architect", "government", "estate_agent", "ngo"}


def _overpass(body: str) -> list[dict]:
    s, w, n, e = config.MI_BBOX
    q = f"[out:json][timeout:120][bbox:{s},{w},{n},{e}];({body});out tags center;"
    for attempt in range(3):  # public endpoints are busy; retry politely
        for url in config.OVERPASS_URLS:
            try:
                r = session().post(url, data={"data": q}, timeout=180)
                if r.status_code == 200:
                    return r.json().get("elements", [])
                log.warning("overpass %s -> HTTP %s", url, r.status_code)
            except (requests.RequestException, ValueError) as e:
                log.warning("overpass %s failed: %s", url, type(e).__name__)
        time.sleep(30 * (attempt + 1))
    log.error("overpass query failed on all endpoints; OSM results incomplete")
    return []


def _in_michigan(state: str, postcode: str, phone: str) -> bool:
    state = state.strip().lower()
    if state:
        return state in ("mi", "michigan")
    if postcode:
        return postcode.strip()[:2] in ("48", "49")
    return phone[:3] in config.MI_AREA_CODES


def osm_candidates() -> list[Lead]:
    """Michigan contractors from OpenStreetMap that have a phone number."""
    seen: set[str] = set()
    leads = []
    for body in _OSM_QUERIES:
        for el in _overpass(body):
            oid = f"osm:{el['type']}/{el['id']}"
            if oid in seen:
                continue
            seen.add(oid)
            lead = _from_osm(el, oid)
            if lead:
                leads.append(lead)
    log.info("OSM: %d Michigan contractor candidates with phone", len(leads))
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
    if not _in_michigan(t.get("addr:state", ""), t.get("addr:postcode", ""), phone):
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
    if t.get("check_date") or t.get("survey:date"):
        lead.evidence.append(
            f"OSM listing checked {t.get('check_date') or t.get('survey:date')}"
        )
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
    combos = [(q, c) for c in config.MI_CITIES for q in config.GOOGLE_QUERIES]
    cursor = int(state.get("google_cursor", 0))
    calls, leads, seen = 0, [], set()
    for _ in range(len(combos)):
        if calls >= config.GOOGLE_MAX_CALLS:
            break
        query, city = combos[cursor % len(combos)]
        cursor += 1
        token = None
        for _page in range(3):
            body = {"textQuery": f"{query} in {city}, MI", "pageSize": 20}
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
    if comp.get("administrative_area_level_1", "MI") != "MI":
        return None
    category = classify(name) or _QUERY_CATEGORY[query]
    lead = Lead(
        name=name,
        phone=phone,
        category=category,
        source="Google Places",
        source_id=f"gplace:{p['id']}",
        city=comp.get("locality") or comp.get("sublocality") or "",
        zip=comp.get("postal_code", ""),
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
    lead.evidence.append("Google Business Profile marked operational")
    return lead
