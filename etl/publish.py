#!/usr/bin/env python3
"""Publish a validated run (plan §3.3): normalized.jsonl -> snapshot + diff-based apply plan.

DRY-RUN BY DEFAULT. Without any flag this script makes no network call and writes only inside
its local output directories (snapshot, publish, status). Every side effect of a real publish
(R2 put, D1 execute, Healthchecks ping, GitHub issue, heartbeat git commit) goes through an
injectable Transports object. The default RecordingTransports appends each intended call to
<publish-dir>/plan.json and performs nothing. No real transport is implemented yet: enabling
one is an owner decision (etl/RUNBOOK.md).

Publish is REFUSED unless the validate report (data/validate_report.json) exists, is fresh (not
older than any input it records), says PASS and every sha256 it records still matches the file
on disk. A refused run writes status/freshness.json (stale=true) only: no snapshot, no R2 or
D1 call, no ping, and one requested issue.

Diff-based plan: the candidate rows are compared with the previous snapshot (snapshot_meta.json
+ snapshot.sqlite in --previous). rows_written = upserts + deletes, and gate 6 here compares
that REAL count against gates.diff_budget_rows in sources/noaa-ghcn/source.yaml. A first run
(no previous snapshot) writes every row and has to stay under the budget as well.

Artifacts: <out>/snapshot.sqlite (stdlib sqlite3, the schema of etl/sql/d1_weather.sql),
<out>/snapshot_meta.json (rows, newest_date, generated_utc, sha256 of each artifact),
<out>/snapshot.parquet only when pyarrow is already importable, <publish-dir>/d1_apply.sql
(batched upserts, then deletes), <publish-dir>/plan.json, status/last_run.json,
status/freshness.json (newest_date, lag_days, max allowed days, stale).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import math
import os
import sqlite3
from pathlib import Path
from typing import Protocol

import common
import validate

REPO = common.REPO
SCHEMA_SQL = REPO / "etl" / "sql" / "d1_weather.sql"
TABLE = "weather_daily"
KEYS = ("station_id", "date")
COLUMNS = (*KEYS, "tmax_c", "tmin_c", "prcp_mm", "attributes")
CORE = ("tmax_c", "tmin_c", "prcp_mm")
SNAPSHOT_SCHEMA_VERSION = 1  # PRAGMA user_version of the snapshot (= layout of d1_weather.sql)
D1_APPLY = "d1_apply.sql"
PLAN_NAME = "plan.json"
LAST_RUN = "last_run.json"
FRESHNESS = "freshness.json"
R2_PREFIX = "snapshot"
D1_BINDING = "DB"  # placeholder until worker/wrangler.toml binds the D1 database
HEALTHCHECKS_CHECK = "publish"
UPSERT_ROWS_PER_STATEMENT = 25  # keeps every D1 statement far below its size limit
DELETE_KEYS_PER_STATEMENT = 100
STATUS_FILES = (LAST_RUN, FRESHNESS)


# --------------------------------------------------------------------------- helpers


def attributes_text(value) -> str:
    """Canonical compact JSON with sorted keys: a row carries a dict, sqlite stores this text."""
    obj = json.loads(value) if isinstance(value, str) else value
    if not isinstance(obj, dict):
        raise TypeError(f"attributes is not an object: {type(obj).__name__}")
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def canon(row: dict) -> tuple:
    """A row as the tuple stored in the snapshot (COLUMNS order, attributes canonical)."""
    return (
        row["station_id"],
        row["date"],
        row["tmax_c"],
        row["tmin_c"],
        row["prcp_mm"],
        attributes_text(row["attributes"]),
    )


def newest_date(rows: list[dict]) -> str | None:
    """The newest date with at least one non-null TMAX/TMIN/PRCP (same rule as validate.py)."""
    dates = [r["date"] for r in rows if any(r.get(c) is not None for c in CORE)]
    return max(dates) if dates else None


def record(path: Path) -> dict:
    return {"path": common.display(path), "sha256": common.sha256_file(path), "bytes": path.stat().st_size}


# --------------------------------------------------------------------------- report


def check_report(report_path: Path) -> tuple[dict | None, list[str]]:
    """The publish pre-condition. Returns (report, reasons); no reasons = publishable.

    A report that cannot be read is a missing report. Every recorded input must still exist
    with the recorded sha256, and the report file must not be older than any of them.
    """
    try:
        report = json.loads(report_path.read_text())
    except (OSError, ValueError) as exc:
        return None, [f"validate report missing or unreadable: {report_path} ({type(exc).__name__})"]
    if not isinstance(report, dict):
        return None, ["validate report is not a JSON object"]
    reasons: list[str] = []
    if report.get("schema_version") != validate.REPORT_SCHEMA_VERSION:
        reasons.append(
            f"validate report schema_version {report.get('schema_version')!r} is not "
            f"{validate.REPORT_SCHEMA_VERSION}"
        )
    status = report.get("status")
    if status != "PASS" or report.get("ok") is not True:
        reasons.append(
            f"validate report verdict is {status!r}, not PASS "
            f"(failed gates: {', '.join(report.get('failed_gates') or []) or 'none listed'})"
        )
    inputs = report.get("inputs")
    if not isinstance(inputs, dict) or not isinstance(inputs.get("normalized"), dict):
        reasons.append("validate report records no normalized input")
        inputs = {}
    report_mtime = report_path.stat().st_mtime_ns
    for name, rec in inputs.items():
        if not isinstance(rec, dict):
            continue  # None = an optional input that was absent
        try:
            path = common.locate(rec["path"])
        except (KeyError, TypeError):
            reasons.append(f"validate report input {name} has no path")
            continue
        if not path.is_file():
            reasons.append(f"validate report input {name} is missing: {rec['path']}")
            continue
        if common.sha256_file(path) != rec.get("sha256"):
            reasons.append(f"validate report input {name} changed since validate: {rec['path']}")
        if report_mtime < path.stat().st_mtime_ns:
            reasons.append(f"validate report is older than its input {name}: {rec['path']}")
    return report, reasons


# --------------------------------------------------------------------------- diff


def load_previous(previous: Path | None) -> tuple[dict[tuple, tuple], bool]:
    """Rows of the previous snapshot keyed by (station_id, date), and whether it is a first run.

    A first run is no directory, or one holding neither snapshot_meta.json nor snapshot.sqlite.
    Anything else has to be a sound snapshot (validate.previous_row_count) and fails closed.
    """
    if previous is None:
        return {}, True
    meta, db = previous / common.SNAPSHOT_META, previous / common.SNAPSHOT_SQLITE
    if not meta.exists() and not db.exists():
        return {}, True
    validate.previous_row_count(previous)  # ValueError when unsound
    with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
        stored = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM {TABLE}").fetchall()
    table = {(r[0], r[1]): (*r[:5], attributes_text(r[5])) for r in stored}
    return table, False


class Plan:
    """The diff of the candidate rows against the previous snapshot."""

    def __init__(self, rows: list[dict], previous: Path | None):
        before, self.first_run = load_previous(previous)
        self.previous_rows = len(before)
        self.rows = len(rows)
        self.after = {(r["station_id"], r["date"]): canon(r) for r in rows}
        self.upsert_keys = sorted(k for k, v in self.after.items() if before.get(k) != v)
        self.delete_keys = sorted(k for k in before if k not in self.after)

    @property
    def rows_written(self) -> int:
        """Gate 6 counts the REAL writes: upserts + deletes."""
        return len(self.upsert_keys) + len(self.delete_keys)

    def summary(self) -> dict:
        return {
            "first_run": self.first_run,
            "previous_rows": self.previous_rows,
            "rows": self.rows,
            "upserts": len(self.upsert_keys),
            "deletes": len(self.delete_keys),
            "rows_written": self.rows_written,
        }


def gate_diff_budget(rows_written: int, budget: int) -> bool:
    """Gate 6 on the real count: upserts + deletes must not exceed gates.diff_budget_rows."""
    ok = rows_written <= budget
    print(f"{'PASS' if ok else 'FAIL'} 6-diff-budget rows_written={rows_written} budget={budget}")
    return ok


# --------------------------------------------------------------------------- artifacts


def build_snapshot(rows: list[dict], out_dir: Path) -> Path:
    """Write snapshot.sqlite from the candidate rows (temp file + os.replace; never half a file)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / common.SNAPSHOT_SQLITE
    tmp = out_dir / (common.SNAPSHOT_SQLITE + ".tmp")
    tmp.unlink(missing_ok=True)
    with contextlib.closing(sqlite3.connect(tmp)) as conn:
        conn.executescript(SCHEMA_SQL.read_text())
        conn.executemany(
            f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) VALUES (?, ?, ?, ?, ?, ?)",
            [canon(r) for r in rows],
        )
        conn.execute(f"PRAGMA user_version = {SNAPSHOT_SCHEMA_VERSION}")
        conn.commit()
    os.replace(tmp, target)
    return target


