"""Growth signals from public government open data (Socrata SODA API).

* Building permits pulled by a contractor in the last 12 months (busy and
  growing), from city/county permit datasets that publish contractor names
  and phone numbers.
* First-time contractor registrations (new businesses).
* Active licence records, used to fill in the owner/principal name.

All sources are free and need no key (set SOCRATA_APP_TOKEN for higher rate
limits). Add a market by adding a ``Source`` entry.
"""

import datetime as dt
import logging
import math
import os
import re
from dataclasses import dataclass, field

import requests

from . import config
from .lead import Lead, classify, name_key, phone_digits
from .net import session

log = logging.getLogger("leadgen")
GROWTH_MONTHS = int(os.getenv("LEADGEN_GROWTH_MONTHS", "12"))


@dataclass
class Source:
    key: str
    label: str
    state: str
    kind: str  # "permits" | "new_license" | "license"
    url: str  # https://<domain>/resource/<id>.json
    name: str
    phone: str
    date: str
    city: str = ""
    zip: str = ""
    owner: str = ""
    desc: str = ""  # free text used to match the requested trade
    where: str = ""
    date_is_text: bool = False  # MM/DD/YYYY strings


SOURCES = [
    Source(
        "austin", "City of Austin permits", "TX", "permits",
        "https://datahub.austintexas.gov/resource/3syk-w9eu.json",
        name="contractor_company_name", phone="contractor_phone", date="issue_date",
        city="contractor_city", zip="contractor_zip", owner="contractor_full_name",
        desc="description",
    ),
    Source(
        "mesa", "City of Mesa permits", "AZ", "permits",
        "https://citydata.mesaaz.gov/resource/dzpk-hxfb.json",
        name="contractor_name", phone="contractor_phone", date="issued_date",
        city="contractor_city", zip="contractor_zip", desc="description_of_work",
    ),
    Source(
        "orlando", "City of Orlando permits", "FL", "permits",
        "https://data.cityoforlando.net/resource/ryhf-m453.json",
        name="contractor_name", phone="contractor_phone_number",
        date="issue_permit_date", desc="project_name",
        where="private_provider = 'No'",  # skip third-party inspection firms
    ),
    Source(
        "sandiego", "San Diego County permits", "CA", "permits",
        "https://data.sandiegocounty.gov/resource/4ju2-mf55.json",
        name="constractor_company_name", phone="contractor_phone", date="last_updated",
        city="contractor_city", zip="contractor_zip_code", owner="contractor_full_name",
    ),
    Source(
        "oregon", "Oregon CCB new contractor registrations", "OR", "new_license",
        "https://data.oregon.gov/resource/g77e-6bhs.json",
        name="full_name", phone="phone_number", date="orig_regis_date",
        city="city", zip="zip_code", desc="endorsement_text", date_is_text=True,
    ),
    Source(
        "washington", "Washington L&I contractor licences", "WA", "license",
        "https://data.wa.gov/resource/m8qx-ubtq.json",
        name="businessname", phone="phonenumber", date="licenseeffectivedate",
        owner="primaryprincipalname", where="contractorlicensestatus = 'ACTIVE'",
    ),
]  # fmt: skip

# Industry words that should not narrow permit descriptions.
_GENERIC = {"contract", "construct", "general", "build", "builder", "company"}


@dataclass
class Record:
    name: str
    phone: str
    state: str
    source: Source
    permits: int = 0
    last: str = ""  # ISO date
    city: str = ""
    zip: str = ""
    owner: str = ""
    extra: dict = field(default_factory=dict)


def _get(url: str, params: dict) -> list[dict]:
    headers = {}
    if os.getenv("SOCRATA_APP_TOKEN"):
        headers["X-App-Token"] = os.environ["SOCRATA_APP_TOKEN"]
    for attempt in range(4):
        try:
            r = session().get(url, params=params, headers=headers, timeout=90)
            if r.status_code == 200:
                return r.json()
            log.warning("%s -> HTTP %s %s", url, r.status_code, r.text[:200])
        except (requests.RequestException, ValueError) as e:
            log.warning("%s failed: %s", url, type(e).__name__)
    return []


