"""R1 validation cohort (SAE-001, approved 2026-12-13): reproducible pull.

Relaxed activity rule: MI+OH home-improvement listings with NO dated update in
the 24 months before CUTOFF, plus an email; live website check; MX prefilter;
seeded stratified sample (300 no-site + 200 failing-site). Writes a local CSV
only. Nothing is uploaded or sent.

    python -m leadgen.cohorts.r1_cohort OUT_DIR [--release 2026-11-18.0]
"""

import argparse
import collections
import datetime as dt
import json
import os
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor

from leadgen import export, pipeline, sources, verify

SEED = 20261213  # random.seed for the stratified sample
CORE_CATEGORIES = [
    "roofing", "ceiling_and_roofing_repair_and_service", "siding", "gutter_service",
    "kitchen_remodeling", "bathroom_remodeling", "altering_and_remodeling_contractor",
    "contractor", "building_contractor", "building_or_construction_service", "carpenter",
    "home_developer", "waterproofing", "insulation_installation", "construction_management",
    "foundation_repair",
]  # fmt: skip

ap = argparse.ArgumentParser()
ap.add_argument("out_dir")
ap.add_argument(
    "--release", default="2026-11-18.0"
)  # Overture release used on 2026-12-13
ap.add_argument("--cutoff", default="2024-12-13")  # 24 months before 2026-12-13
args = ap.parse_args()
S = args.out_dir
os.makedirs(S, exist_ok=True)
core = CORE_CATEGORIES
release = args.release
con = sources._duckdb()
rows = export.fetch(
    con, release, core, "AND addresses[1].region IN ('MI','US-MI','OH','US-OH')", ""
)
leads, seen = [], set()
cut = args.cutoff
for r in rows:
    lead = export.to_lead(r, release)
    if not lead or lead.phone in seen or not lead.email:
        continue
    if lead.last_activity >= cut:  # dated within 24 months = Tier A/B, not R1
        continue
    seen.add(lead.phone)
    leads.append(lead)
print(
    "relaxed-rule rows with email:",
    len(leads),
    "| with listed site:",
    sum(1 for ld in leads if ld.listed_website),
)


def chk(ld):
    if ld.listed_website:
        export._safe_check(ld)
    else:
        ld.website_status = verify.NO_SITE_UNCHECKED
    return ld


with ThreadPoolExecutor(16) as p:
    leads = list(p.map(chk, leads))
gap = {
    verify.NO_SITE_UNCHECKED,
    verify.UNCONFIRMED,
    verify.NO_WEBSITE,
    verify.SOCIAL_ONLY,
    verify.BROKEN,
    verify.PARKED,
    verify.FREE_SUBDOMAIN,
    verify.OUTDATED,
}
q = [ld for ld in leads if ld.website_status in gap]
print("site statuses:", dict(collections.Counter(ld.website_status for ld in leads)))


def mx(d):
    for url in (
        f"https://dns.google/resolve?name={d}&type=MX",
        f"https://cloudflare-dns.com/dns-query?name={d}&type=MX",
    ):
        o = subprocess.run(
            ["curl", "-s", "-m", "10", "-H", "accept: application/dns-json", url],
            capture_output=True,
            text=True,
        ).stdout
        try:
            return any(a.get("type") == 15 for a in json.loads(o).get("Answer") or [])
        except Exception:
            continue
    return False


doms = sorted({ld.email.split("@")[-1].lower() for ld in q})
with ThreadPoolExecutor(16) as p:
    ok = dict(zip(doms, p.map(mx, doms)))
d = [ld for ld in q if ok.get(ld.email.split("@")[-1].lower())]
nosite = [
    ld
    for ld in d
    if ld.website_status
    in {
        verify.NO_SITE_UNCHECKED,
        verify.UNCONFIRMED,
        verify.NO_WEBSITE,
        verify.SOCIAL_ONLY,
    }
]
failing = [ld for ld in d if ld not in nosite]
print(
    "qualified (gap):",
    len(q),
    "| MX-deliverable:",
    len(d),
    "| no-site:",
    len(nosite),
    "| failing-site:",
    len(failing),
)
random.seed(SEED)
n_no = min(300, len(nosite))
n_fail = min(500 - n_no, len(failing))
n_no = min(len(nosite), 500 - n_fail)
cohort = random.sample(nosite, n_no) + random.sample(failing, n_fail)
today = dt.date.today().isoformat()
for ld in cohort:
    ld.discovered = today
    ld.industry = "home improvement"
    ld.batch = "r1-cohort-2026-12 | MI;OH | " + today
    ld.evidence.append("R1 relaxed rule: no dated listing update within 24 months")
    ld.score = pipeline.score(ld)
    ld.opener = pipeline.opener(ld)
pipeline.write_csv(f"{S}/r1_cohort_local_{today}.csv", cohort)
print(
    "cohort:",
    len(cohort),
    "(no-site",
    n_no,
    "/ failing",
    n_fail,
    ")",
    dict(collections.Counter(ld.state for ld in cohort)),
)
