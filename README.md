# claritysources/weather-api

Open weather-data API by [Clarity Sources](https://claritysources.com). NOAA GHCN-Daily is the first dataset: daily
TMAX / TMIN / PRCP per weather station, fetched from the NCEI Access API,
validated by six CI-enforced gates, and served from versioned snapshots.

## Architecture

A Python ETL (`etl/`) fetches raw station JSON with ETag caching and rate-limit
discipline, normalizes it to a serving schema (nulls preserved, never
zero-filled), and runs six validation gates (schema, volume, freshness,
golden files, null/range, diff budget) before publishing a snapshot to
`data/snapshot/`. A Cloudflare Worker (`worker/`) serves `/health` and
`/v1/stations/:id` from the last good snapshot, and `site/` generates the
static pages. Every dataset lives under `sources/<id>/` with its metadata,
license quote, runner test, and golden files.

## Status

Scaffold only. Source license status: **PENDING-PRIMARY-QUOTE**; golden files
and the runner test are pending owner approval. Do not serve public traffic
until both are complete.

## Layout

- `etl/` — fetch, transform, validate, publish
- `sources/noaa-ghcn/` — source metadata, license quote, runner test, golden/
- `worker/` — Cloudflare Worker API
- `site/` — static page generator (planned)
- `ops/` — budgets, spend ledger, verification ledger
- `.github/workflows/` — ci (PR gates), etl (manual; cron disabled until golden files)

Plan: see the Wallet Project plan (§3.2 layout, §3.3 gates, §5.2 budgets, §12 safety net).
