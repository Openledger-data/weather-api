"""Publish stage tests: dry-run default, report pre-condition, diff-based gate 6, transports.

Every run here goes through RecordingTransports (no network, no git). Rows and reports are
hand-built and clearly SYNTHETIC; the one real-data test is the validate PASS report of the
recorded fixture (etl/tests/fixtures/real_sample_rows.json).
"""

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import common
import publish
import pytest
import validate
from golden import GOLDEN_DIR
from publish import RecordingTransports
from transform import transform

ETL = Path(__file__).resolve().parents[1]
REPO = ETL.parent
TODAY = dt.date(2026, 12, 25)
SPEC = {"gates": {"freshness_max_lag_days": 14, "diff_budget_rows": 90000}}


def make_rows(n: int, start: int = 0, tmax=lambda i: 10.0 + i % 5) -> list[dict]:
    """SYNTHETIC normalized rows, one station, one row per day from 2026-12-10."""
    return [
        {
            "station_id": "USW00094728",
            "date": (dt.date(2026, 12, 10) + dt.timedelta(days=i)).isoformat(),
            "tmax_c": tmax(i),
            "tmin_c": -2.5,
            "prcp_mm": 0.0 if i % 3 else 1.5,
            "attributes": {"TMAX": {"mflag": "", "qflag": "", "sflag": "H", "value": str(1000 + i)}},
        }
        for i in range(start, start + n)
    ]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def rec(path: Path) -> dict:
    return {"path": common.display(path), "sha256": common.sha256_file(path), "bytes": path.stat().st_size}


def stage(base: Path, rows: list[dict], status: str = "PASS") -> tuple[Path, Path]:
    """A normalized file, a raw file and a validate-shaped report for them."""
    base.mkdir(parents=True, exist_ok=True)
    norm, raw = base / "normalized.jsonl", base / "raw.json"
    write_jsonl(norm, rows)
    raw.write_text(json.dumps([{"STATION": "USW00094728", "DATE": r["date"]} for r in rows]))
    report = {
        "schema_version": validate.REPORT_SCHEMA_VERSION,
        "tool": "etl/validate.py",
        "status": status,
        "ok": status == "PASS",
        "generated_utc": "2026-12-25T00:00:00Z",
        "run_date_utc": TODAY.isoformat(),
        "inputs": {
            "raw": rec(raw),
            "normalized": rec(norm),
            "fetch_meta": None,
            "source_yaml": rec(common.SOURCE / "source.yaml"),
        },
        "gates": {},
        "failed_gates": [] if status == "PASS" else ["3-freshness"],
        "newest_date": rows[-1]["date"] if rows else None,
        "lag_days": 11,
        "rows": len(rows),
        "raw_rows": len(rows),
        "volume_override": None,
        "error": None,
    }
    path = base / "validate_report.json"
    path.write_text(json.dumps(report))
    return path, norm


def run(tmp_path: Path, rows: list[dict], previous=None, status="PASS", spec=SPEC, mutate=None):
    report, norm = stage(tmp_path / "in", rows, status)
    if mutate:
        mutate(report, norm)
    transports = RecordingTransports()
    paths = {"out": tmp_path / "snapshot", "publish": tmp_path / "publish", "status": tmp_path / "status"}
    rc = publish.publish(
        report_path=report,
        normalized_path=norm,
        previous=previous,
        out_dir=paths["out"],
        publish_dir=paths["publish"],
        status_dir=paths["status"],
        transports=transports,
        today=TODAY,
        spec=spec,
    )
    return rc, transports, paths


def expected_calls(paths: dict, rows: int, upserts: int, deletes: int) -> list[tuple]:
    calls = [
        ("r2_put", "snapshot/snapshot.sqlite", str(paths["out"] / "snapshot.sqlite")),
        ("r2_put", "snapshot/snapshot_meta.json", str(paths["out"] / "snapshot_meta.json")),
    ]
    if publish.parquet_available():
        calls.append(("r2_put", "snapshot/snapshot.parquet", str(paths["out"] / "snapshot.parquet")))
    status = [common.display(paths["status"] / n) for n in publish.STATUS_FILES]
    return calls + [
        ("d1_execute", publish.D1_BINDING, str(paths["publish"] / "d1_apply.sql")),
        ("healthchecks_ping", "publish"),
        ("heartbeat_commit", status, f"publish: {rows} rows (+{upserts} -{deletes})"),
    ]


def meta_of(paths: dict) -> dict:
    return json.loads((paths["out"] / common.SNAPSHOT_META).read_text())


