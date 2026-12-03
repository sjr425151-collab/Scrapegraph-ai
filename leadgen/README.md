# Spotlight lead engine: Michigan contractors without a usable website

`python -m leadgen` finds roofing, general, residential/commercial construction,
remodeling, siding/exterior and home-improvement businesses in Michigan, verifies
their website situation, scores them 0-100, and writes a GoHighLevel-ready CSV.
It is deterministic: no LLM calls, no token spend, and nothing is inferred.
Every field comes from a source or a check, and the URLs it relied on are listed.

## Pipeline

1. **Discover**
   - **Google Places Text Search** (official API; optional, needs
     `GOOGLE_MAPS_API_KEY`). It walks a persistent city × trade cursor, so each
     day covers new ground. Calls are capped by `LEADGEN_GOOGLE_MAX_CALLS`
     (default 30/day).
   - **Overture Maps Places** (free, open data). It is read from Overture's
     public S3 bucket with DuckDB (`pip install duckdb`), and contributes
     hundreds of thousands of US contractor listings with phones, websites
     and socials. Rules:
     - Chains: anything Overture links to a Wikidata brand is excluded.
     - Status: only places marked open are kept.
     - Recency: only per-record dates from Microsoft, Foursquare and Birdeye
       count. Meta, BrightQuery and Overture records all carry one bulk
       refresh date, so those dates are ignored.
   - **OpenStreetMap** via Overpass (free, ODbL).
   - Michigan only. Must have a phone number. National chains and off-target
     trades are dropped.
2. **Dedupe** against every previous run (`leadgen_data/state.json`, keyed by
   phone, name+city, and source id).
   - Delivered leads never repeat.
   - Rejected ones are re-checked after `LEADGEN_RECHECK_DAYS` (default 60).
3. **Verify the website**, cross-referencing instead of trusting one listing:
   - **Listed site:**
     - DNS lookup over HTTPS: a lapsed domain counts as *broken*.
     - HTTP status: 404, 410 and 5xx count as *broken*. 401, 403 and 429 count
       as *unverified* and are never called broken.
     - Parked, for-sale or "coming soon" pages count as *parked/placeholder*.
     - A free builder subdomain counts as *free builder page only*.
     - *Outdated* means no mobile viewport, or two or more of: a copyright year
       3+ years old, no HTTPS, legacy markup, an old generator.
   - **Probable domains** built from the name (`name.com`, `namellc.com`,
     `namemi.com`, `name.net`). A domain only counts as theirs if its page shows
     their phone number, or their name in the title plus their city.
   - **Web search** for `"Name" City Michigan`, plus the phone number when a live
     API is configured. A business website found this way disqualifies the
     lead. Facebook and other social profiles plus directory listings are kept
     as evidence and source URLs. Directory pages are only linked, never
     scraped.
   - If no search was possible, the lead stays *Unverified* and is **not**
     delivered.
4. **Qualify:**
   - Website status is one of: no website, social only, broken,
     parked/placeholder, free builder page only, or outdated.
   - There is evidence the business is operating: a Google listing marked
     operational, a social profile, or a phone or directory listing found
     elsewhere.
5. **Score and write the opener.**
   - The score adds up four parts:
     - Website gap: up to 45 points.
     - Trade value: up to 15.
     - Reputation: Google reviews and rating, or other web presence, up to 25.
     - Reachability: up to 15.
   - The opening line uses only verified facts.
6. **Export:**
   - `leadgen_output/michigan_contractor_leads_YYYY-MM-DD.csv`: today's leads,
     ranked.
   - `leadgen_data/all_leads.csv`: a cumulative copy of every delivered lead.

## Volume mode (`LEADGEN_STRICT=0`)

For maximum volume, e.g. `LEADGEN_REGION=US LEADGEN_STRICT=0 python -m leadgen --target 500`:

- **Accepted website statuses:** in addition to the strict ones,
  - *No website listed (unconfirmed)*: nothing in the listing and nothing on
    the name-based domains, but no web search was run;
  - *Website not checkable*: the site blocked the check or did not answer.
- **Recent activity required instead of independent presence evidence.** At
  least one dated signal inside `LEADGEN_RECENT_MONTHS`:
  - the OpenStreetMap listing was edited or confirmed;
  - the business's own site shows a current copyright year;
  - Google lists the business as operational.
- **Phone number** is still required.
- **Review cap:** businesses with `LEADGEN_MAX_REVIEWS` or more Google reviews
  are skipped. When the count is unknown (OpenStreetMap), the lead passes.
- **Run length:** stops as soon as `--target` leads qualify.
- **Nationwide data:** OpenStreetMap is fetched in about 140 tiles and cached
  for `LEADGEN_OSM_CACHE_DAYS`.

## Any industry, any region (`python -m leadgen.export`)

```bash
python -m leadgen.export --list-categories "med spa"   # preview category matches
python -m leadgen.export --industry "dentist" --region TX
python -m leadgen.export --industry "plumbing" --region "Austin, TX" --radius 30
python -m leadgen.export --industry "roofing" --region US --no-website-only
python -m leadgen.export --industry "plumbing" --region TX --check-sites --opportunities-only
```

`--growth` adds growth signals from free public government data
(`leadgen/growth.py`):

| Signal | Source | Coverage |
|---|---|---|
| Permits in the last 12 months (trade-filtered) | City/county permit datasets | Austin TX, Mesa AZ, Orlando FL, San Diego County CA |
| First-time contractor registration | State licensing board | Oregon |
| Owner / principal name | Active contractor licences | Washington |