def _trade_filter(src: Source, stems: list[str]) -> str:
    stems = [s for s in stems if s not in _GENERIC]
    if not stems:
        return ""
    cols = [c for c in (src.desc, src.name) if c]
    ors = [f"upper({c}) like '%{s.upper()}%'" for c in cols for s in stems]
    return "(" + " OR ".join(ors) + ")"


def _clean_owner(raw: str) -> str:
    """'MAYER, ZACHARY JOHN' -> 'Zachary Mayer'; 'JESSE GOMEZ' -> 'Jesse Gomez'."""
    raw = re.sub(r"\s+", " ", (raw or "").strip())
    if not raw or any(w in raw.upper() for w in ("LLC", "INC", "CORP", " CO")):
        return ""
    if "," in raw:
        last, first = [x.strip() for x in raw.split(",", 1)]
        raw = f"{first.split(' ')[0]} {last}"
    return raw.title()


def _iso(value: str, text: bool) -> str:
    if not value:
        return ""
    if text:
        try:
            return dt.datetime.strptime(value.strip(), "%m/%d/%Y").date().isoformat()
        except ValueError:
            return ""
    return value[:10]


def fetch_source(src: Source, stems: list[str], today: dt.date) -> list[Record]:
    cutoff = (today - dt.timedelta(days=round(GROWTH_MONTHS * 30.44))).isoformat()
    trade = _trade_filter(src, stems)
    if src.kind == "permits":
        where = [f"{src.date} > '{cutoff}'", f"{src.name} IS NOT NULL"]
        where += [w for w in (src.where, trade) if w]
        sel = [f"{src.name} as name", f"{src.phone} as phone", "count(*) as n",
               f"max({src.date}) as last"]  # fmt: skip
        sel += [f"max({c}) as {a}" for c, a in
                ((src.city, "city"), (src.zip, "zip"), (src.owner, "owner")) if c]  # fmt: skip
        rows = _get(
            src.url,
            {"$select": ", ".join(sel), "$where": " AND ".join(where),
             "$group": f"{src.name}, {src.phone}", "$limit": 50000},
        )  # fmt: skip
    else:  # new_license: first registration inside the window
        years = {str(today.year), str(today.year - 1), str(today.year - 2)}
        where = ["(" + " OR ".join(f"{src.date} like '%/{y}'" for y in years) + ")"]
        where += [w for w in (src.where, trade) if w]
        cols = [
            c for c in (src.name, src.phone, src.date, src.city, src.zip, src.desc) if c
        ]
        rows = _get(src.url, {"$select": ", ".join(cols), "$where": " AND ".join(where),
                              "$limit": 50000})  # fmt: skip
        rows = [
            {"name": r.get(src.name), "phone": r.get(src.phone), "n": 0,
             "last": r.get(src.date), "city": r.get(src.city), "zip": r.get(src.zip),
             "desc": r.get(src.desc)}
            for r in rows
        ]  # fmt: skip
    words = [s for s in stems if s not in _GENERIC]
    out = []
    for r in rows:
        if (
            words and src.kind != "permits"
        ):  # whole-word check ("roof", not "waterproofing")
            text = f"{r.get('name') or ''} {r.get('desc') or ''}"
            if not any(re.search(rf"\b{w}", text, re.I) for w in words):
                continue
        last = _iso(r.get("last") or "", src.date_is_text)
        if src.kind == "new_license" and last < cutoff:
            continue
        out.append(
            Record(
                name=(r.get("name") or "").strip(),
                phone=phone_digits(r.get("phone") or ""),
                # The contractor's own state (out-of-state firms pull permits too).
                state=config.state_from_zip(r.get("zip") or "") or src.state,
                source=src,
                permits=int(r.get("n") or 0),
                last=last,
                city=(r.get("city") or "").strip().title(),
                zip=(r.get("zip") or "")[:5],
                owner=_clean_owner(r.get("owner") or ""),
                extra={"desc": r.get("desc") or ""},
            )
        )
    log.info("%s: %d contractor records", src.label, len(out))
    return out