def assert_negative(transports: RecordingTransports, paths: dict) -> dict:
    """The negative path: only freshness.json (stale), no ping, no R2/D1/heartbeat, one issue."""
    assert [c[0] for c in transports.calls] == ["github_issue_create"]
    assert not paths["out"].exists()
    assert not paths["publish"].exists()
    assert sorted(p.name for p in paths["status"].iterdir()) == ["freshness.json"]
    fresh = json.loads((paths["status"] / "freshness.json").read_text())
    assert fresh["stale"] is True
    assert fresh["published"] is False
    return fresh


# ------------------------------------------------------------------ happy path, diff, artifacts


def test_happy_path_records_exactly_the_expected_calls(tmp_path):
    rows = make_rows(5)
    rc, transports, paths = run(tmp_path, rows)
    assert rc == 0
    assert transports.calls == expected_calls(paths, rows=5, upserts=5, deletes=0)
    meta = meta_of(paths)
    assert meta["rows"] == 5
    assert meta["newest_date"] == rows[-1]["date"]
    assert meta["diff"] == {
        "first_run": True,
        "previous_rows": 0,
        "rows": 5,
        "upserts": 5,
        "deletes": 0,
        "rows_written": 5,
    }
    assert meta["artifacts"][common.SNAPSHOT_SQLITE]["sha256"] == common.sha256_file(
        paths["out"] / common.SNAPSHOT_SQLITE
    )
    # The meta records the sha256 of every other artifact; it cannot contain its own.
    expected_artifacts = [common.SNAPSHOT_SQLITE] + (
        [common.SNAPSHOT_PARQUET] if publish.parquet_available() else []
    )
    assert sorted(meta["artifacts"]) == expected_artifacts
    assert meta["generated_utc"].endswith("Z")
    fresh = json.loads((paths["status"] / "freshness.json").read_text())
    assert fresh["newest_date"] == "2026-12-14"
    assert fresh["lag_days"] == 11
    assert fresh["max_allowed_days"] == 14
    assert fresh["stale"] is False
    last = json.loads((paths["status"] / "last_run.json").read_text())
    assert last["status"] == "published"
    assert last["rows_written"] == 5
    plan = json.loads((paths["publish"] / "plan.json").read_text())
    assert plan["mode"] == "dry-run"
    assert plan["gate_6"] == "PASS"
    assert plan["intended_calls"] == [list(c) for c in transports.calls]


def test_first_run_writes_every_row_and_an_unchanged_rerun_writes_nothing(tmp_path):
    rows = make_rows(7)
    rc, transports, first = run(tmp_path, rows, previous=tmp_path / "no-such-snapshot")
    assert rc == 0
    assert meta_of(first)["diff"] == {
        "first_run": True,
        "previous_rows": 0,
        "rows": 7,
        "upserts": 7,
        "deletes": 0,
        "rows_written": 7,
    }
    sql = (first["publish"] / "d1_apply.sql").read_text()
    assert sql.count("INSERT INTO weather_daily") == 1
    assert "DELETE FROM" not in sql
    assert transports.calls == expected_calls(first, rows=7, upserts=7, deletes=0)

    rc, _, second = run(tmp_path / "again", rows, previous=first["out"])
    assert rc == 0
    assert meta_of(second)["diff"] == {
        "first_run": False,
        "previous_rows": 7,
        "rows": 7,
        "upserts": 0,
        "deletes": 0,
        "rows_written": 0,
    }
    assert "INSERT INTO" not in (second["publish"] / "d1_apply.sql").read_text()
    assert meta_of(second)["artifacts"][common.SNAPSHOT_SQLITE]["sha256"] == meta_of(first)["artifacts"][
        common.SNAPSHOT_SQLITE
    ]["sha256"]


def test_diff_counts_changed_new_and_deleted_rows_and_the_sql_replays_them(tmp_path):
    rows = make_rows(6)
    rc, _, first = run(tmp_path, rows)
    assert rc == 0

    rows[1]["tmax_c"] = 33.3
    rows[1]["attributes"] = {"TMAX": {"qflag": "S", "value": "333", "mflag": "", "sflag": "H"}}
    rows[4]["prcp_mm"] = 12.0
    # same content as before, only the key order differs: NOT a write
    rows[0]["attributes"] = {"TMAX": {"value": "1000", "sflag": "H", "qflag": "", "mflag": ""}}
    candidate = [rows[0], rows[1], rows[3], rows[4], rows[5], *make_rows(1, start=6)]  # row 2 is gone

    rc, transports, second = run(tmp_path / "second", candidate, previous=first["out"])
    assert rc == 0
    assert meta_of(second)["diff"] == {
        "first_run": False,
        "previous_rows": 6,
        "rows": 6,
        "upserts": 3,
        "deletes": 1,
        "rows_written": 4,
    }
    assert transports.calls == expected_calls(second, rows=6, upserts=3, deletes=1)

    # The D1 batch alone, applied with plain sqlite3 to a copy of the previous snapshot,
    # must produce exactly the new snapshot.
    applied = tmp_path / "applied.sqlite"
    shutil.copy(first["out"] / common.SNAPSHOT_SQLITE, applied)
    with closing(sqlite3.connect(applied)) as conn:
        conn.executescript((second["publish"] / "d1_apply.sql").read_text())
        conn.commit()
        got = conn.execute("SELECT * FROM weather_daily ORDER BY date").fetchall()
    with closing(sqlite3.connect(second["out"] / common.SNAPSHOT_SQLITE)) as conn:
        want = conn.execute("SELECT * FROM weather_daily ORDER BY date").fetchall()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        indexes = sorted(r[1] for r in conn.execute("PRAGMA index_list(weather_daily)"))
    assert got == want
    assert len(want) == 6
    assert version == publish.SNAPSHOT_SCHEMA_VERSION
    assert "weather_daily_date_idx" in indexes
    assert "weather_daily_station_idx" in indexes