- **Matched leads:** the signals attach to existing leads by phone or by name
  and state, and add to the score.
- **New leads:** contractors found only in government data become new leads.
- **Adding a market:** add a `Source` entry with the dataset URL and field
  names.

`--check-sites` is a light website grade: one homepage request per site, 16
at a time. Each site is graded as follows:

- **Broken:** the domain is gone, the page returns 404 or 5xx, or it
  redirects to a directory.
- **Parked:** a for-sale or "coming soon" page.
- **Outdated:** no mobile viewport, an invalid SSL certificate, or an old
  copyright year together with one other sign.
- **OK:** none of the above. Notes flag a response slower than 5 seconds or a
  missing tap-to-call link.

Findings are only stated for domains that look like the business's own.

- **Industry:** matched to Overture's category catalogue, which is cached per
  release. Use `--categories` to override the match.
- **Region:** `US`, a state code or name (several separated by `;`), or
  `"City, ST"`, which covers a radius in miles.
- **Rules:** same as volume mode — open, unbranded, and a dialable phone.
  The activity window and review cap loosen step by step until
  `--min-leads` (default 100) is reached:

  | Step | Activity window | Review cap |
  |---|---|---|
  | 1 | 24 months | under 100 |
  | 2 | 24 months | under 300 |
  | 3 | 36 months | under 500 |
  | 4 | 60 months | under 500 |
  | 5 | any | under 500 |

  Passing `--recent-months` and/or `--max-reviews` sets fixed limits instead.
- **No website audits.** Output goes to
  `leadgen_output/<industry>_<region>_leads_<date>.csv` in the GoHighLevel
  format.

## Full export without site audits (`LEADGEN_VERIFY=0`)

`LEADGEN_VERIFY=0 LEADGEN_REGION=US LEADGEN_STRICT=0 python -m leadgen --target 0`
skips every website check. It exports all listings that pass the phone,
recency, review, category and chain rules, each marked "No website listed (not
checked)" or "Website listed (not checked)". `--target 0` means no limit.

## GoHighLevel import

Contacts → Import → upload the CSV. These columns map automatically:

- Company Name, First/Last Name, Phone (E.164), Email
- Address, City, State, Postal Code, Country
- Website, Tags, Source

Map the rest to custom fields once, then save the mapping: Business Category,
Opportunity Score, Website Status, Website Evidence, Google Rating/Review
Count/Business Profile, social links, Owner, Activity Evidence, Sales Opener,
Source URLs, Discovery Date and Lead ID.

`pipeline.to_ghl()` builds each row. A future direct push to GHL's
`POST /contacts/` API only needs that dict plus an HTTP call.

## Configuration (environment variables)

| Variable | Purpose |
| --- | --- |
| `GOOGLE_MAPS_API_KEY` | Enables Google Places discovery, ratings and profile links (strongly recommended) |
| `SERPER_API_KEY` or `BRAVE_API_KEY` | Search API for cross-referencing (required for automated no-website verification) |
| `LEADGEN_DAILY_TARGET` | Leads per run (default 50) |
| `LEADGEN_SOURCES` | Comma-separated discovery sources (default `google,overture,osm`) |
| `LEADGEN_REGION` | `MI` (default) or `US` for nationwide discovery |
| `LEADGEN_STRICT` | `1` (default): full cross-checking. `0`: volume mode (see below) |
| `LEADGEN_MAX_REVIEWS` | Skip businesses with this many Google reviews or more (default 300) |
| `LEADGEN_RECENT_MONTHS` | Volume-mode recency window (default 24) |
| `LEADGEN_GOOGLE_MAX_CALLS` | Places requests per run (default 30) |
| `RESEND_API_KEY`, `LEADGEN_EMAIL_TO`, `LEADGEN_EMAIL_FROM` | Optional: email the CSV to your team (`python -m leadgen.deliver <csv>`) |

Search results are cached in `leadgen_data/search_cache.json`. Results gathered
elsewhere can be imported into that cache, keyed by the lowercased query. When
no search API is set, the queries that are still needed go to
`leadgen_data/search_needed.txt`.

## Suppression / do-not-contact

`leadgen_data/suppress.txt` holds one business name or phone number per line.
Anything listed there is never delivered. Use it for closed businesses and for
opt-out requests.

## Data and terms

- **OpenStreetMap:** data © OpenStreetMap contributors, ODbL.
- **Directories** (Yelp, BBB, Angi and others): linked as evidence, never
  scraped.
- **Search:** done through official APIs only. Scraping search-engine result
  pages (for example DuckDuckGo, which throttles it) is deliberately not used.
- **Google Maps Platform terms:** they restrict storing Places content
  (place IDs excepted). Treat each daily CSV as a working list for outreach,
  not a permanent database, and review the terms for your use case.

## Daily schedule

`.github/workflows/daily-leads.yml` runs at 11:17 UTC (6:17 AM EST / 7:17 AM
EDT).

- It keeps dedup state in the Actions cache.
- It uploads the CSV as a run artifact, and emails it too if Resend is
  configured.
- It is off until the repository variable `LEADGEN_ENABLED` is `true`.
- Run it from a **private** repository, because artifacts and caches hold lead
  data.
- To carry over dedup memory from an earlier run, commit `leadgen_seed/`
  (`state.json`, `search_cache.json`, `suppress.txt`), in the private repo
  only. The first run starts from it.

## Tests

```bash
pip install requests beautifulsoup4 pytest
pytest --noconftest -o addopts="" tests/leadgen
```
