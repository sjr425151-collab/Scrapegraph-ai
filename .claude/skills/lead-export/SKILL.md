---
name: lead-export
description: Build a full sales-lead CSV for any industry in a US region (state, city or nationwide). Use whenever the user names an industry (e.g. "dentists", "roofing", "med spas") and optionally an area ("Texas", "Austin, TX", "nationwide") and wants leads.
---

# Lead export for an industry and region

The user's standing preferences for these requests:

- **Full list.** Return every qualifying lead. No cap, no sampling.
- **No website audits.** Don't check sites unless the user asks.
- **Every lead has a dialable US phone number.** Fictional 555 numbers and
  Canadian area codes are rejected automatically.
- **Recent activity and review cap, loosened step by step.** Start strict
  and loosen only as far as needed to reach about 100 leads. Never jump
  straight to "no rules". The export does this automatically:

  | Step | Activity window (dated listing update) | Review cap (when known) |
  |---|---|---|
  | 1 | 24 months | under 100 |
  | 2 | 24 months | under 300 |
  | 3 | 36 months | under 500 |
  | 4 | 60 months | under 500 |
  | 5 | any | under 500 |

  "Activity" means Microsoft, Foursquare or Birdeye data in Overture.
- **Independent businesses only.** Branded chains and SEO "trade + city"
  listings are excluded automatically.
- **Never fabricate data, and never contact prospects.**

## 1. Environment (once per session)

**Fast path:** the user's cloud environment ("chris-pribyl") has a setup
script. It pre-installs requests, beautifulsoup4, duckdb and pytest into the
system `python3`, saves the DuckDB S3 extension to
`/opt/leadgen/httpfs.duckdb_extension`, and sets `LEADGEN_DUCKDB_HTTPFS` to
that file. If `python3 -c "import duckdb"` works and that file exists, skip
the rest of this section and use `python3` instead of
`/tmp/leadvenv/bin/python` below.

Otherwise:

```bash
python3 -m venv /tmp/leadvenv && /tmp/leadvenv/bin/pip install -q requests beautifulsoup4 duckdb
```

The network must reach these hosts:

- `overturemaps-us-west-2.s3.us-west-2.amazonaws.com`
- `stac.overturemaps.org`
- `nominatim.openstreetmap.org` (only for city regions)

If DuckDB cannot `INSTALL httpfs` (a sandbox that blocks plain HTTP), fetch
the extension over HTTPS and point the engine at it:

```bash
V=$(/tmp/leadvenv/bin/python -c "import duckdb;print(duckdb.__version__)")
curl -sSo /tmp/httpfs.gz "https://extensions.duckdb.org/v$V/linux_amd64/httpfs.duckdb_extension.gz"
gunzip -f /tmp/httpfs.gz && mv /tmp/httpfs /tmp/httpfs.duckdb_extension
export LEADGEN_DUCKDB_HTTPFS=/tmp/httpfs.duckdb_extension
```

## 2. Check which categories the industry maps to

```bash
/tmp/leadvenv/bin/python -m leadgen.export --list-categories "<industry>"
```

Read the list. If it includes the wrong business types or misses obvious
ones, choose them explicitly with `--categories cat_a,cat_b`.

**Niches without their own category** (e.g. basement finishing, gutter
guards):

- **Categories:** search the broad trade categories with
  `--categories contractor,altering_and_remodeling_contractor,...`.
- **Name filter:** add `--name-filter "basement"` so only businesses named
  for the niche are kept.
- **Neighbouring services:** add `--name-exclude "waterproof|repair|..."` to
  drop adjacent services the user didn't ask for, and tell them how many were
  dropped.

Automatic exclusions on every export:

- businesses listed at 3 or more locations (multi-location firms);
- branded networks in `config.CHAINS`.

## 3. Run the export

```bash
/tmp/leadvenv/bin/python -m leadgen.export --industry "<industry>" \
  --region "<US | TX | Texas | Austin, TX>" --out-dir leadgen_output
```

- **Region:** nationwide is `US`. Several states take a `;` list (`"MI;OH"`).
  A city searches `--radius` miles around it (default 25).
