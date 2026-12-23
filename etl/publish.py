#!/usr/bin/env python3
"""Publish a snapshot: data/normalized/normalized.jsonl -> data/snapshot/ (sqlite, parquet).

Placeholder. SQLite uses the stdlib; parquet is written only if pyarrow is
installed. Callers must run etl/validate.py successfully BEFORE this script:
a failed gate keeps the last good snapshot (plan §3.3).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = REPO / "data" / "snapshot"

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS daily (
    station_id TEXT NOT NULL,
    date TEXT NOT NULL,
    tmax_c REAL,
    tmin_c REAL,
    prcp_mm REAL,
    attributes TEXT,
    PRIMARY KEY (station_id, date)
)
"""


def show(path: Path) -> str:
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_sqlite(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(out) as conn:
        conn.execute(CREATE_SQL)
        conn.execute("DELETE FROM daily")
        conn.executemany(
            "INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?)",
            [
                (
                    r["station_id"],
                    r["date"],
                    r["tmax_c"],
                    r["tmin_c"],
                    r["prcp_mm"],
                    json.dumps(r.get("attributes"), separators=(",", ":")),
                )
                for r in rows
            ],
        )
    print(f"OK sqlite {len(rows)} rows -> {show(out)}")


def write_parquet(rows: list[dict], out: Path) -> None:
    try:
        import pyarrow as pa  # guarded: optional dependency
        import pyarrow.parquet as pq
    except ImportError:
        print("SKIP parquet (pyarrow not installed)")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(
        [
            {
                "station_id": r["station_id"],
                "date": r["date"],
                "tmax_c": r["tmax_c"],
                "tmin_c": r["tmin_c"],
                "prcp_mm": r["prcp_mm"],
            }
            for r in rows
        ]
    )
    pq.write_table(table, out)
    print(f"OK parquet {len(rows)} rows -> {show(out)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--normalized", default=str(REPO / "data" / "normalized" / "normalized.jsonl"))
    args = parser.parse_args()
    src = Path(args.normalized)
    if not src.exists():
        print(f"FAIL missing {src}", file=sys.stderr)
        return 1
    rows = load_rows(src)
    write_sqlite(rows, SNAPSHOT_DIR / "weather.sqlite")
    write_parquet(rows, SNAPSHOT_DIR / "daily.parquet")
    print(f"OK snapshot written ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
