"""Golden-file tests (gate 4), on the ONE golden format defined in etl/golden.py.

Covers: fail-closed gate 4 (empty, missing, deleted, manifest), the tamper test (raw_row and
expected), provenance (committed raw CSV lines reproduce every expected row), and time safety.
"""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import golden as golden_module
import pytest
import validate
from golden import (
    GOLDEN_DIR,
    GOLDEN_MIN_PRESENT,
    MANIFEST,
    compare,
    gate_ok,
    load_golden,
    row_files,
)
from transform import transform

ETL = Path(__file__).resolve().parents[1]
REPO = ETL.parent


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def _golden_rows() -> list[dict]:
    return transform([c["raw_row"] for _, c in load_golden()])


def _run_validate(raw_rows, normalized, golden_dir):
    tmp = golden_dir.parent
    raw, out = tmp / "raw.json", tmp / "normalized.jsonl"
    raw.write_text(json.dumps(raw_rows))
    _write_jsonl(out, normalized)
    return subprocess.run(
        [
            sys.executable,
            str(ETL / "validate.py"),
            "--raw",
            str(raw),
            "--normalized",
            str(out),
            "--golden-dir",
            str(golden_dir),
            # Keep the run independent of any snapshot or report left in the checkout by a real run.
            "--previous",
            "none",
            "--report",
            str(tmp / "validate_report.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_golden_files_exist_with_provenance():
    cases = load_golden()
    assert len(cases) >= GOLDEN_MIN_PRESENT
    manifest = json.loads((GOLDEN_DIR / MANIFEST).read_text())
    assert manifest["approval"] == "PENDING-OWNER-APPROVAL"
    assert manifest["files"] == [name for name, _ in cases]
    assert manifest["endpoint"].startswith("https://www.ncei.noaa.gov/")
    assert manifest["fetched_utc"].endswith("Z")
    assert len(manifest["payload_sha256"]) == 64
    assert set(manifest["raw_lines"]) == set(manifest["files"])


def test_transform_matches_golden():
    """The test side of gate 4: transform(raw_row) must equal each stored expected row."""
    mismatches = [
        name
        for name, case in load_golden()
        if transform([case["raw_row"]])[0] != case["expected"]
    ]
    assert not mismatches, f"golden mismatch: {mismatches}"


def test_raw_lines_reproduce_golden_from_source_bytes():
    """Provenance: the committed source CSV lines, parsed and normalized by code, reproduce
    each committed raw_row and expected exactly, with the sha256 and line count in the manifest."""
    import fetch

    manifest = json.loads((GOLDEN_DIR / MANIFEST).read_text())
    for name, case in load_golden():
        info = manifest["raw_lines"][name]
        text = (GOLDEN_DIR / info["file"]).read_text()
        lines = text.splitlines()
        assert hashlib.sha256(text.encode("ascii")).hexdigest() == info["sha256"], name
        assert len(lines) == info["line_count"] if "line_count" in info else True
        assert len(lines) == info["lines"], name
        station = case["raw_row"]["STATION"]
        rows, _ = fetch.build_view(
            gzip_compress(text),
            station,
            date_from(case["raw_row"]["DATE"]),
            date_from(case["raw_row"]["DATE"]),
        )
        assert len(rows) == 1, name
        assert rows[0] == case["raw_row"], name
        assert transform(rows) == [case["expected"]], name


def gzip_compress(text: str) -> bytes:
    import gzip

    return gzip.compress(text.encode("ascii"))


def date_from(day: str):
    import datetime

    return datetime.date.fromisoformat(day)


@pytest.mark.parametrize("part", ["expected", "raw_row"])
def test_tampered_golden_fails_gate_and_test(tmp_path, part):
    """Change one value in a copy of the golden set (in expected, and separately in raw_row):
    the gate AND the test must report it."""
    tampered = tmp_path / f"golden-{part}"
    shutil.copytree(GOLDEN_DIR, tampered)
    name, _ = load_golden()[0]
    data = json.loads((tampered / name).read_text())
    if part == "expected":
        old = data["expected"]["tmax_c"]
        text = str(old)
        data["expected"]["tmax_c"] = float(
            text.replace(text[0], "9" if text[0] != "9" else "8", 1)
        )
        assert data["expected"]["tmax_c"] != old
    else:  # a source digit changes: the raw row no longer yields the committed expected row
        attr = data["raw_row"]["attributes"]["TMAX"]
        attr["value"] = str(int(attr["value"]) + 10)
        data["raw_row"]["TMAX"] = attr["value"]
        assert transform([data["raw_row"]])[0] != data["expected"]
    (tampered / name).write_text(json.dumps(data))

    raw_rows = [c["raw_row"] for _, c in load_golden()]
    normalized = transform(raw_rows)
    if part == "raw_row":
        # the tampered raw row is what a changed source would deliver
        normalized = transform(
            [json.loads((tampered / name).read_text())["raw_row"]] + raw_rows[1:]
        )
    mismatches, present, total = compare(normalized, tampered)
    assert mismatches == [name]  # test side
    assert present == total
    ok, messages, _, _ = gate_ok(normalized, tampered)
    assert not ok and any(name in m for m in messages)  # shared gate logic
    proc = _run_validate(
        raw_rows
        if part == "expected"
        else [json.loads((tampered / name).read_text())["raw_row"]] + raw_rows[1:],
        normalized,
        tampered,
    )
    assert (
        proc.returncode == 1 and "FAIL 4-golden" in proc.stdout
    )  # installed gate side


def test_gate4_fails_closed(tmp_path):
    """Empty dir, missing dir, a deleted file and a missing manifest all FAIL gate 4."""
    normalized = _golden_rows()
    raw_rows = [c["raw_row"] for _, c in load_golden()]
    empty = tmp_path / "empty"
    empty.mkdir()
    for label, gd in (("empty", empty), ("missing", tmp_path / "nope")):
        ok, messages, present, total = gate_ok(normalized, gd)
        assert not ok and (present, total) == (0, 0), label
        assert any("PENDING" in m for m in messages), label
    # the flag path is checked through the installed CLI below
    deleted = tmp_path / "deleted"
    shutil.copytree(GOLDEN_DIR, deleted)
    row_files(deleted)[0].unlink()
    ok, messages, present, total = gate_ok(normalized, deleted)
    assert not ok and any("differs from" in m for m in messages)

    renamed = tmp_path / "renamed"
    shutil.copytree(GOLDEN_DIR, renamed)
    row_files(renamed)[0].rename(renamed / "USW00094728_2099-01-01.json")
    ok, messages, _, _ = gate_ok(normalized, renamed)
    assert not ok and any("differs from" in m for m in messages)

    nomanifest = tmp_path / "nomanifest"
    shutil.copytree(GOLDEN_DIR, nomanifest)
    (nomanifest / MANIFEST).unlink()
    ok, messages, _, _ = gate_ok(normalized, nomanifest)
    assert not ok and any("missing" in m for m in messages)

    # the installed gate agrees, including the flag path through validate.py's CLI
    for gd in (empty, tmp_path / "nope", deleted, nomanifest):
        proc = _run_validate(raw_rows, normalized, gd)
        assert proc.returncode == 1 and "FAIL 4-golden" in proc.stdout, gd
    proc = subprocess.run(
        [
            sys.executable,
            str(ETL / "validate.py"),
            "--raw",
            str(tmp_path / "raw.json"),
            "--normalized",
            str(tmp_path / "normalized.jsonl"),
            "--golden-dir",
            str(empty),
            "--pending-golden-allowed",
            "--previous",
            "none",
            "--report",
            str(tmp_path / "validate_report.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0 and "WARN 4-golden" in proc.stdout
    proc = subprocess.run(
        [
            sys.executable,
            str(ETL / "validate.py"),
            "--raw",
            str(tmp_path / "raw.json"),
            "--normalized",
            str(tmp_path / "normalized.jsonl"),
            "--golden-dir",
            str(deleted),
            "--pending-golden-allowed",
            "--previous",
            "none",
            "--report",
            str(tmp_path / "validate_report.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        proc.returncode == 1 and "FAIL 4-golden" in proc.stdout
    )  # flag does not excuse a broken set


def test_golden_entities_outside_window():
    """Golden (station, date) pairs outside the fetch window are skipped, not failures,
    but at least GOLDEN_MIN_PRESENT must be present."""
    normalized = _golden_rows()
    total = len(normalized)
    assert gate_ok(normalized)[0]
    ok, messages, present, t = gate_ok(normalized[1:])
    assert ok and (present, t) == (total - 1, total)
    assert any(f"present={total - 1}/{total}" in m for m in messages)
    assert gate_ok(normalized[total - GOLDEN_MIN_PRESENT :])[0]
    ok, messages, present, _ = gate_ok(normalized[total - GOLDEN_MIN_PRESENT + 1 :])
    assert not ok and present == GOLDEN_MIN_PRESENT - 1
    assert any("too few golden entities" in m for m in messages)
    assert not gate_ok([])[0]


def test_validate_gate_golden_uses_shared_format():
    normalized = _golden_rows()
    total = len(normalized)
    assert validate.gate_golden(normalized) == (True, total)
    ok, n = validate.gate_golden(normalized[1:-2])  # 2 present < minimum 3
    assert not ok and n == total


def test_gate4_requires_raw_lines_provenance(tmp_path):
    """Provenance is enforced by the gate: deleting raw_lines/ or editing a raw line fails gate 4."""
    normalized = _golden_rows()
    assert gate_ok(normalized)[0]  # the intact set passes

    gone = tmp_path / "rawlines-gone"
    shutil.copytree(GOLDEN_DIR, gone)
    shutil.rmtree(gone / "raw_lines")
    ok, messages, _, _ = gate_ok(normalized, gone)
    assert not ok
    assert sum("raw_lines file missing" in m for m in messages) == len(row_files())

    edited = tmp_path / "rawline-edited"
    shutil.copytree(GOLDEN_DIR, edited)
    manifest = json.loads((edited / MANIFEST).read_text())
    target = edited / manifest["raw_lines"][manifest["files"][0]]["file"]
    original = target.read_text()
    assert ",TMAX," in original
    target.write_text(original.replace(",TMAX,", ",TMIN,", 1))  # one raw line edited
    assert target.read_text() != original
    ok, messages, _, _ = gate_ok(normalized, edited)
    assert not ok and any("sha256 mismatch" in m for m in messages)


def test_approved_manifest_pin():
    """The approved golden set is pinned: any change to the manifest.json bytes must update
    APPROVED_GOLDEN_MANIFEST_SHA256 on purpose, so it shows up in review."""
    digest = hashlib.sha256((GOLDEN_DIR / MANIFEST).read_bytes()).hexdigest()
    assert digest == golden_module.APPROVED_GOLDEN_MANIFEST_SHA256
