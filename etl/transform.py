#!/usr/bin/env python3
"""Normalize raw NCEI GHCN-Daily rows into the serving schema (data/normalized/normalized.jsonl).

Raw API units are "standard": TMAX/TMIN in tenths of degC, PRCP in tenths of mm.
Nulls (missing/empty values) are preserved as null; nothing is ever zero-filled.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO / "data" / "normalized" / "normalized.jsonl"

CORE = {"STATION", "DATE", "TMAX", "TMIN", "PRCP"}


def to_float(value) -> float | None:
    """Return a float or None. Empty strings, 'null' and non-numerics become None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("null", "nan"):
        return None
    try:
        result = float(text)
    except ValueError:
        return None
    return None if math.isnan(result) else result  # reject NaN


def normalize_row(raw: dict) -> dict:
    """Convert one raw API row to the serving schema."""
    tmax = to_float(raw.get("TMAX"))
    tmin = to_float(raw.get("TMIN"))
    prcp = to_float(raw.get("PRCP"))
    return {
        "station_id": raw.get("STATION"),
        "date": raw.get("DATE"),
        "tmax_c": None if tmax is None else round(tmax / 10.0, 1),
        "tmin_c": None if tmin is None else round(tmin / 10.0, 1),
        "prcp_mm": None if prcp is None else round(prcp / 10.0, 1),
        "attributes": {
            k: v for k, v in raw.items() if k not in CORE and v not in (None, "")
        },
    }


def show(path: Path) -> str:
    """Repo-relative path when possible, else the absolute path."""
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def transform(rows: list[dict]) -> list[dict]:
    out = [normalize_row(r) for r in rows]
    out.sort(key=lambda r: (r["station_id"] or "", r["date"] or ""))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", nargs="?", default=None, help="raw JSON file (default: newest in data/raw/)")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    if args.raw:
        raw_path = Path(args.raw)
    else:
        candidates = sorted((REPO / "data" / "raw").glob("ghcn_daily_*.json"))
        if not candidates:
            print("FAIL no raw files in data/raw/; run etl/fetch.py first", file=sys.stderr)
            return 1
        raw_path = candidates[-1]
    rows = json.loads(raw_path.read_text())
    normalized = transform(rows)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as fh:
        for row in normalized:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    print(f"OK {len(normalized)} rows -> {show(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
