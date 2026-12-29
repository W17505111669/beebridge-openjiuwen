"""Check an isolated acceptance pack without importing BeeBridge or the simulator.

Reads independent pre/post ledgers, creation log, decisions, persisted row
observations, control totals and the user-facing workbook. Never sends orders.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from openpyxl import load_workbook


def _json(root, name):
    return json.loads((root / name).read_text(encoding="utf8"))


def _csv(root, name):
    with (root / name).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _text(value):
    return "" if value is None else str(value)


def _index(records, field, name, errors):
    result = {}
    for item in records:
        key = _text(item.get(field))
        if not key or key in result:
            errors.append(f"{name}: missing or duplicate {field}={key}")
        result[key] = item
    return result


def _page(sheet, errors):
    rows = sheet.iter_rows()
    columns = [cell.value for cell in next(rows)]
    if len(set(columns)) != len(columns):
        errors.append(f"{sheet.title}: repeated header")
    data = []
    for cells in rows:
        for cell in cells:
            if cell.data_type == "f":
                errors.append(f"{sheet.title}!{cell.coordinate}: executable formula")
        data.append(dict(zip(columns, (cell.value for cell in cells), strict=False)))
    return _index(data, "source_row", sheet.title, errors)


def _match(errors, label, actual, expected):
    for field, value in expected.items():
        if field not in actual or _text(actual[field]) != _text(value):
            errors.append(f"{label}: {field} expected {value!r}, got {actual.get(field)!r}")


def _metadata(book, manifest, errors):
    page = book["批次信息"]
    values = list(page.values)[1:]
    fields = dict(values)
    if len(fields) != len(values) or not fields.get("snapshot_at"):
        errors.append("batch metadata is incomplete or ambiguous")
    _match(errors, "batch metadata", fields, dict(batch_id=manifest["batch_id"], source_count=100,
                                                 source_sha256=manifest["input_before"],
                                                 target=manifest["alias"], worksheet=manifest["sheet"],
                                                 state="COMPLETED"))
    return int(fields["export_revision"])


def _lookups(label, code, group, queries, sent, final, errors):
    if group == "INVALID":
        return
    complete = [q for q in queries.get(code, []) if q["complete"] is True]
    send = sent.get(code, {}).get("at_ns")
    expected_ids = [final[code]["rowid"]] if code in final else []
    if send is not None:
        prior = [q for q in complete if q["at_ns"] < send]
        if not prior or prior[-1].get("rowids") != []:
            errors.append(f"{label}: missing complete empty preflight before create")
        complete = [q for q in complete if q["at_ns"] >= send]
    if not complete or any(q.get("rowids") != expected_ids for q in complete):
        errors.append(f"{label}: independent lookup does not establish target IDs {expected_ids}")


def examine(root: Path) -> list[str]:
    errors = []
    frozen = _json(root, "freeze.json")
    manifest = _json(root, "manifest.json")
    for name in ("expected.csv", "history.json", "faults.json"):
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != frozen[name]:
            errors.append(f"{name}: different from the frozen answer")
    for field in ("input_after", "input_before"):
        if manifest[field] != frozen["input.xlsx"]:
            errors.append(f"manifest: {field} differs from the original")
    if manifest["mode"] != "ISOLATED_SIMULATION":
        errors.append("This examiner is only for the synthetic 100-order exercise")
    for field in ("reimport_requests", "model_calls", "voids"):
        if manifest[field] != 0:
            errors.append(f"manifest: unexpected {field}={manifest[field]}")
    if manifest["export_requests"] != [0, 0]:
        errors.append("export must run twice with no new requests")
    expected = _index(_csv(root, "expected.csv"), "source_row", "expected", errors)
    observed = _index(_csv(root, "observed.csv"), "source_row", "observed", errors)
    with closing(load_workbook(root / "results.xlsx", read_only=True, data_only=False)) as book:
        first_version = _metadata(book, manifest, errors)
        result = _page(book["订单结果"], errors)
        exceptions = _page(book["异常明细"], errors)
    second = root / "results-2.xlsx"
    if not second.exists():
        errors.append("results-2.xlsx: the second export is missing")
    else:
        with closing(load_workbook(second, read_only=True, data_only=False)) as book:
            if _metadata(book, manifest, errors) <= first_version:
                errors.append("results-2.xlsx: export_revision must increase")
            for title, first in (("订单结果", result), ("异常明细", exceptions)):
                again = _page(book[title], errors)
                if set(again) != set(first):
                    errors.append(f"results-2.xlsx: inconsistent rows in {title}")
                for n, row in first.items():
                    _match(errors, f"results-2.xlsx: row {n}: {title}", again.get(n, {}),
                           {k:v for k,v in row.items() if k not in {"snapshot_at", "export_revision"}})
    for name, data in (("expected", expected), ("observed", observed), ("results", result)):
        if set(data) != {str(i) for i in range(2, 102)}:
            errors.append(f"{name}: must cover Excel rows 2 to 101 exactly once")
    groups = Counter(item["expected"] for item in expected.values())
    if groups != dict(CREATED=69, EXISTING=5, REUSED=5, REJECTED_BLOCKED=4,
                      REVIEW_REQUIRED=5, INVALID=5, FAILED=5, UNVERIFIED=2):
        errors.append(f"unexpected answer groups {groups}")
    if manifest.get("counts") != dict(groups):
        errors.append("manifest counts do not match the frozen row-level answer")
    if manifest.get("permit_counts") != {"CREATE": 76, "EXPORT": 2}:
        errors.append("permits must cover 76 creates, two exports and no treasury or void")
    case = manifest.get("case")
    stops = {
        "before": (71, "RESERVED", "AUTHORIZED", 18, 28, 0),
        "sent": (72, "SENDING", "SENDING", 19, 29, 1),
        "verified": (73, "VERIFIED", "VERIFIED", 76, 79, 1),
    }
    if case in stops:
        code, phase, stores, attempts, size, hits = stops[case]
        if not (root / "interruption.json").exists():
            errors.append("missing interruption evidence")
        else:
            stopped = _json(root, "interruption.json")
            _match(errors, "interruption", stopped, dict(exit_code=code, phase=phase, stores=stores,
                total_requests=attempts, ledger_size=size, sends=hits, rows=hits, exports=0,
                source_row=20, business_id="000019", batch_id=manifest["batch_id"]))
            key = observed.get("20", {}).get("action_id")
            if not key or not stopped.get("action_id") or ((stopped["action_id"] == key) == (case == "before")):
                errors.append("interruption: incorrect reuse or replacement of an authorization")
        if manifest.get("os_exit_code") != code:
            errors.append("wrong process exit")
    elif case not in {"baseline", "ui-zh", "ui-en"}:
        errors.append("unexpected trial")
    if set(exceptions) != {n for n, item in expected.items()
                           if item["expected"] not in {"CREATED", "EXISTING", "REUSED"}}:
        errors.append("exception page must contain exactly the 21 unresolved or blocked rows")

    history = _json(root, "history.json")
    before = _json(root, "ledger-before.json")
    original = _index(before, "idempotency_key", "ledger before", errors)
    final_rows = _json(root, "ledger-after.json")
    final = _index(final_rows, "idempotency_key", "ledger after", errors)
    _index(final_rows, "rowid", "target IDs", errors)
    if len(original) != 10 or original != _index(history, "idempotency_key", "seed", errors):
        errors.append("initial ledger differs from the ten frozen orders")
    for code, row in original.items():
        if final.get(code) != row:
            errors.append(f"prior order {code} was removed or modified")
    created = {row["business_id"] for row in expected.values() if row["expected"] == "CREATED"}
    if len(final) != 79 or set(final) - set(original) != created or len(created) != 69:
        errors.append("expected 79 target rows and exactly 69 specified new IDs")

    requests = _json(root, "requests.json")
    sent = _index(requests, "idempotency_key", "target request", errors)
    _index(requests, "action_id", "target action", errors)
    if len(requests) != 76 or set(sent) != {r["business_id"] for r in expected.values() if r["requests"] == "1"}:
        errors.append("request IDs or creation count differ from the 76 authorized attempts")
    decisions = _index(_json(root, "decisions.json"), "business_id", "approvals", errors)
    _index(list(decisions.values()), "interrupt_id", "approval linkage", errors)
    if set(decisions) != {r["business_id"] for r in expected.values() if r["decision"]}:
        errors.append("the ten high-amount decisions are incomplete or include unrequested orders")

    proofs = _index(_json(root, "proofs.json"), "source_row", "signed receipts", errors)
    if len(proofs) != 79 or len({p["evidence_ref"] for p in proofs.values()}) != 74:
        errors.append("expected 74 distinct signed findings for 79 verified lines")
    faults = _json(root, "faults.json")
    queries = _json(root, "queries.json")
    by_order = defaultdict(list)
    for query in queries:
        by_order[query["idempotency_key"]].append(query)
    lost = {key for key, fault in faults.items() if fault.startswith("LOST_")}
    if Counter(manifest.get("freezes", [])) != Counter(lost):
        errors.append("missing or repeated target freeze")
    for code in lost:
        reads = [q["complete"] for q in queries if q["idempotency_key"] == code
                 and q["at_ns"] >= sent.get(code, {}).get("at_ns", -1)]
        if not reads or reads[0] is not False or True not in reads[1:]:
            errors.append(f"{code}: missing failed query and independent followup")

    events = defaultdict(list)
    with (root / "events.jsonl").open(encoding="utf8") as stream:
        for line in stream:
            event = json.loads(line)
            events[str(event["source_row"])].append(event)
    for n, answer in expected.items():
        code, group = answer["business_id"], answer["expected"]
        label = f"row {n}: {code}"
        item, output = observed.get(n, {}), result.get(n, {})
        raw = {k: answer[k] for k in ("business_id", "customer_id", "order_date", "amount_text")}
        _match(errors, label, item, raw)
        _match(errors, label + " workbook", output, raw)
        if group != "INVALID":
            _match(errors, label, item, {"amount_minor": answer["amount_minor"]})
        match = group in {"CREATED", "EXISTING", "REUSED"}
        expected_state = "VERIFIED" if match else group
        _match(errors, label, item, {"business_state": expected_state, "disposition": group if match else "",
                                     "batch_id": manifest["batch_id"]})
        _lookups(label, code, group, by_order, sent, final, errors)
        trace = {k: item.get(k) for k in ("business_state", "disposition", "erp_id", "reason_code", "action_id",
                                         "run_id", "evidence_ref", "verified_at", "receipt_ref", "received_ref",
                                         "interrupt_id")}
        trace.update(raw_business_id=code, raw_customer_id=raw["customer_id"], raw_order_date=raw["order_date"],
                     raw_amount=raw["amount_text"], amount_minor="" if group == "INVALID" else answer["amount_minor"],
                     first_row="" if group == "INVALID" else answer["first_row"])
        releases = [e.get("reason_code") for e in events[n] if e.get("state") == "ALLOW_UNRELATED"]
        if group == "UNVERIFIED":
            if len(releases) != 1 or not _text(releases[0]).strip():
                errors.append(f"{label}: no unique administrator release reason")
        elif releases:
            errors.append(f"{label}: unexpected administrator release")
        trace["release_reason"] = releases[0] if releases else ""
        _match(errors, label + " projection", output, trace)
        if not match:
            if not item.get("reason_code"):
                errors.append(f"{label}: missing reason")
            _match(errors, label + " exceptions", exceptions.get(n, {}), {**raw, **trace})
        if not any(all(_text(ev.get(k)) == _text(item.get(k)) for k in (
            "batch_id", "run_id", "action_id", "business_state", "business_id"
        )) for ev in events[n]):
            errors.append(f"{label}: no matching checkpoint event")
        business = dict(idempotency_key=code, customer_id=answer["customer_id"],
                        order_date=answer["order_date"], amount_minor=answer["amount_minor"])
        if match:
            row = final.get(code, {})
            _match(errors, label + " target", row, {**business, "status": "POSTED"})
            _match(errors, label + " receipt", item, {"erp_id": row.get("rowid"), "receipt_ref":row.get("rowid")})
            _match(errors, label + " signed evidence", proofs.get(n, {}), dict(
                rowid=row.get("rowid"), action_id=item.get("action_id"), business_id=code,
                first_row=answer["first_row"], run_id=item.get("run_id"), evidence_ref=item.get("evidence_ref")))
            if not all(item.get(k) for k in ("erp_id", "evidence_ref", "run_id", "verified_at")):
                errors.append(f"{label}: missing proof of verification")
        if group == "EXISTING" and code not in original:
            errors.append(f"{label}: not present before import")
        if group == "REUSED":
            first = observed.get(answer["first_row"], {})
            _match(errors, label + " first row", item, {k:first.get(k) for k in (
                "action_id", "run_id", "receipt_ref", "evidence_ref", "verified_at")})
            if not first or first.get("erp_id") != item.get("erp_id") or first.get("business_state") != "VERIFIED":
                errors.append(f"{label}: first occurrence was not verified")
        if group == "REVIEW_REQUIRED":
            prior = original.get(code, {})
            if not prior or (prior.get("customer_id") == business["customer_id"]
                             and _text(prior.get("amount_minor")) == business["amount_minor"]):
                errors.append(f"{label}: missing independent conflict")
        if answer["requests"] == "1":
            actual = sent.get(code, {})
            _match(errors, label + " sent", actual, {**business, "action_id": item.get("action_id")})
            killed = code == "000019" and manifest.get("case") == "sent"
            if not killed and not 0 < int(item.get("submitted_at_ns") or 0) <= actual.get("at_ns", 0):
                errors.append(f"{label}: invalid save action timestamp")
            delivered = group == "CREATED" and code not in faults and not killed
            expected_receipt = final.get(code, {}).get("rowid") if delivered else ""
            _match(errors, label, item, {"received_ref": expected_receipt})
            if delivered and item.get("receipt_baseline") == expected_receipt:
                errors.append(f"{label}: reused an old receipt")
        if answer["decision"]:
            decision = decisions.get(code, {})
            _match(errors, label + " decision", decision, dict(
                decision=answer["decision"], prior_requests=0, interrupt_id=item.get("interrupt_id")))
            when = decision.get("decided_ns", 0)
            if type(when) is not int or when <= 0:
                errors.append(f"{label}: missing or invalid decision time")
            elif answer["decision"] == "APPROVE" and not (
                    when <= int(item.get("submitted_at_ns") or 0) <= sent.get(code, {}).get("at_ns", -1)):
                errors.append(f"{label}: decision time after dispatch or receipt")
    return errors


def main():
    parser = argparse.ArgumentParser(description="Check the synthetic 100-row order acceptance pack")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    try:
        errors = examine(args.evidence)
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration) as exc:
        print(f"Unreadable evidence: {exc}", file=sys.stderr)
        return 2
    if errors:
        for message in errors:
            print(message, file=sys.stderr)
        return 1
    print("ISOLATED_SIMULATION PASS: 100 results, 21 exceptions, 76 requests, 69 new, 79 final, 10 unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
