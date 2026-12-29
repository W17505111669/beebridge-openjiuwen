"""Compare a frozen FormLab plan, driver observations and independently exported ledgers.

Run with three JSON inputs. The plan is an ordered array of expected requests.
Record the request count independently, e.g. from the actual HTTP log. Each
row in {"exit_code": 0, "request_count": 1, "rows": [...]} includes run_id, target
(a unique simulator run), before and after. Each snapshot has a flat controls
mapping and complete, ordered lists of events, attempts and orders. The
plan specifies exact added records in each list, including failed attempts.
The third file maps each target to those three lists read directly from the test stand
at the end of measurement, before cleanup. No product or simulator imports.

See tests/test_formlab_matrix.py for a minimal example. Use a separate plan per
round. Mark a manually prepared step as mode="isolated" even when it succeeds.
Matching is against declared expectations, including expected refusals.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


IDENTITY = ("version", "suite", "entry", "mode", "case")
TABLES = ("events", "attempts", "orders")


def _key(row):
    return tuple(row.get(field) for field in IDENTITY)


def _snapshot(value):
    return (isinstance(value, dict) and isinstance(value.get("controls"), dict)
            and all(isinstance(value.get(k), list) for k in TABLES))


def _compare(plan, row, errors):
    before, after = row.get("before"), row.get("after")
    if not _snapshot(before) or not _snapshot(after):
        errors.append("missing snapshot")
        return {}
    left, right = before["controls"], after["controls"]
    changes = {key: [left.get(key), right.get(key)] for key in sorted(left.keys() | right.keys())
               if key not in left or key not in right or left[key] != right[key]}
    for table in TABLES:
        old, new = before[table], after[table]
        if old != new[:len(old)]:
            errors.append(f"existing {table} changed")
        added = new[len(old):]
        if added != plan.get(table):
            errors.append(f"unexpected {table}")
    if (plan.get("status") == "DRY_RUN" or plan.get("replay_of")) and before != after:
        errors.append("unexpected effect during preflight or replay")
    if ("changes" in plan or plan.get("status") == "INPUT_UNVERIFIED") and changes != plan.get("changes", {}):
        errors.append("unexpected controls")
    return changes


def check(plan, observed, ledgers):
    """Return per-step results and integrity errors. Never infer success from exit status."""
    errors, rows = [], []
    if type(observed.get("exit_code")) is not int or observed["exit_code"] != 0:
        errors.append("driver failed or exit code missing")
    requests = observed["rows"]
    if type(observed.get("request_count")) is not int or observed["request_count"] != len(requests):
        errors.append("independent request count missing or inconsistent")
    keys = [_key(p) for p in plan]
    if not keys or len(set(keys)) != len(keys):
        errors.append("empty or duplicate plan")
    if keys != [_key(row) for row in requests]:
        errors.append("request count, identity or order differs from plan")
    by_key = {_key(row): row for row in requests}
    passed, runs, last = {}, set(), {}
    for expected, key in zip(plan, keys, strict=False):
        step_errors = []
        result = {**dict(zip(IDENTITY, key, strict=False)), "errors": step_errors}
        rows.append(result)
        row = by_key.get(key)
        previous = expected.get("previous")
        predecessor = passed.get((*key[:-1], previous))
        if previous and (predecessor is None or key[3] != "chain"):
            result["outcome"] = "blocked"
            continue
        if row is None:
            result["outcome"] = "untested"
            continue
        target, run = row.get("target"), row.get("run_id")
        if not all(key) or key[3] not in {"chain", "isolated"} or not target or not run:
            step_errors.append("missing or invalid identity")
        if not expected.get("status") or row.get("status") != expected["status"]:
            step_errors.append("unexpected status")
        if predecessor and (last.get(target) is not predecessor or row.get("before") != predecessor["after"]):
            step_errors.append("chain discontinuity")
        if not previous and target in last:
            step_errors.append("fresh target required")
        replay = expected.get("replay_of")
        if replay:
            original = passed.get((*key[:-1], replay))
            if not original or original["run_id"] != run or original["target"] != target:
                step_errors.append("unproven replay")
        elif run in runs:
            step_errors.append("unexpected run reuse")
        runs.add(run)
        result["changes"] = _compare(expected, row, step_errors)
        if _snapshot(row.get("after")):
            last[target] = row
        if step_errors:
            result["outcome"] = "failed"
        else:
            result["outcome"] = "isolated" if key[3] == "isolated" else "matched"
            passed[key] = row
    if {target: {k: row["after"][k] for k in TABLES} for target, row in last.items()} != ledgers:
        errors.append("independent target ledgers disagree")
    counts = Counter(row["outcome"] for row in rows)
    ok = not errors and all(status in {"matched", "isolated"} for status in counts)
    return dict(ok=ok, counts=dict(counts), errors=errors, rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "observations", "ledgers"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = check(*(json.loads(p.read_text("utf-8-sig"))
                     for p in (args.plan, args.observations, args.ledgers)))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