def merge(records: list[Record]) -> list[Record]:
    """One record per business (same phone, or same name in the same state)."""
    by_key: dict[str, Record] = {}
    for r in records:
        if not r.name:
            continue
        key = f"p:{r.phone}" if r.phone else f"n:{name_key(r.name)}|{r.state}"
        cur = by_key.get(key)
        if cur is None:
            by_key[key] = r
        else:
            cur.permits += r.permits
            cur.last = max(cur.last, r.last)
            cur.owner = cur.owner or r.owner
    return list(by_key.values())


def growth_points(permits: int, new_business: bool) -> int:
    return min(15, round(4 * math.log2(1 + permits))) + (8 if new_business else 0)


def apply(
    leads: list[Lead],
    states: set[str] | None,
    stems: list[str],
    category: str,
    today: dt.date,
    add_new: bool = True,
) -> list[Lead]:
    """Attach growth signals to ``leads``; return extra leads found only in
    government data (phone required)."""
    srcs = [s for s in SOURCES if states is None or s.state in states]
    if not srcs:
        log.info("no growth sources cover this region")
        return []
    by_phone = {x.phone: x for x in leads}
    by_name = {f"{name_key(x.name)}|{x.state}": x for x in leads}
    records = []
    for src in srcs:
        if src.kind == "license":
            continue  # used for owner enrichment below
        records += fetch_source(src, stems, today)
    new = []
    for rec in merge(records):
        lead = by_phone.get(rec.phone) or by_name.get(
            f"{name_key(rec.name)}|{rec.state}"
        )
        if lead is None:
            if not (add_new and rec.phone) or rec.phone[:3] in config.CANADA_AREA_CODES:
                continue
            if config.CHAINS.search(rec.name):
                continue
            lead = Lead(
                name=rec.name.title() if rec.name.isupper() else rec.name,
                phone=rec.phone,
                category=classify(rec.name) or category,
                source=rec.source.label,
                source_id=f"{rec.source.key}:{rec.phone}",
                city=rec.city,
                zip=rec.zip,
                state=rec.state,
            )
            by_phone[rec.phone] = lead
            new.append(lead)
        _attach(lead, rec)
    _enrich_owners(leads + new, [s for s in srcs if s.kind == "license"])
    log.info("growth: %d new leads from government data", len(new))
    return new


def _attach(lead: Lead, rec: Record) -> None:
    src = rec.source
    if src.kind == "permits":
        lead.permits += rec.permits
        note = f"{rec.permits} permits in last {GROWTH_MONTHS} months ({src.label}, latest {rec.last})"
    else:
        lead.new_business = True
        note = f"first registered {rec.last} ({src.label})"
    lead.growth = "; ".join(x for x in (lead.growth, note) if x)
    lead.evidence.append(note)
    lead.last_activity = max(lead.last_activity, rec.last)
    lead.owner = lead.owner or rec.owner
    lead.add_source(src.url.replace("/resource/", "/d/").removesuffix(".json"))


def _enrich_owners(leads: list[Lead], licence_srcs: list[Source]) -> None:
    """Fill the owner from active licence records, matched by phone."""
    for src in licence_srcs:
        todo = [x for x in leads if x.state == src.state and not x.owner and x.phone]
        for i in range(0, len(todo), 100):
            chunk = todo[i : i + 100]
            phones = ",".join(f"'{x.phone}'" for x in chunk)
            rows = _get(
                src.url,
                {"$select": f"{src.phone} as phone, {src.owner} as owner",
                 "$where": f"{src.phone} in ({phones})" + (f" AND {src.where}" if src.where else ""),
                 "$limit": 1000},
            )  # fmt: skip
            owners = {phone_digits(r.get("phone") or ""): r.get("owner") for r in rows}
            for x in chunk:
                owner = _clean_owner(owners.get(x.phone) or "")
                if owner:
                    x.owner = owner
                    x.evidence.append(f"owner listed on {src.label}")
                    x.add_source(
                        src.url.replace("/resource/", "/d/").removesuffix(".json")
                    )
