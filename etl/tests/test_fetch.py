"""fetch.py / transform.py against REAL sample rows recorded from a real fetch.

Fixture: etl/tests/fixtures/real_sample_rows.json (provenance inside: URL, fetch UTC time,
payload sha256). Rows come from the NCEI bulk station file: integers in tenths.
"""

import gzip
import json
from datetime import date, timedelta
from pathlib import Path

import fetch
import pytest
import yaml
from golden import golden_dates, load_golden
from transform import RawRowError, normalize_row, transform

REPO = Path(__file__).resolve().parents[2]
FIXTURE = json.loads(
    (REPO / "etl" / "tests" / "fixtures" / "real_sample_rows.json").read_text()
)
SPEC = yaml.safe_load((REPO / "sources" / "noaa-ghcn" / "source.yaml").read_text())


def test_real_sample_rows_normalize_from_tenths():
    by_date = {r["date"]: r for r in transform(FIXTURE["raw_rows"])}
    assert by_date["2026-12-16"]["tmax_c"] == 13.9
    assert by_date["2026-12-16"]["tmin_c"] == 2.8
    assert by_date["2026-12-14"]["prcp_mm"] == 50.0  # raw "500" tenths of mm
    assert by_date["2026-12-06"]["prcp_mm"] == 5.8
    row = by_date["2026-12-10"]
    assert (
        row["prcp_mm"] == 0.0 and row["attributes"]["PRCP"]["mflag"] == "T"
    )  # trace flag kept


def test_nulls_stay_null_and_are_never_zero_filled():
    raw = dict(FIXTURE["raw_rows"][0], TMAX=None, TMIN="", PRCP="-9999")
    row = normalize_row(raw)
    assert (row["tmax_c"], row["tmin_c"], row["prcp_mm"]) == (None, None, None)


def test_fetch_view_rows_pass_all_gates():
    """The real fetch JSON-view shape goes fetch -> transform -> every gate and passes."""
    import validate

    rows = transform(
        FIXTURE["raw_rows"]
    )  # the fetch JSON-view shape, through transform
    assert validate.gate_schema(FIXTURE["raw_rows"], SPEC)
    assert validate.gate_null_range(rows, SPEC)
    assert validate.gate_diff_budget(rows)


def test_flat_access_api_row_is_refused(tmp_path):
    """Access-API-shaped rows (deg F / inches, no attributes) are rejected, never divided by 10."""
    import subprocess
    import sys

    flat = {
        "STATION": "USW00094728",
        "DATE": "2026-12-04",
        "TMAX": "59",
        "TMIN": "48",
        "PRCP": "0.16",
    }
    with pytest.raises(RawRowError) as exc:
        transform([flat])
    assert "no 'attributes' key" in str(exc.value)
    # through the installed CLI: non-zero exit, no output file written
    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps([flat]))
    out = tmp_path / "normalized.jsonl"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO / "etl" / "transform.py"),
            str(raw),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1 and "FAIL" in proc.stderr and "rejected" in proc.stderr
    assert not out.exists()


def test_quality_failed_values_are_served_as_null():
    """QFLAG policy. SYNTHETIC row for this policy test only: the real fixture has no flagged day."""
    raw = json.loads(json.dumps(FIXTURE["raw_rows"][0]))
    raw["attributes"]["TMAX"].update({"qflag": "X", "value": "183"})
    raw["TMAX"] = "183"
    raw["attributes"]["PRCP"].update({"qflag": "S", "value": "500"})
    raw["PRCP"] = "500"
    before = json.dumps(raw["attributes"], sort_keys=True)
    row = normalize_row(raw)
    assert row["tmax_c"] is None and row["prcp_mm"] is None  # never served as a number
    assert row["tmin_c"] is not None  # an unflagged column is untouched
    assert (
        json.dumps(row["attributes"], sort_keys=True) == before
    )  # value + flags unchanged


def test_freshness_ignores_days_without_core_values():
    """A day with only SNOW (all of TMAX/TMIN/PRCP null) must not count as the newest date."""
    import validate

    def day(d, **core):
        row = {
            "STATION": "USW00094728",
            "DATE": d,
            "TMAX": None,
            "TMIN": None,
            "PRCP": None,
        }
        row.update(core)
        return row

    base = [
        day("2026-12-10", TMAX="100"),
        day("2026-12-14", TMIN="80"),
        day("2026-12-16", PRCP="0"),
    ]
    snow_only = day("2026-12-20")
    snow_only["attributes"] = {
        "SNOW": {"value": "0", "mflag": "", "qflag": "", "sflag": "1"}
    }
    import datetime

    today = datetime.date(2026, 12, 24)
    assert not validate.gate_freshness(
        base + [snow_only], 7, today
    )  # newest 12-16, lag 8
    assert validate.gate_freshness(base + [snow_only], 8, today)
    assert not validate.gate_freshness([snow_only], 30, today)  # no core value at all
    text = "".join(
        f"USW00094728,{d.replace('-', '')},{el},{v},,,1,\n"
        for d, el, v in (("20261214", "TMAX", "183"), ("20261220", "SNOW", "0"))
    )
    _, newest = fetch.build_view(
        gzip.compress(text.encode()), "USW00094728", date(2026, 1, 1), date(2027, 1, 1)
    )
    assert newest == "2026-12-14"