def parquet_available() -> bool:
    try:
        import pyarrow  # noqa: F401 - availability probe
    except ImportError:
        return False
    return True


def build_parquet(rows: list[dict], out_dir: Path) -> Path | None:
    """snapshot.parquet, only when pyarrow is already importable (never a new dependency)."""
    if not parquet_available():
        print("SKIP parquet (pyarrow not installed)")
        return None
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pa.Table.from_pylist(
        [{**{c: r[c] for c in COLUMNS[:5]}, "attributes": attributes_text(r["attributes"])} for r in rows]
    )
    target = out_dir / common.SNAPSHOT_PARQUET
    pq.write_table(table, target)
    return target


def sql_literal(value) -> str:
    """One SQL literal; strings are quoted SQLite-style, nulls are NULL, non-finite numbers refuse."""
    if value is None:
        return "NULL"
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(f"not a SQL value: {type(value).__name__}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("NaN and infinity are not publishable")
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return repr(value)


UPSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) VALUES {{values}} "
    f"ON CONFLICT(station_id, date) DO UPDATE SET "
    + ", ".join(f"{c} = excluded.{c}" for c in COLUMNS[2:])
)


def d1_apply_sql(rows: list[dict], plan: Plan) -> str:
    """The D1 batch: batched upserts (same statement as etl/sql/d1_weather.sql), then deletes."""
    statements = [f"-- etl/publish.py {common.iso(common.now_utc())}: apply the diff on {TABLE}"]
    upserts = [plan.after[k] for k in plan.upsert_keys]
    for i in range(0, len(upserts), UPSERT_ROWS_PER_STATEMENT):
        values = ", ".join(
            "(" + ", ".join(sql_literal(v) for v in row) + ")"
            for row in upserts[i : i + UPSERT_ROWS_PER_STATEMENT]
        )
        statements.append(UPSERT_SQL.format(values=values) + ";")
    for i in range(0, len(plan.delete_keys), DELETE_KEYS_PER_STATEMENT):
        keys = ", ".join(
            f"({sql_literal(s)}, {sql_literal(d)})" for s, d in plan.delete_keys[i : i + DELETE_KEYS_PER_STATEMENT]
        )
        statements.append(f"DELETE FROM {TABLE} WHERE (station_id, date) IN ({keys});")
    return "\n".join(statements) + "\n"


