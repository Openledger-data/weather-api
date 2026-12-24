#!/usr/bin/env python3
"""ETL validation gates (plan §3.3). Prints PASS/FAIL per gate; exits 1 on any FAIL.

Gates: 1 schema, 2 volume, 3 freshness, 4 golden, 5 null/range, 6 diff budget.
On failure publish must not run: keep serving the last good snapshot.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from pathlib import Path

import golden
import yaml

REPO = Path(__file__).resolve().parent.parent
SOURCE = REPO / "sources" / "noaa-ghcn"
LEDGER = REPO / "ops" / "LEDGER.jsonl"
DIFF_BUDGET_ROWS = 90_000  # plan §3.3 gate 6


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def gate_schema(raw: list[dict], spec: dict) -> bool:
    """Columns and types match source.yaml (raw values are strings of tenths, or null).

    Value columns may be empty (null) in the raw feed; keys must exist and
    non-empty values must match the type pattern. Key columns may not be empty.
    """
    required = spec["schema"]["raw_required_columns"]
    patterns = {
        k: re.compile(v) for k, v in spec["schema"]["raw_type_patterns"].items()
    }
    nullable = set(spec["schema"].get("raw_nullable_columns", []))
    ok, seen = True, 0
    for i, row in enumerate(raw):
        for col in required:
            if col not in row:
                ok = False
                print(f"  schema missing column {col} in row {i}")
                continue
            val = row.get(col)
            if val in (None, "") and col not in nullable:
                ok = False
                if seen < 5:
                    print(f"  schema empty non-nullable {col} in row {i}")
                    seen += 1
                continue
            if val not in (None, "") and not patterns[col].fullmatch(str(val)):
                ok = False
                if seen < 5:
                    print(f"  schema mismatch row {i} col {col}: {val!r}")
                    seen += 1
    return ok


def gate_volume(raw: list[dict], baseline_rows: int | None) -> bool:
    """Row count within +/-20% of the previous snapshot unless LEDGER has an override."""
    if baseline_rows is None:
        print("  no previous snapshot; baseline set by this run")
        return True
    ratio = len(raw) / baseline_rows if baseline_rows else float("inf")
    lo, hi = spec_volume_tolerance()
    if lo <= ratio <= hi:
        print(f"  rows={len(raw)} previous={baseline_rows} ratio={ratio:.3f}")
        return True
    print(
        f"  rows={len(raw)} previous={baseline_rows} ratio={ratio:.3f} outside [{lo}, {hi}]"
    )
    for entry in read_jsonl(LEDGER):
        if entry.get("type") == "volume_override" and entry.get("date") == str(
            dt.date.today()
        ):
            print(f"  override found in LEDGER: {entry.get('reason')}")
            return True
    return False


def _spec() -> dict:
    return yaml.safe_load((SOURCE / "source.yaml").read_text())


def spec_volume_tolerance() -> tuple[float, float]:
    return tuple(_spec()["gates"]["volume_tolerance"])


def gate_freshness(
    raw: list[dict], max_lag_days: int, today: dt.date | None = None
) -> bool:
    """Newest source date must be within max_lag_days of today (UTC).

    "Newest" is the newest DATE with at least one non-null TMAX/TMIN/PRCP: a day that only
    carries other elements (for example SNOW) does not count as fresh.
    """
    dates = [
        str(r.get("DATE", ""))
        for r in raw
        if r.get("DATE") and any(r.get(c) is not None for c in ("TMAX", "TMIN", "PRCP"))
    ]
    if not dates:
        print("  no dates present")
        return False
    newest = max(dates)
    lag = (
        (today or dt.datetime.now(dt.UTC).date()) - dt.date.fromisoformat(newest[:10])
    ).days
    print(f"  newest={newest} lag={lag}d max={max_lag_days}d")
    return lag <= max_lag_days


def gate_golden(
    normalized: list[dict], golden_dir: Path = golden.GOLDEN_DIR
) -> tuple[bool, int]:
    """Gate 4, shared format and time-safety rule: see etl/golden.py (module docstring).

    Returns (ok, number of golden files); 0 files is the only case --pending-golden-allowed
    downgrades to a WARN. A broken set (missing manifest, deleted or renamed file) always fails.
    """
    ok, messages, _, total = golden.gate_ok(normalized, golden_dir)
    for message in messages:
        print(message)
    return ok, total


def gate_null_range(normalized: list[dict], spec: dict) -> bool:
    """Per-column null ratio and numeric bounds."""
    ok = True
    n = len(normalized)
    for col, rule in spec["normalized_columns"].items():
        values = [r[col] for r in normalized]
        nulls = sum(v is None for v in values)
        ratio = nulls / n if n else 1.0
        if ratio > rule["max_null_ratio"]:
            ok = False
            print(f"  {col}: null ratio {ratio:.3f} > {rule['max_null_ratio']}")
        lo, hi = rule["min"], rule["max"]
        for v in values:
            if v is not None and not (lo <= v <= hi):
                ok = False
                print(f"  {col}: out of range {v} (not in [{lo}, {hi}])")
                break
        print(f"  {col}: nulls={nulls}/{n} ratio={ratio:.3f}")
    return ok


def gate_diff_budget(normalized: list[dict]) -> bool:
    print(f"  rows={len(normalized)} budget={DIFF_BUDGET_ROWS}")
    return len(normalized) <= DIFF_BUDGET_ROWS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", required=True, help="raw JSON from fetch.py")
    parser.add_argument(
        "--normalized", required=True, help="normalized.jsonl from transform.py"
    )
    parser.add_argument(
        "--previous-rows", type=int, default=None, help="previous snapshot row count"
    )
    parser.add_argument("--golden-dir", default=str(golden.GOLDEN_DIR))
    parser.add_argument(
        "--pending-golden-allowed",
        action="store_true",
        help="scaffold only: treat missing golden files as WARN instead of FAIL",
    )
    args = parser.parse_args()

    spec = yaml.safe_load((SOURCE / "source.yaml").read_text())
    raw = json.loads(Path(args.raw).read_text())
    normalized = load_rows(Path(args.normalized))

    results = {
        "1-schema": gate_schema(raw, spec),
        "2-volume": gate_volume(raw, args.previous_rows),
        "3-freshness": gate_freshness(raw, spec["gates"]["freshness_max_lag_days"]),
        "5-null-range": gate_null_range(normalized, spec),
        "6-diff-budget": gate_diff_budget(normalized),
    }
    golden_ok, golden_total = gate_golden(normalized, Path(args.golden_dir))
    results["4-golden"] = golden_ok
    results = {  # keep the printed gate order 1..6
        name: results[name]
        for name in (
            "1-schema",
            "2-volume",
            "3-freshness",
            "4-golden",
            "5-null-range",
            "6-diff-budget",
        )
    }
    failed = False
    for name, ok in results.items():
        if (
            not ok
            and name == "4-golden"
            and args.pending_golden_allowed
            and golden_total == 0
        ):
            print(f"WARN {name} (pending, allowed by flag)")
            continue
        print(f"{'PASS' if ok else 'FAIL'} {name}")
        failed = failed or not ok
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
