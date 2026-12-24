#!/usr/bin/env python3
"""Normalize raw NCEI GHCN-Daily rows into the serving schema (data/normalized/normalized.jsonl).

Raw rows come from etl/fetch.py (JSON view of the bulk station file). Raw integers are
tenths: TMAX/TMIN in tenths of deg C, PRCP in tenths of mm (GHCN-Daily readme, section III),
so dividing by 10 gives deg C and mm. Measured 2026-12-24 (USW00094728, 2026-12-01..06,
18/18 values agree with the bulk file): Access API units=standard returns integers in degrees
F plus inches as decimal strings ("59", "0.16"); units=metric returns deg C / mm as decimal
strings ("15.0", "4.1"). A row without an "attributes" key (for example a flat Access API row)
is REJECTED with RawRowError: dividing such a row by 10 would give a wrong number that is
silent and inside the gate-5 ranges. Real sample rows: etl/tests/fixtures/real_sample_rows.json.

Nulls (missing values) are preserved as null; nothing is ever zero-filled.

QFLAG policy (decided 2026-12-24): a non-empty quality flag (qflag) on TMAX, TMIN or PRCP means
NOAA's own quality check failed for that value. The serving column (tmax_c / tmin_c / prcp_mm)
then becomes null; the raw value and all three flags stay in attributes unchanged. A
quality-failed value is never served as a normal number.

Trace precipitation policy (decided 2026-12-24): PRCP with mflag "T" is a measurement
below 0.1 mm, not a missing value, so prcp_mm stays 0.0. It is labelled: attributes.trace =
true is added to the normalized row and mflag "T" stays in attributes.PRCP.

Source flags and other elements are kept under "attributes" unchanged (plus attributes.trace
for trace precipitation); a malformed row whose attribute values are not dicts raises
RawRowError instead of crashing. Labelling them in the public API is a separate milestone
(M1-attribution).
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


class RawRowError(ValueError):
    """A raw row that must not be normalized (unknown shape or units)."""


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
    """Convert one raw row (tenths, with source flags under "attributes") to the serving schema.

    Raises RawRowError when the row has no "attributes" key: only the fetch.py JSON-view shape
    is accepted, because any other shape may carry other units (fail closed).
    """
    attributes = raw.get("attributes")
    if not isinstance(attributes, dict):
        raise RawRowError(
            f"raw row {raw.get('STATION')} {raw.get('DATE')} rejected: no 'attributes' key "
            "(only the etl/fetch.py JSON-view shape, values in tenths, is accepted)"
        )
    for key, value in attributes.items():
        if not isinstance(value, dict):
            raise RawRowError(
                f"raw row {raw.get('STATION')} {raw.get('DATE')} rejected: "
                f"attributes[{key!r}] is not a dict (malformed row)"
            )
    out = {"station_id": raw.get("STATION"), "date": raw.get("DATE")}
    for col, (raw_col, divisor) in SCALE.items():
        value = to_float(raw.get(raw_col))
        quality_failed = bool(attributes.get(raw_col, {}).get("qflag"))
        out[col] = (
            None if value is None or quality_failed else round(value / divisor, 1)
        )
    kept = {k: v for k, v in attributes.items() if v not in ("", None)}
    prcp_attr = kept.get("PRCP")
    if out["prcp_mm"] is not None and prcp_attr.get("mflag") == "T":
        kept["trace"] = True
    out["attributes"] = kept
    return out


def show(path: Path) -> str:
    """Repo-relative path when possible, else the absolute path."""
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def transform(rows: list[dict]) -> list[dict]:
    """Normalize and sort rows. Raises RawRowError on the first rejected row."""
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
    try:
        normalized = transform(rows)
    except RawRowError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as fh:
        for row in normalized:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    print(f"OK {len(normalized)} rows -> {show(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
