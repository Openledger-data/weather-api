# claritysources/weather-api

Open weather-data API by [Clarity Sources](https://claritysources.com). NOAA GHCN-Daily is the
first dataset: daily TMAX / TMIN / PRCP per weather station, fetched from the NCEI Access API,
validated by six CI-enforced gates, and served from versioned snapshots.

## Status

**Pre-launch.** Live today:

- Website: <https://claritysources.com> (static, Cloudflare Pages)
- API skeleton: <https://api.claritysources.com> (`/health`, `/v1/status`; Cloudflare Worker)
- Waitlist: <https://claritysources.com/waitlist/> (off until the Worker var `WAITLIST_ENABLED` is `"true"`;
  sign-ups live in one D1 database, code in `worker/waitlist.ts`, schema in `worker/waitlist.sql`)

Not live: the dataset itself. Source license status is **PENDING-OWNER-APPROVAL** (quote captured
2026-12-23 at NOAA level only; see `sources/noaa-ghcn/LICENSE_QUOTE.md`) and the golden files are
pending owner approval, so the Worker answers `503 dataset_not_published` for station routes and
serves no data. The NOAA fetch is proven from a GitHub-hosted runner (`sources/noaa-ghcn/RUNNER_TEST.md`),
but gates 1-schema, 3-freshness and 4-golden still failed on main as of 2026-12-23; on 2026-12-24 the ETL on branch m1-etl-golden (not merged) switched its default endpoint from the Access API to the NCEI by_station bulk file and all six gates pass on real data on a GitHub-hosted runner, with the golden files still pending owner approval. Do not enable data routes until the license
is approved and the golden files exist.

## Architecture

A Python ETL (`etl/`) fetches raw station JSON with ETag caching and rate-limit discipline,
normalizes it to a serving schema (nulls preserved, never zero-filled), and runs six validation
gates (schema, volume, freshness, golden files, null/range, diff budget) before publishing a
snapshot to `data/snapshot/`. A Cloudflare Worker (`worker/`) serves the API; its request logic
lives in `worker/core.ts` (standard Fetch API only, so it stays portable). `site/public/` is the
static site. Every dataset lives under `sources/<id>/` with its metadata, license quote, runner
test and golden files.

## Layout

- `etl/`: fetch, transform, validate, publish
- `sources/noaa-ghcn/`: source metadata, license quote, runner test, golden/
- `worker/`: Cloudflare Worker API (`core.ts` logic, `index.ts` entry, `test/`)
- `site/public/`: static site (landing, docs preview, 404, robots, sitemap, security headers); `site/tests/`: static checks
- `deploy/cf_deploy.py`: idempotent Cloudflare deploy (zone settings, DNS, Pages, Worker, verification)
- `ops/`: budgets and the verification ledger
- `.github/workflows/`: `ci` (PR gates), `etl` (manual; cron disabled until golden files)

## Develop and test

```sh
# ETL + site checks
python -m pip install pytest pyyaml ruff
ruff check etl deploy site/tests
pytest etl/tests site/tests

# Worker contract tests (Node >= 22.18, no dependencies)
node --test worker/test/core.test.ts
```

## Deploy

`deploy/cf_deploy.py` reads `CLOUDFLARE_API_TOKEN` from the environment (never from a file in
this repo). Commands: `status`, `settings`, `dns`, `d1`, `pages`, `worker`, `billing`, `verify`, `all`. It is safe
to re-run: each step reads current state and only changes what differs, and it never deletes DNS
records. While the zone is not yet active the Worker deploys to workers.dev only; once active it
deploys with `worker/wrangler.toml` (custom domain `api.claritysources.com`).

Secrets live only in Actions secrets and Wrangler secrets. Never commit tokens, card data or
owner PII.

Plan: see the Wallet Project plan (section 3.2 layout, 3.3 gates, 5.2 budgets, 12 safety net).
