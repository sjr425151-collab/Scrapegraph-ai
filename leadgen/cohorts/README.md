# Reproducible cohorts

These files record **parameters only, never lead data**. Lead files live in the
founder-approved private Drive folder (R3), never in git.

## R1 validation cohort (`r1-cohort-2026-12`)

Approved 2026-12-13 (SAE-001, R1). It is isolated and tagged, and nothing is
sent to it.

| Parameter | Value |
|---|---|
| Data | Overture Maps Places, release `2026-11-18.0` |
| Region | Michigan and Ohio (`addresses[1].region` in MI, US-MI, OH, US-OH) |
| Trades | the 16 categories in `CORE_CATEGORIES` in `r1_cohort.py` |
| Base filters | open, no brand, confidence ≥ 0.5, a dialable US phone, an email present, deduped by phone |
| Relaxed rule | **no** dated update (Microsoft/Foursquare/Birdeye) on or after `2024-12-13` |
| Website gap | none listed, or the live check says broken, parked, outdated, free builder or social only |
| Email | an MX record exists (Google plus Cloudflare DNS-over-HTTPS); not SMTP-verified |
| Sample | `random.seed(20261213)`: 300 no-site + 200 failing-site |
| Batch tag | `r1-cohort-2026-12 \| MI;OH \| <date>` |

**Result on 2026-12-13:**

- 4,771 relaxed-rule rows had an email.
- 1,607 had a website gap.
- 1,491 had a deliverable (MX) email: 1,067 with no site, 424 with a failing
  site.
- The cohort is 500 leads: 227 in Michigan, 273 in Ohio.

**Re-pull** (writes a local CSV only):

```bash
python -m leadgen.cohorts.r1_cohort OUT_DIR --release 2026-11-18.0 --cutoff 2024-12-13
```

**Caveat:** the query is fully reproducible, but the live website check and the
MX lookups reflect the day they run. A later re-pull can classify some sites
differently, which changes the sample.
