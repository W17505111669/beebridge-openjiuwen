"""Independent checks for the frozen answers. No product modules or target adapter."""
import csv
import json
from collections import Counter
from contextlib import closing

import pytest
from openpyxl import load_workbook

from order_answer import freeze


def test_plan_fixture_contains_the_exact_boundary_cases(tmp_path):
    root = tmp_path / "frozen"
    freeze(root)
    with pytest.raises(FileExistsError):
        freeze(root)
    with closing(load_workbook(root / "input.xlsx", read_only=True, data_only=False)) as book:
        rows = list(book["订单"].values)[1:]
    assert len(rows) == 100 and rows[0][0] == "000001"
    assert [r[3] for r in rows[59:62]] == ["49999.99", "50000.00", "50000.01"]
    assert rows[75:80] == rows[:5]
    assert rows[85][0] is rows[86][1] is None and rows[87][2] == "2026-02-30"
    assert [r[3] for r in rows[88:90]] == ["0.001", "=2+1"]
    with (root / "expected.csv").open(encoding="utf-8-sig") as stream:
        answer = list(csv.DictReader(stream))
    assert [int(a["source_row"]) for a in answer] == list(range(2, 102))
    assert Counter(a["expected"] for a in answer) == {
        "CREATED": 69, "EXISTING": 5, "REUSED": 5, "REJECTED_BLOCKED": 4,
        "REVIEW_REQUIRED": 5, "INVALID": 5, "FAILED": 5, "UNVERIFIED": 2,
    }
    assert [a["decision"] for a in answer[60:70]] == ["APPROVE"] * 6 + ["REJECT"] * 4
    assert [a["amount_minor"] for a in answer[59:62]] == ["4999999", "5000000", "5000001"]
    history = json.loads((root / "history.json").read_text(encoding="utf8"))
    assert len(history) == 10
    assert history[0]["idempotency_key"] == "000071"
    assert history[5]["customer_id"] != rows[80][1]
    assert history[6]["amount_minor"] != int(answer[81]["amount_minor"])
    assert Counter(json.loads((root / "faults.json").read_text(encoding="utf8")).values()) == {
        "REJECT": 5, "LOST_SAVED": 3, "LOST_NOT_SAVED": 2,
    }
