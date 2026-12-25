#!/usr/bin/env python3
"""ETL validation gates (plan §3.3). Prints PASS/FAIL per gate; exits 1 on any FAIL.

Gates: 1 schema, 2 volume, 3 freshness, 4 golden, 5 null/range, 6 diff budget.
On failure publish must not run: keep serving the last good snapshot.

Machine-readable verdict: every run writes data/validate_report.json (--report), on success AND on
failure, also when an input cannot be read. The report records the input paths with their sha256,
the result of each gate with its detail lines, newest_date, lag_days and the row counts.
etl/publish.py refuses to publish unless the report exists, is fresh, says PASS and every recorded
sha256 still matches the file on disk.

Gate 2 (volume): the baseline is the row count of the previous snapshot (snapshot_meta.json in
--previous) unless --previous-rows is given. Outside the tolerance the gate FAILS; the only way to
pass it is the explicit CLI reference --volume-override <LEDGER-ref>, which is recorded in the
report. There is no implicit override.
Gate 6 here is the worst case, every candidate row written (a first run or a full rewrite). The
budget is gates.diff_budget_rows in source.yaml: the same number etl/publish.py compares the real
rows_written (upserts + deletes) against.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import re
import sys
from pathlib import Path

import common
import golden
import yaml

REPO = common.REPO
SOURCE = common.SOURCE
GATES = common.GATES
REPORT_SCHEMA_VERSION = 1


def load_rows(path: Path) -> list[dict]:
    return common.load_rows(path)


def gate_schema(raw: list[dict], spec: dict) -> bool:
    """Columns and types match source.yaml (raw values are strings of tenths, or null).

    Value columns may be empty (null) in the raw feed; keys must exist and
    non-empty values must match the type pattern. Key columns may not be empty.
    """
    required = spec["schema"]["raw_required_columns"]
    patterns = {
        k: re.compile(v) for k, v in spec["schema"]["raw_type_patterns"].items()
    }
    nullable = set(spec["schema"].get("raw_nullable_columns", []))
    ok, seen = True, 0
    for i, row in enumerate(raw):
        for col in required:
            if col not in row:
                ok = False
                print(f"  schema missing column {col} in row {i}")
                continue
            val = row.get(col)
            if val in (None, "") and col not in nullable:
                ok = False
                if seen < 5:
                    print(f"  schema empty non-nullable {col} in row {i}")
                    seen += 1
                continue
            if val not in (None, "") and not patterns[col].fullmatch(str(val)):
                ok = False
                if seen < 5:
                    print(f"  schema mismatch row {i} col {col}: {val!r}")
                    seen += 1
    return ok


def gate_volume(
    raw: list[dict],
    baseline_rows: int | None,
    volume_override: str | None = None,
    baseline_error: str | None = None,
) -> bool:
    """Row count within +/-20% of the previous snapshot.

    Outside the tolerance, or when the previous snapshot cannot be read, the gate passes ONLY with
    volume_override: the explicit CLI reference --volume-override <LEDGER-ref> that authorises this
    run's volume (recorded in the report). The fetch window grows by one row per day by design
    (about +3% per run, inside the tolerance); after a missed week the ratio is about 1.22 and the
    run has to demand the override.
    """
    if baseline_error:
        print(f"  previous snapshot unreadable: {baseline_error}")
    elif baseline_rows is None:
        print("  no previous snapshot; baseline set by this run")
        return True
    else:
        lo, hi = spec_volume_tolerance()
        ratio = len(raw) / baseline_rows if baseline_rows else None
        inside = ratio is not None and lo <= ratio <= hi
        shown = f"{ratio:.3f}" if ratio is not None else "undefined (previous row count is 0)"
        print(f"  rows={len(raw)} previous={baseline_rows} ratio={shown} tolerance=[{lo}, {hi}]")
        if inside:
            if volume_override:
                print(f"  volume override given but not needed: {volume_override}")
            return True
    if volume_override:
        print(f"  volume override accepted: {volume_override}")
        return True
    print(
        "  FAIL: pass --volume-override <LEDGER-ref> to authorise this volume explicitly"
    )
    return False


def previous_row_count(previous: Path | None) -> int | None:
    """Row count of the previous snapshot (snapshot_meta.json "rows"); None on a first run.

    A first run is a previous directory that holds neither snapshot_meta.json nor snapshot.sqlite.
    Anything else must be a sound snapshot (readable meta, integer rows, a sqlite file whose sha256
    is the one the meta records); otherwise ValueError, and gate 2 fails closed.
    """
    if previous is None:
        return None
    meta_path = previous / common.SNAPSHOT_META
    sqlite_path = previous / common.SNAPSHOT_SQLITE
    if not meta_path.exists() and not sqlite_path.exists():
        return None
    if not meta_path.is_file():
        raise ValueError(f"previous snapshot has no {common.SNAPSHOT_META} in {previous}")
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {meta_path}: {exc}") from None
    rows = meta.get("rows")
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
        raise ValueError(f"{meta_path} has no integer row count (rows)")
    recorded = (meta.get("artifacts") or {}).get(common.SNAPSHOT_SQLITE, {}).get("sha256")
    if not sqlite_path.is_file():
        raise ValueError(f"previous snapshot has no {common.SNAPSHOT_SQLITE} in {previous}")
    if recorded != common.sha256_file(sqlite_path):
        raise ValueError(
            f"previous {common.SNAPSHOT_SQLITE} does not match the sha256 in its meta"
        )
    return rows


def _spec() -> dict:
    return common.load_spec()


def spec_volume_tolerance() -> tuple[float, float]:
    return tuple(_spec()["gates"]["volume_tolerance"])


def freshness_stats(raw: list[dict], today: dt.date) -> tuple[str | None, int | None]:
    """(newest date, lag in days). "Newest" is the newest DATE with at least one non-null
    TMAX/TMIN/PRCP: a day that only carries other elements (for example SNOW) does not count.
    """
    dates = [
        str(r.get("DATE", ""))
        for r in raw
        if r.get("DATE") and any(r.get(c) is not None for c in ("TMAX", "TMIN", "PRCP"))
    ]
    if not dates:
        return None, None
    newest = max(dates)
    return newest[:10], (today - dt.date.fromisoformat(newest[:10])).days


def gate_freshness(
    raw: list[dict], max_lag_days: int, today: dt.date | None = None
) -> bool:
    """Newest source date must be within max_lag_days of today (UTC)."""
    newest, lag = freshness_stats(raw, today or dt.datetime.now(dt.UTC).date())
    if newest is None:
        print("  no dates present")
        return False
    print(f"  newest={newest} lag={lag}d max={max_lag_days}d")
    return lag <= max_lag_days


def gate_golden(
    normalized: list[dict], golden_dir: Path = golden.GOLDEN_DIR
) -> tuple[bool, int]:
    """Gate 4, shared format and time-safety rule: see etl/golden.py (module docstring).

    Returns (ok, number of golden files); 0 files is the only case --pending-golden-allowed
    downgrades to a WARN. A broken set (missing manifest, deleted or renamed file) always fails.
    """
    ok, messages, _, total = golden.gate_ok(normalized, golden_dir)
    for message in messages:
        print(message)
    return ok, total


def gate_null_range(normalized: list[dict], spec: dict) -> bool:
    """Per-column null ratio and numeric bounds."""
    ok = True
    n = len(normalized)
    for col, rule in spec["normalized_columns"].items():
        values = [r[col] for r in normalized]
        nulls = sum(v is None for v in values)
        ratio = nulls / n if n else 1.0
        if ratio > rule["max_null_ratio"]:
            ok = False
            print(f"  {col}: null ratio {ratio:.3f} > {rule['max_null_ratio']}")
        lo, hi = rule["min"], rule["max"]
        for v in values:
            if v is not None and not (lo <= v <= hi):
                ok = False
                print(f"  {col}: out of range {v} (not in [{lo}, {hi}])")
                break
        print(f"  {col}: nulls={nulls}/{n} ratio={ratio:.3f}")
    return ok


def gate_diff_budget(normalized: list[dict], budget: int | None = None) -> bool:
    """Gate 6 as far as this stage can see it: the candidate rows (every row written) fit the budget.

    budget defaults to gates.diff_budget_rows in source.yaml; etl/publish.py compares the real
    rows_written (upserts + deletes) against the same number.
    """
    budget = common.diff_budget_rows(_spec()) if budget is None else budget
    print(f"  candidate rows={len(normalized)} budget={budget}")
    return len(normalized) <= budget


def fetch_meta_path(raw_path: Path) -> Path | None:
    """The fetch.py meta file that belongs to a raw view.

    ghcn_daily_<rest>.json -> ghcn_bulk_<rest>.meta.json (same directory); None for any other name.
    """
    name = raw_path.name
    if name.startswith("ghcn_daily_") and name.endswith(".json"):
        return raw_path.with_name(f"ghcn_bulk_{name[len('ghcn_daily_'):-len('.json')]}.meta.json")
    return None


def _record(path: Path | None) -> dict | None:
    """path (repo-relative when inside the repo), sha256 and size; None when the file is absent."""
    if path is None or not path.is_file():
        return None
    return {
        "path": common.display(path),
        "sha256": common.sha256_file(path),
        "bytes": path.stat().st_size,
    }


def _gate(report: dict, name: str, gate, *args, passed=lambda result: bool(result)):
    """Run one gate; its detail lines are printed and kept in the report. A gate that raises fails.

    The verdict comes from the gate's return value through `passed` (gate 4 returns a tuple,
    so it passes its own reader). A gate that returns a falsy verdict is a FAIL in the report.
    """
    buffer = io.StringIO()
    error = None
    with contextlib.redirect_stdout(buffer):
        try:
            result = gate(*args)
        except Exception as exc:  # noqa: BLE001 - a crashing gate is a failed gate, not a crash
            result, error = False, f"{type(exc).__name__}: {exc}"
    detail = buffer.getvalue().rstrip("\n").splitlines()
    for line in detail:
        print(line)
    if error:
        print(f"  gate raised {error}")
        detail.append(f"gate raised {error}")
    ok = not error and bool(passed(result))
    report["gates"][name] = {"result": "PASS" if ok else "FAIL", "detail": detail}
    return result


def run(
    raw_path: Path,
    normalized_path: Path,
    *,
    previous_rows: int | None = None,
    previous: Path | None = None,
    volume_override: str | None = None,
    golden_dir: Path = golden.GOLDEN_DIR,
    pending_golden_allowed: bool = False,
    meta_path: Path | None = None,
    report_path: Path | None = None,
    today: dt.date | None = None,
) -> int:
    """Evaluate the six gates and write the report. Returns the exit code: 0 when no gate failed."""
    today = today or dt.datetime.now(dt.UTC).date()
    report_path = report_path or common.data_dir() / common.REPORT_NAME
    report: dict = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "tool": "etl/validate.py",
        "status": "FAIL",
        "ok": False,
        "generated_utc": None,
        "run_date_utc": today.isoformat(),
        "inputs": {},
        "gates": {},
        "failed_gates": list(GATES),  # until a gate has passed it counts as not passed
        "newest_date": None,
        "lag_days": None,
        "rows": None,
        "raw_rows": None,
        "volume_override": volume_override,
        "error": None,
    }
    raw: list[dict] = []
    normalized: list[dict] = []
    try:
        report["inputs"] = {
            "raw": _record(raw_path),
            "normalized": _record(normalized_path),
            "fetch_meta": _record(meta_path or fetch_meta_path(raw_path)),
            "source_yaml": _record(SOURCE / "source.yaml"),
        }
        for name, path in (("raw", raw_path), ("normalized", normalized_path)):
            if report["inputs"][name] is None:
                raise FileNotFoundError(f"{name} input not found: {path}")
        spec = yaml.safe_load((SOURCE / "source.yaml").read_text())
        raw = json.loads(raw_path.read_text())
        normalized = load_rows(normalized_path)
        report["raw_rows"], report["rows"] = len(raw), len(normalized)
        report["newest_date"], report["lag_days"] = freshness_stats(raw, today)
        try:
            baseline = (
                previous_rows if previous_rows is not None else previous_row_count(previous)
            )
            baseline_error = None
        except ValueError as exc:
            baseline, baseline_error = None, str(exc)
        _gate(report, "1-schema", gate_schema, raw, spec)
        _gate(report, "2-volume", gate_volume, raw, baseline, volume_override, baseline_error)
        _gate(
            report,
            "3-freshness",
            gate_freshness,
            raw,
            spec["gates"]["freshness_max_lag_days"],
            today,
        )
        golden_ok, golden_total = _gate(
            report,
            "4-golden",
            gate_golden,
            normalized,
            golden_dir,
            passed=lambda result: bool(result[0]),
        )
        _gate(report, "5-null-range", gate_null_range, normalized, spec)
        budget = common.diff_budget_rows(spec)
        _gate(report, "6-diff-budget", gate_diff_budget, normalized, budget)
        report["gates"]["4-golden"]["golden_files"] = golden_total
        report["gates"]["4-golden"]["pending_allowed"] = bool(pending_golden_allowed)
        report["gates"]["6-diff-budget"].update(
            {
                "rows": len(normalized),
                "budget_rows": budget,
                "basis": "candidate rows (worst case: every row written)",
            }
        )
        if not golden_ok and pending_golden_allowed and golden_total == 0:
            report["gates"]["4-golden"]["result"] = "WARN"
    except Exception as exc:  # noqa: BLE001 - the report must be written for any broken input
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(f"FAIL cannot evaluate the gates: {report['error']}", file=sys.stderr)
    # A gate that was never evaluated counts as failed, like the initial value above.
    failed = [
        name
        for name in GATES
        if report["gates"].get(name, {}).get("result") in (None, "FAIL")
    ]
    report["failed_gates"] = failed
    warned = [name for name in GATES if report["gates"].get(name, {}).get("result") == "WARN"]
    # PASS = publishable. WARN = no gate failed but one was downgraded (scaffold only): exit 0, not publishable.
    report["status"] = (
        "FAIL" if failed or report["error"] else "WARN" if warned else "PASS"
    )
    report["ok"] = report["status"] == "PASS"
    for name in GATES:
        entry = report["gates"].get(name)
        if entry is None:
            print(f"FAIL {name} (not evaluated)")
        elif entry["result"] == "WARN":
            print(f"WARN {name} (pending, allowed by flag)")
        else:
            print(f"{entry['result']} {name}")
    report["generated_utc"] = common.iso(common.now_utc())
    try:
        common.write_json(report_path, report)
    except OSError as exc:
        print(f"FAIL cannot write the report {report_path}: {exc}", file=sys.stderr)
        return 1
    passed = sum(1 for name in GATES if report["gates"].get(name, {}).get("result") == "PASS")
    print(
        f"{'OK' if report['ok'] else 'FAIL'} report -> {common.display(report_path)} "
        f"({report['status']}, gates passed {passed}/{len(GATES)})"
    )
    return 1 if failed or report["error"] else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", required=True, help="raw JSON from fetch.py")
    parser.add_argument(
        "--normalized", required=True, help="normalized.jsonl from transform.py"
    )
    parser.add_argument(
        "--previous-rows",
        type=int,
        default=None,
        help="previous snapshot row count (overrides --previous)",
    )
    parser.add_argument(
        "--previous",
        default=str(common.data_dir() / common.SNAPSHOT_DIRNAME),
        help="previous snapshot directory (none = no previous snapshot); its snapshot_meta.json "
        "row count is the gate 2 baseline",
    )
    parser.add_argument(
        "--volume-override",
        default=None,
        metavar="LEDGER-REF",
        help="authorise a row count outside the tolerance (gate 2): the LEDGER entry that covers "
        "this run. Recorded in the report.",
    )
    parser.add_argument("--golden-dir", default=str(golden.GOLDEN_DIR))
    parser.add_argument(
        "--pending-golden-allowed",
        action="store_true",
        help="scaffold only: treat missing golden files as WARN instead of FAIL",
    )
    parser.add_argument(
        "--meta",
        default=None,
        help="fetch.py .meta.json of the raw view (default: derived from the --raw file name)",
    )
    parser.add_argument(
        "--report",
        default=str(common.data_dir() / common.REPORT_NAME),
        help="machine-readable verdict, written on success and on failure",
    )
    parser.add_argument(
        "--today",
        default=None,
        help="YYYY-MM-DD reference date for the freshness lag (default: today UTC)",
    )
    args = parser.parse_args()

    today = None
    if args.today:
        try:
            today = dt.date.fromisoformat(args.today)
        except ValueError:
            parser.error(f"--today must be YYYY-MM-DD, got {args.today!r}")
    if args.previous_rows is not None and args.previous_rows < 0:
        parser.error("--previous-rows must be 0 or more")
    volume_override = args.volume_override
    if volume_override is not None:
        volume_override = volume_override.strip()
        if not volume_override:
            parser.error("--volume-override needs a reference (for example LEDGER:<entry>)")
    previous = None if args.previous == "none" else Path(args.previous).resolve()
    return run(
        Path(args.raw).resolve(),
        Path(args.normalized).resolve(),
        previous_rows=args.previous_rows,
        previous=previous,
        volume_override=volume_override,
        golden_dir=Path(args.golden_dir).resolve(),
        pending_golden_allowed=args.pending_golden_allowed,
        meta_path=Path(args.meta).resolve() if args.meta else None,
        report_path=Path(args.report).resolve(),
        today=today,
    )


if __name__ == "__main__":
    raise SystemExit(main())
