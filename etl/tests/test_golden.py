"""Golden-file tests (gate 4), on the ONE golden format defined in etl/golden.py.

Time safety: only golden entities inside the fetched window are compared; the gate needs at
least min(GOLDEN_MIN_PRESENT, total) present. See test_golden_entities_outside_window.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import validate
from golden import GOLDEN_DIR, GOLDEN_MIN_PRESENT, compare, gate_ok, load_golden
from transform import transform

ETL = Path(__file__).resolve().parents[1]
REPO = ETL.parent


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def test_golden_files_exist_with_provenance():
    cases = load_golden()
    assert len(cases) >= GOLDEN_MIN_PRESENT
    manifest = json.loads((GOLDEN_DIR / "manifest.json").read_text())
    assert manifest["approval"] == "PENDING-OWNER-APPROVAL"
    assert set(manifest["files"]) == {name for name, _ in cases}
    assert manifest["endpoint"].startswith("https://www.ncei.noaa.gov/")
    assert manifest["fetched_utc"].endswith("Z")
    assert len(manifest["payload_sha256"]) == 64


@pytest.mark.parametrize("index", range(3))
def test_transform_matches_golden(index):
    """The test side of gate 4: transform(raw_row) must equal the stored expected row."""
    for name, case in load_golden():
        if transform([case["raw_row"]])[0] != case["expected"]:
            pytest.fail(f"golden mismatch: {name}")


def test_tampered_golden_fails_gate_and_test(tmp_path):
    """Change one digit in a copy of the golden set: the gate AND the test must report it."""
    tampered = tmp_path / "golden"
    shutil.copytree(GOLDEN_DIR, tampered)
    name, _ = load_golden()[0]
    data = json.loads((tampered / name).read_text())
    old = data["expected"]["tmax_c"]
    text = str(old)
    new = text.replace(text[0], "9" if text[0] != "9" else "8", 1)
    data["expected"]["tmax_c"] = float(new)
    assert data["expected"]["tmax_c"] != old
    (tampered / name).write_text(json.dumps(data))

    normalized = transform([c["raw_row"] for _, c in load_golden()])
    mismatches, present, total = compare(normalized, tampered)
    assert mismatches == [name]  # test side
    assert present == total
    ok, messages, _, _ = gate_ok(normalized, tampered)
    assert not ok and any(name in m for m in messages)  # shared gate logic

    raw = tmp_path / "raw.json"
    out = tmp_path / "normalized.jsonl"
    _write_jsonl(out, normalized)
    raw.write_text(json.dumps([c["raw_row"] for _, c in load_golden()]))
    proc = subprocess.run(
        [
            sys.executable,
            str(ETL / "validate.py"),
            "--raw",
            str(raw),
            "--normalized",
            str(out),
            "--golden-dir",
            str(tampered),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        proc.returncode == 1 and "FAIL 4-golden" in proc.stdout
    )  # installed gate side


def test_golden_entities_outside_window():
    """Golden (station, date) pairs outside the 31-day rolling window are skipped, not failures,
    but at least GOLDEN_MIN_PRESENT must be present."""
    cases = load_golden()
    normalized = transform([c["raw_row"] for _, c in cases])
    total = len(cases)
    assert gate_ok(normalized)[0]
    ok, messages, present, t = gate_ok(normalized[1:])  # one outside the window
    assert ok and (present, t) == (total - 1, total)
    assert any(f"present={total - 1}/{total}" in m for m in messages)
    ok, messages, present, _ = gate_ok(normalized[total - GOLDEN_MIN_PRESENT :])
    assert ok and present == GOLDEN_MIN_PRESENT
    ok, messages, present, _ = gate_ok(normalized[total - GOLDEN_MIN_PRESENT + 1 :])
    assert not ok and present == GOLDEN_MIN_PRESENT - 1
    assert any("too few golden entities" in m for m in messages)
    assert not gate_ok([])[0]


def test_validate_gate_golden_uses_shared_format():
    normalized = transform([c["raw_row"] for _, c in load_golden()])
    assert validate.gate_golden(normalized)
    assert not validate.gate_golden(normalized[1:-2])  # 2 present < minimum 3
