"""Golden-file test: sample transform output vs sources/noaa-ghcn/golden/*.json.

Golden files are captured from real source fetches and approved by the owner.
Until they exist this test skips with a clear message.
"""
import json
from pathlib import Path

import pytest

from transform import transform  # etl/tests -> etl on sys.path via conftest

GOLDEN_DIR = Path(__file__).resolve().parents[2] / "sources" / "noaa-ghcn" / "golden"


@pytest.mark.skipif(
    not list(GOLDEN_DIR.glob("*.json")),
    reason="golden files PENDING: capture from a real fetch and get owner approval (plan §3.3 gate 4)",
)
def test_transform_matches_golden():
    mismatches = []
    for golden_file in sorted(GOLDEN_DIR.glob("*.json")):
        case = json.loads(golden_file.read_text())
        result = transform(case["raw_rows"])
        if result != case["expected"]:
            mismatches.append(golden_file.name)
    assert not mismatches, f"golden mismatch: {mismatches}"
