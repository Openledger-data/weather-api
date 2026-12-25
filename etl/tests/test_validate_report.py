"""Tests for the machine-readable verdict of etl/validate.py (data/validate_report.json).

The report is what etl/publish.py trusts: it has to say FAIL whenever a gate fails, record
every input with its sha256, and exist even when an input cannot be read.
"""

import datetime as dt
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import common
import publish
import validate
from golden import GOLDEN_DIR
from transform import transform

ETL = Path(__file__).resolve().parents[1]
TODAY = dt.date(2026, 12, 24)  # the fixture's newest date is 2026-12-16 (lag 8 d)
PASS_GATES = [f"PASS {name}" for name in common.GATES]


def passing_inputs(tmp_path: Path) -> tuple[Path, Path, list[dict]]:
    raw_rows = json.loads((ETL / "tests" / "fixtures" / "real_sample_rows.json").read_text())["raw_rows"]
    raw, norm = tmp_path / "raw.json", tmp_path / "normalized.jsonl"
    raw.write_text(json.dumps(raw_rows))
    norm.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in transform(raw_rows)))
    return raw, norm, raw_rows


def sound_snapshot(path: Path, rows: list[dict]) -> Path:
    """A previous snapshot as publish.py writes it: sqlite + meta with its sha256."""
    db = publish.build_snapshot(rows, path)
    path.joinpath(common.SNAPSHOT_META).write_text(
        json.dumps({"rows": len(rows), "artifacts": {common.SNAPSHOT_SQLITE: {"sha256": common.sha256_file(db)}}})
    )
    return path


def test_pass_report_records_inputs_and_every_gate(tmp_path, capsys):
    raw, norm, raw_rows = passing_inputs(tmp_path)
    report_path = tmp_path / common.REPORT_NAME
    assert validate.run(raw, norm, previous=None, golden_dir=GOLDEN_DIR, report_path=report_path, today=TODAY) == 0
    report = json.loads(report_path.read_text())
    assert report["schema_version"] == validate.REPORT_SCHEMA_VERSION
    assert report["status"] == "PASS"
    assert report["ok"] is True
    assert report["failed_gates"] == []
    assert report["error"] is None
    assert [g["result"] for g in report["gates"].values()] == ["PASS"] * len(common.GATES)
    assert list(report["gates"]) == list(common.GATES)
    assert report["rows"] == len(raw_rows) == report["raw_rows"]
    assert (report["newest_date"], report["lag_days"]) == ("2026-12-16", 8)
    assert report["generated_utc"].endswith("Z")
    for name in ("raw", "normalized", "source_yaml"):
        rec = report["inputs"][name]
        assert common.sha256_file(common.locate(rec["path"])) == rec["sha256"]
        assert common.locate(rec["path"]).stat().st_size == rec["bytes"]
    assert report["inputs"]["fetch_meta"] is None  # absent optional input
    assert report["gates"]["6-diff-budget"]["budget_rows"] == 90000
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith(("PASS", "FAIL", "WARN"))] == PASS_GATES


def test_a_failing_gate_is_a_FAIL_in_the_report(tmp_path):
    """Regression: the verdict must follow the gate's return value, not only 'did not raise'."""
    raw, norm, _ = passing_inputs(tmp_path)
    empty = tmp_path / "empty-golden"
    empty.mkdir()
    report_path = tmp_path / common.REPORT_NAME
    assert validate.run(raw, norm, previous=None, golden_dir=empty, report_path=report_path, today=TODAY) == 1
    report = json.loads(report_path.read_text())
    assert report["status"] == "FAIL"
    assert report["ok"] is False
    assert report["failed_gates"] == ["4-golden"]
    assert report["gates"]["4-golden"]["result"] == "FAIL"
    assert [n for n, g in report["gates"].items() if g["result"] == "PASS"] == [n for n in common.GATES if n != "4-golden"]


def test_report_is_written_when_an_input_is_missing(tmp_path, capsys):
    raw, _, _ = passing_inputs(tmp_path)
    report_path = tmp_path / common.REPORT_NAME
    rc = validate.run(raw, tmp_path / "nope.jsonl", previous=None, golden_dir=GOLDEN_DIR, report_path=report_path, today=TODAY)
    assert rc == 1
    assert report_path.is_file()
    report = json.loads(report_path.read_text())
    assert report["status"] == "FAIL"
    assert report["ok"] is False
    assert "FileNotFoundError" in report["error"]
    assert report["failed_gates"] == list(common.GATES)
    assert report["inputs"]["normalized"] is None
    assert report["inputs"]["raw"]["sha256"] == common.sha256_file(raw)
    assert [line for line in capsys.readouterr().out.splitlines() if " (not evaluated)" in line] == [
        f"FAIL {name} (not evaluated)" for name in common.GATES
    ]