# --------------------------------------------------------------------------- transports


class Transports(Protocol):
    """The five side effects of a real publish. Publish never touches a network or git directly."""

    def r2_put(self, key: str, path: Path) -> None: ...

    def d1_execute(self, binding: str, sql_path: Path) -> None: ...

    def healthchecks_ping(self, check: str) -> None: ...

    def github_issue_create(self, title: str, body: str) -> None: ...

    def heartbeat_commit(self, paths: list[str], message: str) -> None: ...


class RecordingTransports:
    """The default: records every intended call as a tuple and performs nothing (dry-run)."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def r2_put(self, key: str, path: Path) -> None:
        self.calls.append(("r2_put", key, str(path)))

    def d1_execute(self, binding: str, sql_path: Path) -> None:
        self.calls.append(("d1_execute", binding, str(sql_path)))

    def healthchecks_ping(self, check: str) -> None:
        self.calls.append(("healthchecks_ping", check))

    def github_issue_create(self, title: str, body: str) -> None:
        self.calls.append(("github_issue_create", title, body))

    def heartbeat_commit(self, paths: list[str], message: str) -> None:
        self.calls.append(("heartbeat_commit", list(paths), message))


# --------------------------------------------------------------------------- publish


def publish(
    *,
    report_path: Path,
    normalized_path: Path,
    previous: Path | None,
    out_dir: Path,
    publish_dir: Path,
    status_dir: Path,
    transports: Transports | None = None,
    today: dt.date | None = None,
    spec: dict | None = None,
) -> int:
    """Run the publish stage in dry-run mode. Returns 0 when the plan was produced, 1 when refused."""
    transports = transports if transports is not None else RecordingTransports()
    report_path, normalized_path = Path(report_path).resolve(), Path(normalized_path).resolve()
    today = today or dt.datetime.now(dt.UTC).date()
    spec = spec if spec is not None else common.load_spec()
    max_lag = spec["gates"]["freshness_max_lag_days"]
    budget = common.diff_budget_rows(spec)

    def refuse(reasons: list[str], newest: str | None) -> int:
        """Negative path: nothing is published; one status file and one requested issue."""
        for reason in reasons:
            print(f"REFUSE {reason}")
        common.write_json(
            status_dir / FRESHNESS,
            {
                "generated_utc": common.iso(common.now_utc()),
                "newest_date": newest,
                "lag_days": (today - dt.date.fromisoformat(newest)).days if newest else None,
                "max_allowed_days": max_lag,
                "stale": True,
                "published": False,
                "reasons": reasons,
            },
        )
        transports.github_issue_create(
            f"weather-api publish refused: {reasons[0]}",
            "\n".join(f"- {reason}" for reason in reasons),
        )
        print(
            f"FAIL publish refused ({len(reasons)} reason(s)): no snapshot written, no R2/D1 call, "
            "no ping; freshness.json stale=true; issue requested"
        )
        return 1

    report, reasons = check_report(report_path)
    rows: list[dict] = []
    if not reasons:
        assert report is not None
        if common.locate(report["inputs"]["normalized"]["path"]) != normalized_path:
            reasons.append(
                f"--normalized {common.display(normalized_path)} is not the file the report validated "
                f"({report['inputs']['normalized']['path']})"
            )
        else:
            try:
                rows = common.load_rows(normalized_path)
            except (OSError, ValueError) as exc:
                reasons.append(f"cannot read the normalized rows: {type(exc).__name__}: {exc}")
            if len(rows) != report.get("rows"):
                reasons.append(
                    f"normalized has {len(rows)} rows, the validate report recorded {report.get('rows')}"
                )
    if reasons:
        return refuse(reasons, (report or {}).get("newest_date"))

    try:
        keys = {(r["station_id"], r["date"]) for r in rows}
        if len(keys) != len(rows):
            raise ValueError(f"{len(rows) - len(keys)} duplicate station/date key(s) in the normalized rows")
        plan = Plan(rows, previous)
    except (KeyError, TypeError, ValueError) as exc:
        return refuse([f"cannot plan this run: {type(exc).__name__}: {exc}"], newest_date(rows))
    print(
        f"OK diff previous_rows={plan.previous_rows} upserts={len(plan.upsert_keys)} "
        f"deletes={len(plan.delete_keys)} rows_written={plan.rows_written} "
        f"first_run={plan.first_run}"
    )
    if not gate_diff_budget(plan.rows_written, budget):
        return refuse(
            [f"gate 6: rows_written {plan.rows_written} exceeds the budget {budget}"], newest_date(rows)
        )

    newest = newest_date(rows)
    generated = common.iso(common.now_utc())
    sqlite_path = build_snapshot(rows, out_dir)
    artifacts = {common.SNAPSHOT_SQLITE: record(sqlite_path)}
    parquet_path = build_parquet(rows, out_dir)
    if parquet_path is not None:
        artifacts[common.SNAPSHOT_PARQUET] = record(parquet_path)
    meta = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "rows": len(rows),
        "newest_date": newest,
        "generated_utc": generated,
        "artifacts": artifacts,
        "diff": plan.summary(),
        "diff_budget_rows": budget,
        "report": {"path": common.display(report_path), **{k: report[k] for k in ("generated_utc", "status")}},
    }
    meta_path = out_dir / common.SNAPSHOT_META
    common.write_json(meta_path, meta)
    artifacts[common.SNAPSHOT_META] = record(meta_path)
    print(f"OK snapshot {len(rows)} rows -> {common.display(sqlite_path)} (sha256 {artifacts[common.SNAPSHOT_SQLITE]['sha256'][:12]}...)")

    publish_dir.mkdir(parents=True, exist_ok=True)
    apply_sql = publish_dir / D1_APPLY
    common.write_text_atomic(apply_sql, d1_apply_sql(rows, plan))
    print(
        f"OK d1 apply -> {common.display(apply_sql)} "
        f"({len(plan.upsert_keys)} upsert(s), {len(plan.delete_keys)} delete(s))"
    )

    lag = (today - dt.date.fromisoformat(newest)).days if newest else None
    stale = lag is None or lag > max_lag
    status_paths = [status_dir / name for name in STATUS_FILES]
    common.write_json(
        status_dir / FRESHNESS,
        {
            "generated_utc": generated,
            "newest_date": newest,
            "lag_days": lag,
            "max_allowed_days": max_lag,
            "stale": stale,
            "published": True,
        },
    )
    common.write_json(
        status_dir / LAST_RUN,
        {
            "generated_utc": generated,
            "status": "published",
            "mode": "dry-run",
            "rows": len(rows),
            **plan.summary(),
            "diff_budget_rows": budget,
            "newest_date": newest,
            "report_generated_utc": report["generated_utc"],
            "snapshot_sha256": artifacts[common.SNAPSHOT_SQLITE]["sha256"],
        },
    )

    # Every side effect goes through the transports, in this order.
    for name in (common.SNAPSHOT_SQLITE, common.SNAPSHOT_PARQUET, common.SNAPSHOT_META):
        if name in artifacts:
            transports.r2_put(f"{R2_PREFIX}/{name}", out_dir / name)
    transports.d1_execute(D1_BINDING, apply_sql)
    transports.healthchecks_ping(HEALTHCHECKS_CHECK)
    message = f"publish: {len(rows)} rows (+{len(plan.upsert_keys)} -{len(plan.delete_keys)})"
    transports.heartbeat_commit([common.display(p) for p in status_paths], message)

    common.write_json(
        publish_dir / PLAN_NAME,
        {
            "generated_utc": generated,
            "mode": "dry-run",
            "artifacts": artifacts,
            "diff": plan.summary(),
            "diff_budget_rows": budget,
            "gate_6": "PASS",
            "newest_date": newest,
            "lag_days": lag,
            "stale": stale,
            "intended_calls": list(getattr(transports, "calls", [])),
        },
    )
    print(
        f"OK status -> {', '.join(common.display(p) for p in status_paths)} "
        f"(newest={newest} lag={lag}d max={max_lag}d stale={stale})"
    )
    print(
        f"DRY-RUN: 0 remote calls made; intended calls recorded -> "
        f"{common.display(publish_dir / PLAN_NAME)}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    data = common.data_dir()
    snapshot = str(data / common.SNAPSHOT_DIRNAME)
    parser.add_argument("--report", default=str(data / common.REPORT_NAME), help="output of etl/validate.py")
    parser.add_argument(
        "--normalized", default=str(data / "normalized" / "normalized.jsonl")
    )
    parser.add_argument(
        "--previous",
        default=snapshot,
        help="previous snapshot directory; 'none' = first run",
    )
    parser.add_argument("--out", default=snapshot, help="where the new snapshot is written")
    parser.add_argument("--publish-dir", default=str(data / common.PUBLISH_DIRNAME))
    args = parser.parse_args()
    return publish(
        report_path=Path(args.report).resolve(),
        normalized_path=Path(args.normalized).resolve(),
        previous=None if args.previous == "none" else Path(args.previous).resolve(),
        out_dir=Path(args.out).resolve(),
        publish_dir=Path(args.publish_dir).resolve(),
        status_dir=common.status_dir(),
    )


if __name__ == "__main__":
    raise SystemExit(main())
