#!/usr/bin/env python3
"""Fetch NOAA GHCN-Daily station data from the NCEI bulk endpoint into data/raw/.

Default endpoint (decided 2026-12-24, see sources/noaa-ghcn/source.yaml): the per-station
bulk file https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_station/<ID>.csv.gz. Integers in
that file are tenths (deg C for TMAX/TMIN, mm for PRCP) per the GHCN-Daily readme. The
Access API (/access/services/data/v1) is NOT used: it timed out / answered 503 on
2026-12-23..24 and returns decimal strings in other units.

Stdlib only. Honors the source rate limit (<=1 req/s), retries with backoff, and caches
conditionally via ETag. Stops immediately on repeated 403/429 (plan §2.3 rule 6).
Scope: U.S. stations only (IDs beginning with US) until NCEI confirms otherwise in writing.

Outputs per run (start/end are the window: end = yesterday UTC; start = min(end - 30 days, oldest golden
date - 1 day) unless --start is given, so the default window always contains every golden date):
  data/raw/ghcn_bulk_<ID>_<start>_<end>.csv.gz         byte-faithful copy of the source payload
  data/raw/ghcn_bulk_<ID>_<start>_<end>.csv.gz.sha256  its sha256
  data/raw/ghcn_bulk_<ID>_<start>_<end>.meta.json      URL, fetch UTC time, HTTP headers, sha256
  data/raw/ghcn_daily_<ID>_<start>_<end>.json          JSON view of the rows inside the window,
                                                      derived from the .csv.gz by code only
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import golden

USER_AGENT = "claritysources-weather-api/0.1 (+https://claritysources.com; data@claritysources.com)"
BULK_URL = "https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_station/{station}.csv.gz"
CORE = ("TMAX", "TMIN", "PRCP")
# U.S. stations only (owner scope rule); must equal schema.station_id_pattern in source.yaml.
STATION_PATTERN = r"US[A-Z0-9]{4,9}"
MISSING = "-9999"  # GHCN-Daily missing-value code (readme §III)
MIN_INTERVAL_S = 1.0  # plan §12.5 #8: <=1 req/s
MAX_RETRIES = 3
BACKOFF_S = [5, 15, 60]
TIMEOUT_S = 60

REPO = Path(__file__).resolve().parent.parent
RAW_DIR = REPO / "data" / "raw"
CACHE_DIR = RAW_DIR / ".cache"


def validate_station(station: str) -> str:
    """Accept only U.S. station IDs (US prefix). Raises SystemExit(2) with a clear error."""
    if not re.fullmatch(STATION_PATTERN, station):
        raise SystemExit(
            f"ERROR station {station!r} refused: only U.S. stations (IDs like USW00094728, "
            "beginning with US) are in scope until NCEI confirms otherwise in writing"
        )
    return station


def build_url(station: str) -> str:
    return BULK_URL.format(station=validate_station(station))


def _request(url: str, etag: str | None) -> tuple[int, bytes, dict]:
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


RETRYABLE_ERRORS = (
    urllib.error.URLError,  # network failure before any HTTP status
    TimeoutError,
    http.client.IncompleteRead,  # truncated body
    ConnectionResetError,
    gzip.BadGzipFile,  # truncated or corrupt payload
    EOFError,
)


def _write_atomic(path: Path, text: str) -> None:
    """Write via a temp file in the same directory + os.replace (readers never see a half file)."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def download(
    url: str,
    cache_path: Path,
    min_interval: float = MIN_INTERVAL_S,
    request=None,
    sleep=None,
) -> tuple[bytes, dict]:
    """GET the station file with ETag cache and retries. Returns (payload bytes, response headers).

    Retryable (fails closed after MAX_RETRIES + 1 attempts): network errors, a truncated body,
    ConnectionResetError, HTTP 5xx/0, and a payload that does not decompress as gzip.
    403/429 stop the source at once (exit code 2, no further request). `sleep` and `request`
    are injected so tests never wait the real backoff (None = the real ones).
    """
    request = request or _request
    sleep = sleep or time.sleep
    cached = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    last = 0.0
    for attempt in range(MAX_RETRIES + 1):
        sleep(max(0.0, min_interval - (time.monotonic() - last)))
        last = time.monotonic()
        headers: dict = {}
        retry_reason = None
        try:
            status, body, headers = request(url, cached.get("etag"))
        except RETRYABLE_ERRORS as exc:
            print(f"WARN network error: {exc}", file=sys.stderr)
            status, body, retry_reason = 0, b"", "network error"
        print(f"HTTP {status} {url}")
        if status == 200:
            try:
                gzip.decompress(body)  # integrity check before anything is written
            except RETRYABLE_ERRORS as exc:
                retry_reason = f"payload is not a complete gzip stream ({exc!r})"
            else:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                _write_atomic(
                    cache_path,
                    json.dumps({"etag": headers.get("ETag"), "body": body.hex()}),
                )
                return body, headers
        elif status == 304:
            if cached.get("body"):
                headers.setdefault("ETag", cached.get("etag"))
                return bytes.fromhex(cached["body"]), headers
            # nothing cached behind this ETag: drop it instead of sending it again
            cached, retry_reason = {}, "304 without a cached body"
        elif status in (403, 429):
            print(
                f"ERROR source returned {status}; stopping this source (plan §2.3 rule 6)",
                file=sys.stderr,
            )
            raise SystemExit(2)
        elif status != 0:
            retry_reason = f"status={status}"
        if retry_reason is None:
            retry_reason = f"status={status}"
        if attempt < MAX_RETRIES:
            print(
                f"WARN {retry_reason}; retrying in {BACKOFF_S[attempt]}s",
                file=sys.stderr,
            )
            sleep(BACKOFF_S[attempt])
    raise SystemExit(f"fetch failed after {MAX_RETRIES + 1} attempts: {url}")


