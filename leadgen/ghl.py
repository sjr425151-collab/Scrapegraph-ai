"""GoHighLevel schema for this lead engine: tags, custom fields, priorities.

The CSV export (pipeline.to_ghl) and the account setup below share this one
definition, so imported columns always map 1:1 to existing fields.

    python -m leadgen.ghl setup           # dry run: show what would be created
    python -m leadgen.ghl setup --apply   # create missing fields and tags

``--apply`` needs a sub-account Private Integration token with the scopes
locations/customFields.readonly, locations/customFields.write and
locations/tags.write, in GHL_PRIVATE_TOKEN, plus GHL_LOCATION_ID.
Nothing here ever messages a contact.
"""

import argparse
import os
import re
import sys

from . import verify
from .lead import Lead

API = "https://services.leadconnectorhq.com"
API_VERSION = os.getenv("GHL_API_VERSION", "2021-07-28")

# Score -> priority (A = call first).
PRIORITY_A = int(os.getenv("LEADGEN_PRIORITY_A", "65"))
PRIORITY_B = int(os.getenv("LEADGEN_PRIORITY_B", "55"))

# Contact custom fields, named exactly like the CSV headers.
CUSTOM_FIELDS = [
    ("Business Category", "TEXT"),
    ("Lead Priority", "TEXT"),
    ("Opportunity Score", "NUMERICAL"),
    ("Website Status", "TEXT"),
    ("Website Evidence", "LARGE_TEXT"),
    ("Google Rating", "TEXT"),
    ("Google Review Count", "NUMERICAL"),
    ("Google Business Profile", "TEXT"),
    ("Facebook", "TEXT"),
    ("Instagram", "TEXT"),
    ("LinkedIn", "TEXT"),
    ("Other Social", "TEXT"),
    ("Owner / Decision Maker", "TEXT"),
    ("Activity Evidence", "LARGE_TEXT"),
    ("Permits (12 mo)", "NUMERICAL"),
    ("Growth Signal", "LARGE_TEXT"),
    ("Sales Opener", "LARGE_TEXT"),
    ("Source URLs", "LARGE_TEXT"),
    ("Discovery Date", "TEXT"),
    ("Lead Batch", "TEXT"),
    ("Lead ID", "TEXT"),
    ("Call Attempts", "NUMERICAL"),  # used by the call-outcome workflow
]

# Tags: (name, description, colour). Imported tags are applied by the CSV;
# outcome tags are applied by reps and drive the workflows.
TAGS = [
    ("sl-lead", "Imported by the Spotlight lead engine", "#2563EB"),
    ("sl-priority-a", f"Score {PRIORITY_A}+: call first", "#DC2626"),
    ("sl-priority-b", f"Score {PRIORITY_B}-{PRIORITY_A - 1}", "#F59E0B"),
    ("sl-priority-c", f"Score under {PRIORITY_B}", "#6B7280"),
    ("sl-site-none", "No website found or listed", "#7C3AED"),
    ("sl-site-social-only", "Only a social profile, no website", "#7C3AED"),
    ("sl-site-broken", "Website down, 404/5xx or domain lapsed", "#B91C1C"),
    ("sl-site-parked", "Parked or placeholder website", "#B91C1C"),
    ("sl-site-outdated", "Not mobile-friendly / invalid SSL / stale", "#EA580C"),
    ("sl-site-free-builder", "Only a free builder subdomain", "#EA580C"),
    ("sl-site-ok", "Website passed the light check", "#16A34A"),
    ("sl-site-unchecked", "Website listed but not checked", "#6B7280"),
    ("sl-growth-permits", "Pulled building permits in the last 12 months", "#0D9488"),
    ("sl-growth-new-business", "First registered in the last 12 months", "#0D9488"),
    ("sl-has-email", "Public business email on file", "#0891B2"),
    ("sl-has-owner", "Owner / decision maker name on file", "#0891B2"),
    # Outcome tags (added by reps or workflows, never by the import).
    ("sl-called", "Rep reached the business", "#1D4ED8"),
    ("sl-no-answer", "Call attempt with no answer", "#64748B"),
    ("sl-interested", "Interested: book discovery call", "#15803D"),
    ("sl-not-interested", "Not interested", "#475569"),
    ("sl-bad-number", "Wrong or disconnected number", "#475569"),
    ("sl-unreachable", "Three attempts without contact", "#475569"),
    ("sl-dnc", "Do not contact (requested or on DNC list)", "#000000"),
]

