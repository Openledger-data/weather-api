# Runner test — NOAA GHCN-Daily

## Update 2026-12-24: bulk endpoint, six green gates on a runner (branch `m1-etl-golden`, not merged)

[Run 51628611256](https://github.com/claritysources/weather-api/actions/runs/51628611256) (`workflow_dispatch`,
ref `m1-etl-golden`, head `00ee4caa`, 16:51:18-16:51:36Z, job `etl` success) used the unmodified
`.github/workflows/etl.yml` and the default endpoint from `source.yaml`: the per-station bulk file.
Everything below this section is the earlier Access API record.

```
HTTP 200 https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_station/USW00094728.csv.gz
OK wrote 24 rows -> data/raw/ghcn_daily_USW00094728_2026-11-23_2026-12-23.json (newest date in file 2026-12-16)
  newest=2026-12-16 lag=8d max=14d
  golden present=5/5 compared (minimum 3)
PASS 1-schema
PASS 2-volume
PASS 3-freshness
PASS 4-golden
PASS 5-null-range
PASS 6-diff-budget
```

The same six lines were produced on the build host the same day (fetch 16:47:00Z, payload sha256
in `golden/manifest.json`). The golden files are captured but still **PENDING-OWNER-APPROVAL**; the
nightly schedule stays off and nothing is merged until the owner approves them. Their dates
(2026-12-06 to 2026-12-16) leave the 31-day rolling window from about 2027-01-17; gate 4 then skips
the missing entities and fails once fewer than 3 are inside the window, so the set must be
recaptured (by `etl/golden.py capture`) and re-approved before then.

## Earlier: Access API (2026-12-23)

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