def parse_lines(text: str) -> dict[tuple[str, str], dict]:
    """Group GHCN-Daily long-format lines into one dict per (station, date).

    Values stay raw strings (tenths); -9999 becomes None; flags are kept as given, empty flags "".
    """
    rows: dict[tuple[str, str], dict] = {}
    for line in csv.reader(io.StringIO(text)):
        if len(line) < 7:  # ID,DATE,ELEMENT,VALUE,MFLAG,QFLAG,SFLAG[,OBSNAME...]
            continue
        station, yyyymmdd, element, value, mflag, qflag, sflag = line[:7]
        key = (station, f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}")
        row = rows.setdefault(
            key, {"STATION": station, "DATE": key[1], "attributes": {}}
        )
        raw_value = None if value == MISSING else value
        attr = {"mflag": mflag, "qflag": qflag, "sflag": sflag}
        if element in CORE:
            row[element] = raw_value
            attr["value"] = raw_value
        else:
            attr["value"] = raw_value
        row["attributes"][element] = attr
    return rows


def core_defaults(row: dict) -> dict:
    """Make sure TMAX/TMIN/PRCP keys exist (None when the element is absent for that date)."""
    for col in CORE:
        row.setdefault(col, None)
    return row


def build_view(
    payload: bytes, station: str, start: date, end: date
) -> tuple[list[dict], str]:
    """Rows of `station` inside [start, end] as JSON-ready dicts.

    Also returns the newest DATE of `station` that has at least one non-null TMAX/TMIN/PRCP
    (the freshness input: a day with only other elements does not count as fresh).
    """
    rows = parse_lines(gzip.decompress(payload).decode("ascii"))
    newest = ""
    out = []
    for (st, ds), row in rows.items():
        if st != station:
            continue
        core_defaults(row)
        if any(row[col] is not None for col in CORE):
            newest = max(newest, ds)
        if start.isoformat() <= ds <= end.isoformat():
            out.append(row)
    out.sort(key=lambda r: r["DATE"])
    return out, newest


def resolve_window(
    end: date, start: date | None, golden_dir: Path = golden.GOLDEN_DIR
) -> date:
    """Return the window start.

    Explicit --start: used as given. Default: end - 30 days, stretched back to
    oldest golden date - 1 day when that is earlier, so the default window always contains every
    golden date and gate 4 never fails only because the golden set aged out. The bulk file is
    downloaded whole anyway, so the wider window costs nothing. With no golden files: end - 30 days.
    """
    default = end - timedelta(days=30)
    if start is not None:
        return start
    dates = golden.golden_dates(golden_dir)
    return (
        min(default, date.fromisoformat(dates[0]) - timedelta(days=1))
        if dates
        else default
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--station", default="USW00094728")
    parser.add_argument(
        "--start",
        help="YYYY-MM-DD (default: min(end - 30 days, oldest golden date - 1 day))",
    )
    parser.add_argument("--end", help="YYYY-MM-DD (default: yesterday UTC)")
    args = parser.parse_args()

    station = validate_station(args.station)
    end = (
        date.fromisoformat(args.end)
        if args.end
        else datetime.now(UTC).date() - timedelta(days=1)
    )
    start = resolve_window(end, date.fromisoformat(args.start) if args.start else None)
    url = build_url(station)
    fetched = datetime.now(UTC).replace(microsecond=0)
    payload, headers = download(url, CACHE_DIR / f"bulk_{station}.json")
    rows, newest = build_view(payload, station, start, end)

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stem = RAW_DIR / f"ghcn_bulk_{station}_{start}_{end}"
    stem.with_suffix(".csv.gz").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    name = stem.with_suffix(".csv.gz").name
    stem.with_suffix(".csv.gz.sha256").write_text(f"{digest}  {name}\n")
    meta = {
        "endpoint": url,
        "fetched_utc": fetched.isoformat().replace("+00:00", "Z"),
        "http_last_modified": headers.get("Last-Modified"),
        "http_etag": headers.get("ETag"),
        "payload_file": name,
        "payload_sha256": digest,
        "payload_bytes": len(payload),
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "rows_in_window": len(rows),
        "newest_date_in_file": newest or None,
    }
    stem.with_suffix(".meta.json").write_text(
        json.dumps(meta, indent=1, sort_keys=True) + "\n"
    )
    view = RAW_DIR / f"ghcn_daily_{station}_{start}_{end}.json"
    view.write_text(json.dumps(rows, indent=1))
    print(
        f"OK wrote {len(rows)} rows -> data/raw/{view.name} "
        f"(window {start}..{end}, newest date in file {newest or 'none'})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