def test_upsert_statement_is_the_one_in_the_sql_file():
    lines = publish.SCHEMA_SQL.read_text().splitlines()
    begin, end = lines.index("-- UPSERT TEMPLATE BEGIN"), lines.index("-- UPSERT TEMPLATE END")
    statement = " ".join(
        line.removeprefix("-- ").strip()
        for line in lines[begin + 1 : end]
        if line.removeprefix("-- ")
        .strip()
        .startswith(("INSERT INTO", "ON CONFLICT", "tmax_c", "tmin_c", "prcp_mm", "attributes"))
    )
    assert " ".join(statement.split()) == publish.UPSERT_SQL.format(values="(...)")


def test_sql_literals_are_quoted_and_non_finite_numbers_are_refused():
    assert publish.sql_literal(None) == "NULL"
    assert publish.sql_literal("a'b") == "'a''b'"
    assert publish.sql_literal(13.9) == "13.9"
    for bad in (float("nan"), float("inf"), True, [1]):
        try:
            publish.sql_literal(bad)
        except (TypeError, ValueError):
            pass
        else:
            raise AssertionError(f"{bad!r} was accepted")


# ------------------------------------------------------------------ refusals


def test_refuses_a_missing_report(tmp_path):
    rc, transports, paths = run(tmp_path, make_rows(3), mutate=lambda report, norm: report.unlink())
    assert rc == 1
    assert_negative(transports, paths)
    assert "validate report missing" in transports.calls[0][1]


def test_refuses_a_stale_report_even_when_every_sha_still_matches(tmp_path):
    def age_input(report, norm):
        newer = report.stat().st_mtime_ns + 2_000_000_000
        os.utime(norm, ns=(newer, newer))

    rc, transports, paths = run(tmp_path, make_rows(3), mutate=age_input)
    assert rc == 1
    assert_negative(transports, paths)
    assert "older than its input normalized" in transports.calls[0][2]


def test_refuses_a_changed_input_sha(tmp_path):
    def rewrite(norm_rows):
        return lambda report, norm: write_jsonl(norm, norm_rows)

    original = make_rows(3)
    changed = make_rows(3, tmax=lambda i: 1.0)  # same row count, other values
    rc, transports, paths = run(tmp_path, original, mutate=rewrite(changed))
    assert rc == 1
    assert_negative(transports, paths)
    assert "changed since validate" in transports.calls[0][2]


def test_refuses_a_report_for_another_normalized_file(tmp_path):
    report, norm = stage(tmp_path / "in", make_rows(3))
    other = tmp_path / "other.jsonl"
    shutil.copy(norm, other)
    transports = RecordingTransports()
    paths = {"out": tmp_path / "snapshot", "publish": tmp_path / "publish", "status": tmp_path / "status"}
    rc = publish.publish(
        report_path=report,
        normalized_path=other,
        previous=None,
        out_dir=paths["out"],
        publish_dir=paths["publish"],
        status_dir=paths["status"],
        transports=transports,
        today=TODAY,
        spec=SPEC,
    )
    assert rc == 1
    assert_negative(transports, paths)
    assert "is not the file the report validated" in transports.calls[0][2]


@pytest.mark.parametrize("status", ["FAIL", "WARN"])
def test_negative_path_on_a_non_pass_verdict(tmp_path, status):
    rc, transports, paths = run(tmp_path, make_rows(3), status=status)
    assert rc == 1
    fresh = assert_negative(transports, paths)
    assert fresh["newest_date"] == "2026-12-12"
    assert f"verdict is {status!r}, not PASS" in transports.calls[0][2]


