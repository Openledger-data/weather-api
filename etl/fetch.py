#!/usr/bin/env python3
"""Fetch NOAA GHCN-Daily station data from the NCEI Access API into data/raw/.

Stdlib only. Honors the source rate limit (<=1 req/s), retries with backoff,
and caches conditionally via ETag. Stops immediately on repeated 403/429
(plan §2.3 rule 6).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

USER_AGENT = "claritysources-weather-api/0.1 (+https://claritysources.com; data@claritysources.com)"
ENDPOINT = "https://www.ncei.noaa.gov/access/services/data/v1"
DATA_TYPES = "TMAX,TMIN,PRCP"
MIN_INTERVAL_S = 1.0  # plan §12.5 #8: <=1 req/s
MAX_RETRIES = 3
BACKOFF_S = [5, 15, 60]

REPO = Path(__file__).resolve().parent.parent
RAW_DIR = REPO / "data" / "raw"
CACHE_DIR = RAW_DIR / ".cache"


def build_url(station: str, start: str, end: str) -> str:
    from urllib.parse import urlencode

    query = urlencode(
        {
            "dataset": "daily-summaries",
            "stations": station,
            "startDate": start,
            "endDate": end,
            "dataTypes": DATA_TYPES,
            "units": "standard",  # tenths of degC / tenths of mm; converted in transform.py
            "format": "json",
        }
    )
    return f"{ENDPOINT}?{query}"


def _request(url: str, etag: str | None) -> tuple[int, bytes, str | None]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read(), resp.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get("ETag")


def fetch(url: str, cache_path: Path, min_interval: float = MIN_INTERVAL_S) -> list[dict]:
    """GET with ETag cache and retries. Returns parsed rows."""
    cached_etag, cached_body = None, None
    if cache_path.exists():
        cached = json.loads(cache_path.read_text())
        cached_etag, cached_body = cached.get("etag"), cached.get("body")
    last = 0.0
    for attempt in range(MAX_RETRIES + 1):
        time.sleep(max(0.0, min_interval - (time.monotonic() - last)))
        last = time.monotonic()
        try:
            status, body, etag = _request(url, cached_etag)
        except (urllib.error.URLError, TimeoutError) as exc:
            print(f"WARN network error: {exc}", file=sys.stderr)
            status, body, etag = 0, b"", None
        print(f"HTTP {status} {url}")
        if status == 200:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({"etag": etag, "body": body.decode()}))
            return json.loads(body)
        if status == 304 and cached_body is not None:
            return json.loads(cached_body)
        if status in (403, 429):
            print(f"ERROR source returned {status}; stopping this source (plan §2.3 rule 6)", file=sys.stderr)
            raise SystemExit(2)
        if attempt < MAX_RETRIES:
            print(f"WARN status={status}; retrying in {BACKOFF_S[attempt]}s", file=sys.stderr)
            time.sleep(BACKOFF_S[attempt])
    raise SystemExit(f"fetch failed after {MAX_RETRIES + 1} attempts: {url}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--station", default="USW00094728")
    parser.add_argument("--start", help="YYYY-MM-DD (default: end - 30 days)")
    parser.add_argument("--end", help="YYYY-MM-DD (default: yesterday UTC)")
    args = parser.parse_args()

    end = date.fromisoformat(args.end) if args.end else datetime.now(timezone.utc).date() - timedelta(days=1)
    start = date.fromisoformat(args.start) if args.start else end - timedelta(days=30)
    url = build_url(args.station, start.isoformat(), end.isoformat())
    rows = fetch(url, CACHE_DIR / f"{args.station}_{start}_{end}.json")

    out = RAW_DIR / f"ghcn_daily_{args.station}_{start}_{end}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=1))
    try:
        shown = str(out.relative_to(REPO))
    except ValueError:
        shown = str(out)
    print(f"OK wrote {len(rows)} rows -> {shown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
