"""Guard the distinction between a completed chain and a prepared single step."""
from copy import deepcopy

import pytest

from tests.manual.check_formlab_matrix import check


def snapshot(value="", events=(), attempts=(), orders=()):
    return dict(controls={"document": value}, events=list(events), attempts=list(attempts), orders=list(orders))


def fixture():
    scope = dict(version="v1", suite="windows", entry="API", mode="chain")
    order = {"number": "W-1", "customer": "A"}
    attempt = {"status": "created", "raw": order}
    planned = [
        dict(scope, case="open", status="WINDOW_OPENED", attempts=[], orders=[], events=["open"]),
        dict(scope, case="save", previous="open", status="COMPLETED", attempts=[attempt],
             orders=[order], events=["saved"]),
    ]
    opened = snapshot("W-1", ["open"])
    saved = snapshot("W-1", ["open", "saved"], [deepcopy(attempt)], [deepcopy(order)])
    rows = [
        dict(scope, case="open", target="A", run_id="1", status="WINDOW_OPENED",
             before=snapshot(), after=opened),
        dict(scope, case="save", target="A", run_id="2", status="COMPLETED",
             before=deepcopy(opened), after=saved),
    ]
    ledger = {key: deepcopy(saved[key]) for key in ("events", "attempts", "orders")}
    return planned, dict(exit_code=0, request_count=2, rows=rows), {"A": ledger}


def test_real_chain_requires_both_calls():
    plan, observed, ledgers = fixture()
    result = check(plan, observed, ledgers)
    assert result["ok"] and result["counts"] == {"matched": 2}
    observed["rows"].pop(0)
    result = check(plan, observed, ledgers)
    assert not result["ok"]
    assert result["counts"] == {"untested": 1, "blocked": 1}


def test_standalone_cannot_supply_a_missing_transition_even_on_driver_exit_zero():
    plan, observed, ledgers = fixture()
    observed["rows"][0].update(status="INPUT_UNVERIFIED", after=snapshot("W-1"))
    observed["rows"][1].update(mode="isolated", target="B")
    ledgers["B"] = ledgers["A"]
    ledgers["A"] = dict(events=[], attempts=[], orders=[])
    plan.append(dict(plan[1], previous=None, mode="isolated"))
    result = check(plan, observed, ledgers)
    assert not result["ok"]
    assert result["counts"] == {"failed": 1, "blocked": 1, "isolated": 1}
    assert result["rows"][0]["changes"] == {"document": ["", "W-1"]}


@pytest.mark.parametrize("defect", [
    "wrong_target", "version", "suite", "entry", "mode", "missing_snapshot", "extra_request",
    "missing_event", "extra_attempt", "wrong_customer", "wrong_answer", "nonzero_exit",
    "unexpected_ledger", "out_of_order", "duplicate_case", "unmarked_replay", "stale_snapshot",
])
def test_counts_and_process_exit_cannot_mask_bad_evidence(defect):
    plan, observed, ledgers = fixture()
    save = observed["rows"][1]
    if defect in {"version", "suite", "entry", "mode"}:
        save[defect] = "different"
    elif defect == "wrong_target":
        save["target"] = "B"
    elif defect == "missing_snapshot":
        del save["before"]["controls"]
    elif defect == "extra_request":
        observed["rows"].append(save)
    elif defect == "missing_event":
        save["after"]["events"].pop()
    elif defect == "extra_attempt":
        ledgers["A"]["attempts"].append("rejected")
    elif defect == "wrong_customer":
        ledgers["A"]["orders"][0]["customer"] = "B"
    elif defect == "wrong_answer":
        plan[1]["orders"] = [{"number": "W-1", "customer": "B"}]
    elif defect == "nonzero_exit":
        observed["exit_code"] = 1
    elif defect == "unexpected_ledger":
        ledgers["B"] = ledgers["A"]
    elif defect == "out_of_order":
        observed["rows"].reverse()
    elif defect == "duplicate_case":
        plan.append(plan[0])
    elif defect == "unmarked_replay":
        save["run_id"] = "1"
    elif defect == "stale_snapshot":
        save["before"]["controls"]["document"] = "W-2"
    assert not check(plan, observed, ledgers)["ok"]


def test_explicit_replay_needs_original_id_and_no_effects():
    plan, observed, ledgers = fixture()
    plan.append(dict(plan[1], case="replay", previous="save", replay_of="save", attempts=[], events=[], orders=[]))
    saved = observed["rows"][1]
    repeat = dict(saved, case="replay", before=deepcopy(saved["after"]))
    observed["rows"].append(repeat)
    observed["request_count"] = 3
    assert check(plan, observed, ledgers)["ok"]
    repeat["run_id"] = "3"
    assert not check(plan, observed, ledgers)["ok"]


def test_dry_run_with_unreported_input_is_a_failure():
    plan, observed, ledgers = fixture()
    plan[0].update(status="DRY_RUN", events=[])
    observed["rows"][0].update(status="DRY_RUN", after=snapshot("unexpected"))
    result = check(plan[:1], dict(exit_code=0, request_count=1, rows=observed["rows"][:1]),
                   {"A": dict(events=[], attempts=[], orders=[])})
    assert not result["ok"]
    assert result["rows"][0]["changes"] == {"document": ["", "unexpected"]}


def test_attempt_identity_matters_even_if_observer_and_ledger_agree():
    plan, observed, ledgers = fixture()
    observed["rows"][1]["after"]["attempts"][0]["raw"]["customer"] = "B"
    ledgers["A"]["attempts"][0]["raw"]["customer"] = "B"
    assert not check(plan, observed, ledgers)["ok"]


def test_successor_must_follow_last_snapshot_on_its_target():
    plan, observed, ledgers = fixture()
    plan.append(dict(plan[1], case="save-again"))
    observed["rows"].append(dict(deepcopy(observed["rows"][1]), case="save-again", run_id="3"))
    observed["request_count"] = 3
    assert not check(plan, observed, ledgers)["ok"]


def test_unverified_input_must_explicitly_allow_the_exact_delta():
    plan, observed, _ = fixture()
    plan[0].update(status="INPUT_UNVERIFIED", events=[])
    observed["rows"][0].update(status="INPUT_UNVERIFIED", after=snapshot("W-1"))
    observed.update(rows=observed["rows"][:1], request_count=1)
    ledger = {"A": dict(attempts=[], orders=[], events=[])}
    assert not check(plan[:1], observed, ledger)["ok"]
    plan[0]["changes"] = {"document": ["", "W-1"]}
    assert check(plan[:1], observed, ledger)["ok"]


@pytest.mark.parametrize("count", [1, 3, None])
def test_driver_request_count_must_be_independently_recorded(count):
    plan, observed, ledgers = fixture()
    observed["request_count"] = count
    assert not check(plan, observed, ledgers)["ok"]