_SITE_TAG = {
    verify.NO_WEBSITE: "sl-site-none",
    verify.UNCONFIRMED: "sl-site-none",
    verify.NO_SITE_UNCHECKED: "sl-site-none",
    verify.SOCIAL_ONLY: "sl-site-social-only",
    verify.BROKEN: "sl-site-broken",
    verify.PARKED: "sl-site-parked",
    verify.OUTDATED: "sl-site-outdated",
    verify.FREE_SUBDOMAIN: "sl-site-free-builder",
    verify.ACTIVE: "sl-site-ok",
    verify.LISTED_UNCHECKED: "sl-site-unchecked",
    verify.UNCHECKABLE: "sl-site-unchecked",
}


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def priority(score: int) -> str:
    return "A" if score >= PRIORITY_A else "B" if score >= PRIORITY_B else "C"


def tags_for(lead: Lead) -> list[str]:
    """Finite, prefixed tag set (good for smart lists and workflow triggers).
    Unbounded values (batch, city, score) live in custom fields instead."""
    tags = ["sl-lead", f"sl-priority-{priority(lead.score).lower()}"]
    tags.append(_SITE_TAG.get(lead.website_status, "sl-site-unchecked"))
    tags.append(f"sl-ind-{slug(lead.industry or lead.category)}")
    if lead.permits:
        tags.append("sl-growth-permits")
    if lead.new_business:
        tags.append("sl-growth-new-business")
    if lead.email:
        tags.append("sl-has-email")
    if lead.owner:
        tags.append("sl-has-owner")
    return tags


# ------------------------------------------------------------------ setup


def _request(method: str, path: str, token: str, **kw):
    import requests

    headers = {
        "Authorization": f"Bearer {token}",
        "Version": API_VERSION,
        "Accept": "application/json",
    }
    return requests.request(method, API + path, headers=headers, timeout=30, **kw)


def setup(apply: bool) -> int:
    token, loc = os.getenv("GHL_PRIVATE_TOKEN"), os.getenv("GHL_LOCATION_ID")
    if apply and not (token and loc):
        print("Set GHL_PRIVATE_TOKEN and GHL_LOCATION_ID to apply.", file=sys.stderr)
        return 2
    existing: set[str] = set()
    if apply:
        r = _request("GET", f"/locations/{loc}/customFields", token)
        if r.status_code != 200:
            print(f"Could not list custom fields: HTTP {r.status_code} {r.text[:300]}")
            return 1
        existing = {f.get("name", "").lower() for f in r.json().get("customFields", [])}
    for name, dtype in CUSTOM_FIELDS:
        if name.lower() in existing:
            print(f"field exists   {name}")
            continue
        if not apply:
            print(f"would create   field {name!r} ({dtype})")
            continue
        r = _request(
            "POST",
            f"/locations/{loc}/customFields",
            token,
            json={"name": name, "dataType": dtype, "model": "contact"},
        )
        ok = r.status_code in (200, 201)
        print(
            f"{'created' if ok else 'FAILED'}  field {name} {'' if ok else r.text[:200]}"
        )
    for name, desc, color in TAGS:
        if not apply:
            print(f"would create   tag {name}")
            continue
        r = _request(
            "POST",
            f"/locations/{loc}/tags",
            token,
            json={"name": name, "description": desc, "color": color},
        )
        state = (
            "created"
            if r.status_code in (200, 201)
            else ("exists " if r.status_code == 400 else f"FAILED {r.text[:200]}")
        )
        print(f"{state}  tag {name}")
    if not apply:
        print("\nDry run. Re-run with --apply to create these in GoHighLevel.")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="GoHighLevel schema for leadgen")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="create custom fields and tags")
    s.add_argument("--apply", action="store_true")
    a = p.parse_args()
    raise SystemExit(setup(a.apply))


if __name__ == "__main__":
    main()
