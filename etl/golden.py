#!/usr/bin/env python3
"""Golden files for gate 4: one file per (station, date) under sources/noaa-ghcn/golden/.

Format (the ONLY format; validate.py gate_golden and etl/tests/test_golden.py both use it):
  golden/<STATION>_<YYYY-MM-DD>.json = {"raw_row": {...}, "expected": {...normalized row...}}
  golden/manifest.json = provenance of the capture (URL, fetch UTC time, payload sha256, run id).
Golden files are produced by `python etl/golden.py capture` from fetched bytes, never typed
or hand-edited, and stay PENDING-OWNER-APPROVAL until the owner approves them.

Time safety (the nightly fetch is a rolling window, end = yesterday UTC, start = end - 30 days):
only golden entities that are present in the normalized output are compared; entities outside
the window are skipped and counted. With the default fetch window this cannot happen: etl/fetch.py
stretches the window back to the oldest golden date (see resolve_window there), so the golden set
does not age out; GOLDEN_MIN_PRESENT stays as the guard against an empty or broken fetch. The gate passes when no present entity differs AND at least
min(GOLDEN_MIN_PRESENT, number of golden files) entities are present. Both counts are printed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GOLDEN_DIR = REPO / "sources" / "noaa-ghcn" / "golden"
ROW_FILE_RE = re.compile(r"^[A-Z0-9]{6,11}_\d{4}-\d{2}-\d{2}\.json$")
MANIFEST = "manifest.json"
GOLDEN_MIN_PRESENT = 3


def row_files(golden_dir: Path = GOLDEN_DIR) -> list[Path]:
    return sorted(p for p in golden_dir.glob("*.json") if ROW_FILE_RE.match(p.name))


def golden_dates(golden_dir: Path = GOLDEN_DIR) -> list[str]:
    """Golden dates (YYYY-MM-DD) sorted ascending, read from the row file names (the source of truth)."""
    return [p.stem.split("_", 1)[1] for p in row_files(golden_dir)]


def load_golden(golden_dir: Path = GOLDEN_DIR) -> list[tuple[str, dict]]:
    """Return [(file name, case)] sorted by file name."""
    return [(p.name, json.loads(p.read_text())) for p in row_files(golden_dir)]


def compare(
    normalized: list[dict], golden_dir: Path = GOLDEN_DIR
) -> tuple[list[str], int, int]:
    """Return (mismatching file names, present count, golden total)."""
    cases = load_golden(golden_dir)
    by_key = {(r.get("station_id"), r.get("date")): r for r in normalized}
    mismatches, present = [], 0
    for name, case in cases:
        want = case["expected"]
        have = by_key.get((want["station_id"], want["date"]))
        if have is None:
            continue  # outside the fetched window: skipped, not a failure
        present += 1
        if have != want:
            mismatches.append(name)
    return mismatches, present, len(cases)


def gate_ok(
    normalized: list[dict], golden_dir: Path = GOLDEN_DIR
) -> tuple[bool, list[str], int, int]:
    """Gate 4 verdict. Returns (ok, messages, present, total)."""
    messages: list[str] = []
    mismatches, present, total = compare(normalized, golden_dir)
    messages += [f"  golden mismatch: {name}" for name in mismatches]
    if total == 0:
        messages.append("  golden files PENDING (owner must approve the first set)")
    needed = min(GOLDEN_MIN_PRESENT, total)
    messages.append(f"  golden present={present}/{total} compared (minimum {needed})")
    if present < needed:
        messages.append(
            f"  too few golden entities inside the fetch window: {present} < {needed}"
        )
    ok = not mismatches and present >= needed
    return ok, messages, present, total


def capture(
    raw_path: Path,
    meta_path: Path,
    dates: list[str],
    out_dir: Path,
    run_id: str | None,
    force: bool,
) -> int:
    """Write one golden file per requested date plus manifest.json, from a real fetch's files."""
    from transform import normalize_row  # etl/ is sys.path[0] for the CLI

    meta = json.loads(meta_path.read_text())
    rows = json.loads(raw_path.read_text())
    by_date = {r["DATE"]: r for r in rows}
    missing = [d for d in dates if d not in by_date]
    if missing:
        print(f"FAIL dates not in raw fetch: {missing}", file=sys.stderr)
        return 1
    existing = row_files(out_dir)
    if (existing or (out_dir / MANIFEST).exists()) and not force:
        print(
            f"FAIL {out_dir} already holds golden files; pass --force to recapture",
            file=sys.stderr,
        )
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for p in existing:
        p.unlink()
    names = []
    for d in dates:
        row = by_date[d]
        name = f"{row['STATION']}_{d}.json"
        case = {"raw_row": row, "expected": normalize_row(row)}
        (out_dir / name).write_text(json.dumps(case, indent=1, sort_keys=True) + "\n")
        names.append(name)
    manifest = {
        "approval": "PENDING-OWNER-APPROVAL",
        "source": "noaa-ghcn",
        "endpoint": meta["endpoint"],
        "fetched_utc": meta["fetched_utc"],
        "http_last_modified": meta.get("http_last_modified"),
        "payload_file": meta["payload_file"],
        "payload_sha256": meta["payload_sha256"],
        "payload_bytes": meta["payload_bytes"],
        "run_id": run_id,
        "generated_by": "python etl/golden.py capture (from fetched bytes; never hand-edited)",
        "generated_utc": dt.datetime.now(dt.UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "window": [meta.get("window_start"), meta.get("window_end")],
        "files": names,
    }
    (out_dir / MANIFEST).write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n"
    )
    print(f"OK wrote {len(names)} golden files + {MANIFEST} -> {out_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    cap = sub.add_parser("capture")
    cap.add_argument(
        "--raw", required=True, help="data/raw/ghcn_daily_*.json from fetch.py"
    )
    cap.add_argument(
        "--meta", required=True, help="matching ghcn_bulk_*.meta.json from fetch.py"
    )
    cap.add_argument("--dates", required=True, help="comma-separated YYYY-MM-DD dates")
    cap.add_argument("--out", default=str(GOLDEN_DIR))
    cap.add_argument(
        "--run-id",
        default=None,
        help="Actions run id when the capture happened on a runner",
    )
    cap.add_argument("--force", action="store_true")
    args = parser.parse_args()
    return capture(
        Path(args.raw),
        Path(args.meta),
        args.dates.split(","),
        Path(args.out),
        args.run_id,
        args.force,
    )


if __name__ == "__main__":
    raise SystemExit(main())
