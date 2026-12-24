#!/usr/bin/env python3
"""Normalize raw NCEI GHCN-Daily rows into the serving schema (data/normalized/normalized.jsonl).

Raw rows come from etl/fetch.py (JSON view of the bulk station file). Raw integers are
tenths: TMAX/TMIN in tenths of deg C, PRCP in tenths of mm (GHCN-Daily readme, section III),
so dividing by 10 gives deg C and mm. Measured 2026-12-24 (USW00094728, 2026-12-01..06,
18/18 values agree with the bulk file): Access API units=standard returns integers in degrees
F plus inches as decimal strings ("59", "0.16"); units=metric returns deg C / mm as decimal
strings ("15.0", "4.1"). Neither API shape is accepted by this schema: it would be scaled 10x
too small. Real sample rows: etl/tests/fixtures/real_sample_rows.json.

Nulls (missing values) are preserved as null; nothing is ever zero-filled. Source flags and
other elements are kept under `attributes` unchanged; labelling them in the public API is a
separate milestone (M1-attribution).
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
MISSING = "-9999"  # GHCN-Daily missing-value code (readme §III)
# serving column -> (raw column, divisor): raw tenths -> deg C / mm
SCALE = {"tmax_c": ("TMAX", 10.0), "tmin_c": ("TMIN", 10.0), "prcp_mm": ("PRCP", 10.0)}


def to_float(value) -> float | None:
    """Return a float or None. Empty strings, 'null' and non-numerics become None."""
    if value is None:
        return None
    text = str(value).strip()
    if text == MISSING:  # GHCN-Daily missing-value code
        return None
    if not text or text.lower() in ("null", "nan"):
        return None
    try:
        result = float(text)
    except ValueError:
        return None
    return None if math.isnan(result) else result  # reject NaN


def normalize_row(raw: dict) -> dict:
    """Convert one raw row (tenths) to the serving schema."""
    out = {"station_id": raw.get("STATION"), "date": raw.get("DATE")}
    for col, (raw_col, divisor) in SCALE.items():
        value = to_float(raw.get(raw_col))
        out[col] = None if value is None else round(value / divisor, 1)
    attributes = raw.get("attributes")
    if attributes is None:  # flat rows (legacy Access API shape): every non-core column
        attributes = {k: v for k, v in raw.items() if k not in CORE}
    out["attributes"] = {k: v for k, v in attributes.items() if v not in ("", None)}
    return out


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
    parser.add_argument(
        "raw",
        nargs="?",
        default=None,
        help="raw JSON file (default: newest in data/raw/)",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    if args.raw:
        raw_path = Path(args.raw)
    else:
        candidates = sorted((REPO / "data" / "raw").glob("ghcn_daily_*.json"))
        if not candidates:
            print(
                "FAIL no raw files in data/raw/; run etl/fetch.py first",
                file=sys.stderr,
            )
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
