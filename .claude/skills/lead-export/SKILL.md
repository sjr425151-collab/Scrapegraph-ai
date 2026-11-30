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
- **Recent activity:** a dated listing update within 24 months (Microsoft,
  Foursquare or Birdeye data in Overture).
- **Fewer than 300 reviews** when a review count is known.
- **Independent businesses only.** Branded chains and SEO "trade + city"
  listings are excluded automatically.
- **Never fabricate data, and never contact prospects.**

## 1. Environment (once per session)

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

## 3. Run the export

```bash
/tmp/leadvenv/bin/python -m leadgen.export --industry "<industry>" \
  --region "<US | TX | Texas | Austin, TX>" --out-dir leadgen_output
```

- **Region:** nationwide is `US`. Several states take a `;` list (`"MI;OH"`).
  A city searches `--radius` miles around it (default 25).
- **Few results:** if a city or small state yields few leads (under about
  100), offer `--recent-months 0`, which drops the recency requirement.
- **No-website only:** `--no-website-only` keeps just businesses with no
  website listed.
- **Rows:** each row says "No website listed (not checked)" or "Website listed
  (not checked)". No-website rows rank first.
- **Site quality:** when the user wants it, add `--check-sites`. It makes one
  homepage request per site (about 25 seconds per 200 sites) and grades each
  as Broken, Parked, Outdated, OK or not checkable, with notes such as slow
  load or no tap-to-call link. Add `--opportunities-only` to drop sites that
  passed.

## 4. Deliver

- **Send the file:** use SendUserFile with the CSV from `leadgen_output/`.
- **Summarise:**
  - the total, and how many have no listed website;
  - the categories used;
  - the top states or cities;
  - how many have an email.
- **Limitations to restate:**
  - websites aren't checked;
  - "recent activity" means the listing was updated recently;
  - review counts are unknown in Overture.
- **Never commit lead CSVs:** `leadgen_output/` and `leadgen_data/` are
  gitignored, and the repo is public.