def test_gate6_fails_on_an_over_budget_diff(tmp_path):
    spec = {"gates": {"freshness_max_lag_days": 14, "diff_budget_rows": 10}}
    rows = make_rows(12)
    rc, transports, paths = run(tmp_path, rows, spec=spec)  # first run: 12 rows, budget 10
    assert rc == 1
    assert_negative(transports, paths)
    assert "gate 6: rows_written 12 exceeds the budget 10" in transports.calls[0][2]

    budget = common.diff_budget_rows(common.load_spec())
    assert budget == 90000  # the real number comes from sources/noaa-ghcn/source.yaml
    assert publish.gate_diff_budget(90000, budget) is True
    assert publish.gate_diff_budget(90001, budget) is False


def test_unsound_previous_snapshot_is_refused(tmp_path):
    broken = tmp_path / "previous"
    broken.mkdir()
    (broken / common.SNAPSHOT_META).write_text(json.dumps({"rows": 3, "artifacts": {}}))
    rc, transports, paths = run(tmp_path, make_rows(3), previous=broken)
    assert rc == 1
    assert_negative(transports, paths)
    assert "previous snapshot" in transports.calls[0][2]


def test_parquet_is_written_only_when_pyarrow_is_importable(tmp_path):
    rc, _, paths = run(tmp_path, make_rows(3))
    assert rc == 0
    assert (paths["out"] / common.SNAPSHOT_PARQUET).exists() is publish.parquet_available()
    assert (common.SNAPSHOT_PARQUET in meta_of(paths)["artifacts"]) is publish.parquet_available()


# ------------------------------------------------------------------ dry-run default


def _tree(root: Path) -> set[str]:
    return {
        str(p)
        for p in root.rglob("*")
        if p.is_file() and not {"__pycache__", ".pytest_cache", ".ruff_cache"} & set(p.parts)
    }


def test_cli_default_writes_nothing_outside_the_output_dirs(tmp_path):
    report, norm = stage(tmp_path / "in", make_rows(4))
    home = tmp_path / "elsewhere"  # the CLI runs from another directory entirely
    home.mkdir()
    data, status = tmp_path / "out-data", tmp_path / "out-status"
    env = {**os.environ, "ETL_DATA_DIR": str(data), "ETL_STATUS_DIR": str(status)}
    before = _tree(REPO)
    proc = subprocess.run(
        [sys.executable, str(ETL / "publish.py"), "--report", str(report), "--normalized", str(norm)],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "DRY-RUN: 0 remote calls made" in proc.stdout
    assert "PASS 6-diff-budget rows_written=4 budget=90000" in proc.stdout
    created = sorted(str(p) for p in data.rglob("*") if p.is_file()) + sorted(
        str(p) for p in status.rglob("*") if p.is_file()
    )
    created = [p.replace(str(tmp_path) + "/", "") for p in created if not p.endswith(".parquet")]
    assert created == [
        "out-data/publish/d1_apply.sql",
        "out-data/publish/plan.json",
        "out-data/snapshot/snapshot.sqlite",
        "out-data/snapshot/snapshot_meta.json",
        "out-status/freshness.json",
        "out-status/last_run.json",
    ]
    assert _tree(REPO) == before  # the checkout itself is untouched


# ------------------------------------------------------------------ real validate report -> publish


def test_publish_accepts_a_real_validate_pass_report(tmp_path):
    raw_rows = json.loads((ETL / "tests" / "fixtures" / "real_sample_rows.json").read_text())["raw_rows"]
    raw, norm = tmp_path / "raw.json", tmp_path / "normalized.jsonl"
    raw.write_text(json.dumps(raw_rows))
    write_jsonl(norm, transform(raw_rows))
    report = tmp_path / common.REPORT_NAME
    today = dt.date(2026, 12, 24)
    assert validate.run(raw, norm, previous=None, golden_dir=GOLDEN_DIR, report_path=report, today=today) == 0
    transports = RecordingTransports()
    paths = {"out": tmp_path / "snapshot", "publish": tmp_path / "publish", "status": tmp_path / "status"}
    rc = publish.publish(
        report_path=report,
        normalized_path=norm,
        previous=None,
        out_dir=paths["out"],
        publish_dir=paths["publish"],
        status_dir=paths["status"],
        transports=transports,
        today=today,
    )
    assert rc == 0
    assert transports.calls == expected_calls(paths, rows=len(raw_rows), upserts=len(raw_rows), deletes=0)
    fresh = json.loads((paths["status"] / "freshness.json").read_text())
    assert fresh["newest_date"] == "2026-12-16"
    assert fresh["lag_days"] == 8
    assert fresh["stale"] is False

    # The same report, then a tampered normalized file: publish must refuse.
    write_jsonl(norm, transform(raw_rows[:-1]))
    assert publish.publish(
        report_path=report,
        normalized_path=norm,
        previous=None,
        out_dir=tmp_path / "snapshot2",
        publish_dir=tmp_path / "publish2",
        status_dir=tmp_path / "status2",
        transports=RecordingTransports(),
        today=today,
    ) == 1