def test_station_patterns_are_identical():
    """Pattern drift: the three copies of the station pattern must stay identical."""
    assert fetch.STATION_PATTERN == SPEC["schema"]["station_id_pattern"]
    assert fetch.STATION_PATTERN == SPEC["schema"]["raw_type_patterns"]["STATION"]


def test_real_rows_pass_schema_patterns():
    import re

    patterns = {
        k: re.compile(v) for k, v in SPEC["schema"]["raw_type_patterns"].items()
    }
    for raw in FIXTURE["raw_rows"]:
        for col in SPEC["schema"]["raw_required_columns"]:
            value = raw[col]
            assert value is None or patterns[col].fullmatch(str(value)), (col, value)


@pytest.mark.parametrize(
    "bad", ["CA006158477", "US", "USW00094728;rm", "usw00094728", "EGBB0"]
)
def test_non_us_station_refused(bad):
    with pytest.raises(SystemExit) as exc:
        fetch.validate_station(bad)
    assert "only U.S. stations" in str(exc.value)


def test_us_station_accepted_and_pattern_matches_spec():
    assert fetch.validate_station("USW00094728") == "USW00094728"
    assert fetch.STATION_PATTERN == SPEC["schema"]["station_id_pattern"]
    assert fetch.build_url("USW00094728") == SPEC["endpoints"]["bulk"][
        "station_file"
    ].format(station="USW00094728")


@pytest.mark.parametrize(
    ("today", "expected_start"),
    [
        (
            date(2026, 12, 24),
            "2026-11-23",
        ),  # 30-day window already covers the golden dates
        (
            date(2027, 1, 20),
            "2026-12-05",
        ),  # golden dates aged out of 30 days: stretched back
        (date(2027, 6, 1), "2026-12-05"),
    ],
)
def test_default_window_always_contains_every_golden_date(today, expected_start):
    """The golden set must not expire: a late 'today' still fetches the oldest golden date."""
    end = today - timedelta(days=1)  # yesterday UTC, as in fetch.main
    start = fetch.resolve_window(end, None)
    assert start.isoformat() == expected_start
    assert all(start <= date.fromisoformat(d) <= end for d in golden_dates())


def test_explicit_start_is_respected():
    end = date(2027, 1, 20)
    assert fetch.resolve_window(end, date(2026, 12, 21)) == date(
        2026, 12, 21
    )  # not stretched


def test_no_golden_files_falls_back_to_30_days(tmp_path):
    assert not list(tmp_path.iterdir())
    end = date(2027, 1, 20)
    assert fetch.resolve_window(end, None, tmp_path) == end - timedelta(days=30)
    assert fetch.resolve_window(end, None) < end - timedelta(
        days=30
    )  # the real set is older


def test_parse_lines_and_window():
    text = (
        "USW00094728,20261214,TMAX,183,,,1,\n"
        "USW00094728,20261214,PRCP,500,,,1,\n"
        "USW00094728,20261214,SNOW,0,,,1,\n"
        "USW00094728,20261210,PRCP,0,T,,1,\n"
        "USW00094728,20261201,TMAX,-9999,,,\n"
        "USW00094728,20261031,TMAX,100,,1,\n"
    )
    payload = gzip.compress(text.encode())
    rows, newest = fetch.build_view(
        payload, "USW00094728", date(2026, 11, 1), date(2026, 12, 31)
    )
    assert newest == "2026-12-14"
    assert [r["DATE"] for r in rows] == ["2026-12-01", "2026-12-10", "2026-12-14"]
    assert rows[0]["TMAX"] is None  # -9999 stays null
    assert (
        rows[2]["TMAX"] == "183"
        and rows[2]["PRCP"] == "500"
        and rows[2]["TMIN"] is None
    )
    assert rows[2]["attributes"]["SNOW"] == {
        "mflag": "",
        "qflag": "",
        "sflag": "1",
        "value": "0",
    }
    assert rows[1]["attributes"]["PRCP"] == {
        "mflag": "T",
        "qflag": "",
        "sflag": "1",
        "value": "0",
    }


def test_trace_precipitation_is_labelled_and_kept_as_zero():
    """Trace policy, pinned to the 2026-12-10 golden (PRCP mflag T). SYNTHETIC-free."""
    golden_cases = dict(load_golden())
    case = golden_cases["USW00094728_2026-12-10.json"]
    row = normalize_row(case["raw_row"])
    assert case["raw_row"]["attributes"]["PRCP"]["mflag"] == "T"
    assert (
        row["prcp_mm"] == 0.0
    )  # trace is a measurement below 0.1 mm, not a missing value
    assert row["attributes"]["trace"] is True  # labelled
    assert row["attributes"]["PRCP"]["mflag"] == "T"  # flag kept
    assert row == case["expected"]  # the committed golden carries the label
    other = normalize_row(golden_cases["USW00094728_2026-12-14.json"]["raw_row"])
    assert "trace" not in other["attributes"]  # an unflagged row is not labelled


def test_malformed_attributes_raise_raw_row_error():
    for bad in ("T", 5, None, ["x"]):
        raw = json.loads(json.dumps(FIXTURE["raw_rows"][0]))
        raw["attributes"]["TMAX"] = bad
        with pytest.raises(RawRowError) as exc:
            normalize_row(raw)
        assert "is not a dict" in str(exc.value)
        with pytest.raises(RawRowError):
            transform([raw])
