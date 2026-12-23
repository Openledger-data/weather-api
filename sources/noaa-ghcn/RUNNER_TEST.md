# Runner test — NOAA GHCN-Daily

Status: **FETCH PROVEN from a GitHub-hosted runner** (2026-12-23, run 51386080006: HTTP 200 from the
upstream NCEI agency URL, 15 rows; repeated on `main` the same day, run 51392286940, same result). A source is accepted only after a fetch succeeds from a GitHub
Actions runner (plan §2.3 rule 2, §12.5 #8: test the upstream agency URL, not a data.gov catalog
page). No 403/429 and no cloud-IP block, so the bulk download endpoint in `source.yaml` was not
needed. The ETL job as a whole is still red: gates 1-schema, 3-freshness and 4-golden fail.

## Results

| Date (UTC) | Run ID | Endpoint | HTTP | Rows | Notes |
|---|---|---|---|---|---|
| 2026-12-23 | [51386080006](https://github.com/claritysources/weather-api/actions/runs/51386080006) (`workflow_dispatch`, ref `u8-runner-test`, head `c6fba56`) | `https://www.ncei.noaa.gov/access/services/data/v1` (`dataset=daily-summaries`, station `USW00094728`, 2026-11-22 to 2026-12-22, `TMAX,TMIN,PRCP`, `units=standard`, `format=json`) | 200 | 15 | GitHub-hosted runner `GitHub Actions 1000000000`, image ubuntu-26.04, Python 3.12. Fetch step: success. Job conclusion: failure (gates below). |
| 2026-12-23 | [51392286940](https://github.com/claritysources/weather-api/actions/runs/51392286940) (`workflow_dispatch`, ref `main`, head `c6b9746`) | `https://www.ncei.noaa.gov/access/services/data/v1` (`dataset=daily-summaries`, station `USW00094728`, 2026-11-22 to 2026-12-22, `TMAX,TMIN,PRCP`, `units=standard`, `format=json`) | 200 | 15 | GitHub-hosted runner `GitHub Actions 1000000001`, image ubuntu-26.04, Python 3.12.16. Fetch step: success. Job conclusion: failure (same gate lines as the branch run above). Main-ref re-run after `u8-runner-test` was landed on `main` by fast-forward push (17:17Z). |

### Log lines (verbatim)

```
HTTP 200 https://www.ncei.noaa.gov/access/services/data/v1?dataset=daily-summaries&stations=USW00094728&startDate=2026-11-22&endDate=2026-12-22&dataTypes=TMAX%2CTMIN%2CPRCP&units=standard&format=json
OK wrote 15 rows -> data/raw/ghcn_daily_USW00094728_2026-11-22_2026-12-22.json
```

### Gate lines (verbatim)

```
FAIL 1-schema
PASS 2-volume
FAIL 3-freshness
FAIL 4-golden
PASS 5-null-range
PASS 6-diff-budget
```

- 1-schema: `schema mismatch row 0 col PRCP: '0.00'` (rows 0 to 4; values `'0.00'` and `'2.18'`). The
  feed returns PRCP as a decimal string; `source.yaml` expects `\d+`. Not fixed in this test.
- 3-freshness: `newest=2026-12-06 lag=17d max=7d`. For a 31-day window the feed returned 15 rows and
  the newest is 17 days old. Not fixed in this test.
- 4-golden: `golden files PENDING (owner must approve the first set)`. Expected by design.
- 2-volume: `no previous snapshot; baseline set by this run`. 5-null-range: `nulls=0/15` per column.
  6-diff-budget: `rows=15 budget=90000`.
- Publish snapshot: skipped.

## Open

- [ ] Fix 1-schema (PRCP type pattern) and resolve 3-freshness (source lag or threshold) before the
  seven-green milestone.
- [ ] Owner approves golden files (gate 4).
- [x] Re-run on `main`: done 2026-12-23, run 51392286940 at head `c6b9746` (branch landed on `main` by
  fast-forward push).
