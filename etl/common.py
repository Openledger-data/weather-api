"""Helpers shared by the ETL command-line stages (validate.py, publish.py).

Every default location resolves against the repository root (the parent directory of etl/), so the
stages behave the same from any working directory. ETL_DATA_DIR and ETL_STATUS_DIR override the
default data/ and status/ directories; the test suite sets both, so a test run never writes into
the checkout. A "sha256" is always the hex digest of the bytes of a file.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
SOURCE = REPO / "sources" / "noaa-ghcn"

# Directory and file names of the publish stage. Defined once, so validate.py and publish.py agree.
REPORT_NAME = "validate_report.json"
SNAPSHOT_DIRNAME = "snapshot"
PUBLISH_DIRNAME = "publish"
SNAPSHOT_SQLITE = "snapshot.sqlite"
SNAPSHOT_PARQUET = "snapshot.parquet"
SNAPSHOT_META = "snapshot_meta.json"

# Gate names in print order; the report and the status files use these keys.
GATES = (
    "1-schema",
    "2-volume",
    "3-freshness",
    "4-golden",
    "5-null-range",
    "6-diff-budget",
)


def data_dir() -> Path:
    """The data/ directory (raw, normalized, snapshot, publish and the validate report)."""
    return _override("ETL_DATA_DIR") or REPO / "data"


def status_dir() -> Path:
    """The status/ directory (last_run.json and freshness.json, committed by the nightly job)."""
    return _override("ETL_STATUS_DIR") or REPO / "status"


def _override(name: str) -> Path | None:
    value = os.environ.get(name, "")
    return Path(value).resolve() if value.strip() else None


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def iso(moment: dt.datetime) -> str:
    """ISO 8601 UTC to the second: 2026-12-24T18:00:00Z."""
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def display(path: Path) -> str:
    """A path as text: relative to the repository root when the file is inside it, else absolute."""
    resolved = Path(path).resolve()
    try:
        return str(resolved.relative_to(REPO))
    except ValueError:
        return str(resolved)


def locate(text: str) -> Path:
    """The inverse of display(): a recorded path, relative to the repository root when not absolute."""
    path = Path(text)
    return path if path.is_absolute() else REPO / path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_rows(path: Path) -> list[dict]:
    """A .jsonl file as a list of dicts; blank lines are ignored."""
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def write_text_atomic(path: Path, text: str) -> None:
    """Write via a temp file in the same directory + os.replace (readers never see a half file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def write_json(path: Path, obj) -> None:
    """Deterministic JSON (sorted keys, 1-space indent, trailing newline), written atomically."""
    write_text_atomic(path, json.dumps(obj, indent=1, sort_keys=True) + "\n")


def load_spec() -> dict:
    """sources/noaa-ghcn/source.yaml."""
    return yaml.safe_load((SOURCE / "source.yaml").read_text())


def diff_budget_rows(spec: dict) -> int:
    """The gate 6 budget: gates.diff_budget_rows in source.yaml. The one source for the number.

    validate.py compares the candidate rows against it (worst case: every row written) and
    publish.py the real rows_written (upserts + deletes).
    """
    value = spec.get("gates", {}).get("diff_budget_rows")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("gates.diff_budget_rows in source.yaml must be a positive integer")
    return value