- **Loosening:** don't loosen by hand. The ladder runs automatically and
  stops at the first step with at least `--min-leads` leads (default 100;
  raise it if the user wants a bigger list).
  - **Fixed limits:** if the user gives their own (for example "any
    activity" or "max reviews 100"), pass `--recent-months` and/or
    `--max-reviews`, which turns the ladder off.
  - **Report back:** the log line `rules used: ... (step N of 5; leads per
    step tried: [...])`. Tell the user which step was used and how many leads
    each step gave, so they can ask for a stricter cut.
- **Option words to flags** (`--keep-sites` runs the site check first, so the
  ladder counts only the kept leads):

  | User says | Flags |
  |---|---|
  | "no website" | `--no-website-only` |
  | "no website, site check" or "bad or no websites" | `--keep-sites none,broken,parked,outdated` |
  | "no website, broken site" | `--keep-sites none,broken` |
  | "site check" (grade everything) | `--check-sites` |

  Exclude "not checkable" sites unless the user asks for them: they are not
  evidence of a problem.
- **Tier B (live sites with weaknesses):** add `--tier-b` (optionally
  `--tiers A,B,B-candidate`). It adds these columns: tier, https_ok,
  viewport_ok, overflow_px (headless 412 px probe, `leadgen/mobile_probe.js`),
  tel_link, form_present, copyright_year, cms_version, psi_mobile_score
  (needs `PSI_API_KEY`) and screened_on. Without PSI, one-signal sites are
  `B-candidate`.
- **Verdicts are conservative.** A site is "broken" only when:
  - its domain no longer resolves or has no web address;
  - its homepage returns 404/410;
  - it shows a hosting error page.

  These are only "not checkable": connection failures behind a proxy,
  5xx/Cloudflare errors, empty or script-only pages, and 202 responses.
- **Before sending, independently re-check each broken, parked and outdated
  claim:** DNS via a second resolver, plus a fresh request.
- **Rows:** each row says "No website listed (not checked)" or "Website listed
  (not checked)". No-website rows rank first.
- **Growth:** when the user asks for "growth" (small or growing companies),
  add `--growth`. It is free public government data (`leadgen/growth.py`):
  - **Permits:** contractors' permits in the last 12 months, counting only
    permits for the requested trade. Covers Austin TX, Mesa AZ, Orlando FL
    and San Diego County CA.
  - **New businesses:** first-time contractor registrations. Covers Oregon.
  - **Owner names:** from active licences. Covers Washington.

  What it changes in the output:
  - matched leads get "Permits (12 mo)", "Growth Signal", an owner name
    where available, and a score boost;
  - contractors found only in government data become new leads, after a
    check of name-based domains for their own website.

  Outside those markets it adds nothing; say so. More markets are added as
  new `Source` entries.
- **Site quality:** when the user wants it, add `--check-sites`. It makes one
  homepage request per site (about 25 seconds per 200 sites) and grades each
  as Broken, Parked, Outdated, OK or not checkable, with notes such as slow
  load or no tap-to-call link. Add `--opportunities-only` to drop sites that
  passed.
- **Production standard (QS, `leadgen/qualify.py`):** `--qualify` runs DNS,
  own-domain discovery and a rendered desktop + mobile inspection
  (`leadgen/inspect_site.js`, needs node + Playwright). It writes
  `_qs_pass.csv`, `_qs_hold.csv` (with every failed gate) and
  `_qs_evidence.jsonl`. Any delivery to SAE or another automated outreach
  system must use QS-passing rows only, and only once the founder has
  approved the standard. Never describe a held lead's website as broken,
  outdated or absent unless its QS class says so: `website_inaccessible`,
  `inspection_failed`, `website_ownership_unverified` and
  `no_website_unconfirmed` mean "unknown", not "bad". `--record-delivery
  DEST` writes passing rows to the dedup ledger; use it only for an approved
  delivery.

## GoHighLevel

Every CSV carries the tag scheme and custom fields from `leadgen/ghl.py`. Tags
are `sl-lead`, `sl-priority-a/b/c`, `sl-site-*`, `sl-growth-*`, `sl-has-*` and
`sl-ind-<industry>`. There are also "Lead Priority" and "Lead Batch" columns.
For CRM setup questions, point the user to `leadgen/GHL_SETUP.md`. Never
change tag or field names without updating `ghl.py`, the guide and the tests
together.

## 4. Deliver

- **Send the file:** use SendUserFile with the CSV from `leadgen_output/`.
- **Summarise:**
  - the total, and how many have no listed website;
  - which ladder step was used, and the lead count at each step tried;
  - the categories used;
  - the top states or cities;
  - how many have an email.
- **Limitations to restate:**
  - websites aren't checked;
  - "recent activity" means the listing was updated recently;
  - review counts are unknown in Overture.
- **Never commit lead CSVs:** `leadgen_output/` and `leadgen_data/` are
  gitignored, and the repo is public.