def test_previous_row_count_first_run_sound_and_unsound(tmp_path):
    assert validate.previous_row_count(None) is None
    assert validate.previous_row_count(tmp_path / "absent") is None
    assert validate.previous_row_count(tmp_path) is None  # neither meta nor sqlite
    good = sound_snapshot(tmp_path / "good", [{"station_id": "USW00094728", "date": "2026-12-01", "tmax_c": 1.0, "tmin_c": None, "prcp_mm": 0.0, "attributes": {}}])
    assert validate.previous_row_count(good) == 1

    for name, mutate, expect in (
        ("meta_without_rows", lambda p: p.joinpath(common.SNAPSHOT_META).write_text("{}"), "integer row count"),
        ("sqlite_missing", lambda p: p.joinpath(common.SNAPSHOT_SQLITE).unlink(), "no snapshot.sqlite"),
        ("sqlite_tampered", lambda p: p.joinpath(common.SNAPSHOT_SQLITE).write_bytes(b"not a database"), "does not match the sha256"),
        ("unreadable_meta", lambda p: p.joinpath(common.SNAPSHOT_META).write_text("{"), "cannot read"),
    ):
        broken = tmp_path / name
        broken.mkdir()
        sound_snapshot(broken, [{"station_id": "USW00094728", "date": "2026-12-01", "tmax_c": 1.0, "tmin_c": None, "prcp_mm": 0.0, "attributes": {}}])
        mutate(broken)
        try:
            validate.previous_row_count(broken)
        except ValueError as exc:
            assert expect in str(exc), (name, str(exc))
        else:
            raise AssertionError(f"{name} was accepted")


def test_gate2_fails_closed_without_the_explicit_override(tmp_path):
    raw, norm, _ = passing_inputs(tmp_path)
    previous = sound_snapshot(tmp_path / "previous", [
        {"station_id": "USW00094728", "date": f"2026-12-0{i}", "tmax_c": 1.0, "tmin_c": None, "prcp_mm": 0.0, "attributes": {}}
        for i in (1, 2, 3)
    ])
    report_path = tmp_path / common.REPORT_NAME
    rc = validate.run(raw, norm, previous=previous, golden_dir=GOLDEN_DIR, report_path=report_path, today=TODAY)
    report = json.loads(report_path.read_text())
    assert rc == 1
    assert report["failed_gates"] == ["2-volume"]
    assert report["volume_override"] is None
    assert "rows=5 previous=3 ratio=1.667" in report["gates"]["2-volume"]["detail"][0]

    rc = validate.run(
        raw, norm, previous=previous, volume_override="LEDGER:2026-12-25-window", golden_dir=GOLDEN_DIR, report_path=report_path, today=TODAY
    )
    report = json.loads(report_path.read_text())
    assert rc == 0
    assert report["status"] == "PASS"
    assert report["volume_override"] == "LEDGER:2026-12-25-window"
    assert report["gates"]["2-volume"]["result"] == "PASS"
    assert "volume override accepted" in report["gates"]["2-volume"]["detail"][-1]


def test_sqlite_previous_rows_match_the_snapshot_written_by_publish(tmp_path):
    rows = [{"station_id": "USW00094728", "date": "2026-12-01", "tmax_c": 1.5, "tmin_c": None, "prcp_mm": 0.0, "attributes": {"trace": True}}]
    snapshot = sound_snapshot(tmp_path / "snap", rows)
    with closing(sqlite3.connect(snapshot / common.SNAPSHOT_SQLITE)) as conn:
        stored = conn.execute("SELECT station_id, date, tmax_c, tmin_c, prcp_mm, attributes FROM weather_daily").fetchall()
    assert stored == [("USW00094728", "2026-12-01", 1.5, None, 0.0, '{"trace":true}')]
    assert publish.load_previous(snapshot) == (
        {("USW00094728", "2026-12-01"): ("USW00094728", "2026-12-01", 1.5, None, 0.0, '{"trace":true}')},
        False,
    )
