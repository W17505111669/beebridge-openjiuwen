"""Offline browser-target regressions. No downloads, original user profile or business account."""
import json
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.manual.business import web_apps as web


STOCK = {"reference": "BB-STOCK-001", "item": "Sample bolts", "quantity": "20"}
POS = {"reference": "BB-POS-001", "clams": "2", "crab_cake": "1", "cash": "20.00"}
RECEIPT = (
    "Clams (6) @ $3.50 x2\nCrab Cake @ $6.00 x1\n\nTOTAL: 13.00\nTENDERED:20\n"
    "ON:12/01/2021 16:09\nTerm. ID: example\nRecpt ID: 1002"
)


def test_exact_totals_and_synthetic_identities():
    assert web._validate("stock", STOCK) == 0
    assert web._validate("pos", POS) == 1300
    assert web._validate("pos", dict(POS, clams="1", cash="9.50")) == 950
    assert web._validate("stock", dict(STOCK, item="样品螺栓")) == 0
    record = web._parse_receipt(RECEIPT)
    assert record == {"id": "1002", "values": {"clams": "2", "crab_cake": "1", "cash": "20.00"}}
    assert "example" not in json.dumps(record)


@pytest.mark.parametrize("tag, value", [
    ("stock", dict(STOCK, quantity="-1")),
    ("stock", dict(STOCK, quantity="0")),
    ("stock", dict(STOCK, item="<bad>")),
    ("stock", dict(STOCK, reference="real-order")),
    ("stock", dict(STOCK, reference="BB-STOCK-001\n")),
    ("stock", dict(STOCK, quantity=2)),
    ("pos", dict(POS, cash="12.99")),
    ("pos", dict(POS, cash="13.000")),
    ("pos", dict(POS, clams="2.0")),
    ("pos", dict(POS, selector="#btn_Print")),
    ("pos", dict(POS, cash="credit")),
    ("pos", {"reference": "BB-POS-1"}),
])
def test_invalid_plans(tag, value):
    with pytest.raises(ValueError):
        web._validate(tag, value)


@pytest.mark.parametrize("old, new", [
    ("x2", "x3"), ("$6.00", "$6.01"), ("13.00", "12.00"), ("1002", "unknown"),
    ("TENDERED:20", "TENDERED:12"), ("Crab Cake", "Substitute"),
])
def test_mismatched_ticket_fails_closed(old, new):
    with pytest.raises(ValueError):
        web._parse_receipt(RECEIPT.replace(old, new))


def test_changed_package_must_not_load(tmp_path):
    (tmp_path / "Stock-Journal.zip").write_bytes(b"not the frozen release")
    with pytest.raises(ValueError, match="checksum"):
        web._assets("stock", tmp_path)


def test_accept_only_trial_folder(monkeypatch,tmp_path):
    monkeypatch.setattr(web, "_REPO", tmp_path.resolve() / "BeeBridge-Dev")
    monkeypatch.setattr(web, "_CHECKS", tmp_path.resolve() / "Business-Checks")
    source = web._CHECKS / "stock-src"
    group = web._CHECKS / "qa" / "test001"
    monkeypatch.setattr(web, "_COPY", True)
    monkeypatch.setattr(web, "_CODE", group / "src")
    assert web._isolated_paths("stock", group / "stock", source) == (group / "stock", source)
    for invalid in (group / "pos", group / "src", group.parent / "other" / "stock", source / "stock"):
        with pytest.raises(ValueError):
            web._isolated_paths("stock", invalid, source)
    with pytest.raises(ValueError):
        web._isolated_paths("stock", group / "stock", group / "src")


@pytest.mark.parametrize("method, url, accepted", [
    ("GET", "http://127.0.0.1:4321/index.html", True),
    ("GET", "http://127.0.0.1:4321/admin.html", False),
    ("GET", "http://127.0.0.1:4321/index.html?payload=anything", False),
    ("GET", "http://127.0.0.1:4322/index.html", False),
    ("GET", "https://example.invalid/index.html", False),
    ("POST", "http://127.0.0.1:4321/index.html", False),
])
def test_request_policy_is_exact_and_offline(method, url, accepted):
    route = Mock(request=SimpleNamespace(method=method, url=url))
    target = SimpleNamespace(_files={"index.html": b"frozen"}, _origin="http://127.0.0.1:4321/", _log=Mock())
    web._Target._route(target, route)
    route.continue_.assert_not_called()
    if accepted:
        route.abort.assert_not_called()
        headers = route.fulfill.call_args.kwargs["headers"]
        assert "connect-src 'none'" in headers["Content-Security-Policy"]
        assert "worker-src 'none'" in headers["Content-Security-Policy"]
    else:
        route.fulfill.assert_not_called()
        route.abort.assert_called_once()


@pytest.mark.skipif(os.environ.get("BEEBRIDGE_WEB_TRIAL") != "1", reason="Opt in to real isolated browser QA")
def test_real_targets_round_trip_and_block_duplicate():
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    from packages.swarm_agents.business_pilot import BusinessPilot
    source = Path(web._CHECKS) / "stock-src"
    trial = web._CODE.parent if web._COPY else Path(tempfile.mkdtemp(prefix="test-", dir=source))
    with ExitStack() as cleanup:
        targets = []
        for tag in ("stock", "pos"):
            target = web.make_web(tag, trial / tag, source)
            targets.append(target)
            cleanup.callback(target.close)
        assert targets[0].instance != targets[1].instance
        for target in targets:
            target.observe()
            assert target.records() == []
            runtime = trial / ("runtime-" + target.tag)
            runtime.mkdir()
            pilot = BusinessPilot(runtime, target, AuditLedger(runtime / "audit_ledger.json"), lambda: 50000)
            preview = pilot.preview(target.sample)
            assert preview["allowed"] and preview["existing"] == 0
            done = pilot.execute(target.sample, preview["token"], True)
            assert done["verified"] and done["save_attempts"] == 1 and target._generation == 2
            first = target.records()
            assert len(first) == 1 and target.matches(first[0], target.sample)
            assert done["readback"] == first[0]["values"]
            assert pilot.preview(target.sample)["reason"] == "DUPLICATE"
            for ref in (target.sample["reference"], target.sample["reference"] + "X"):
                with pytest.raises(ValueError, match="STALE_PREVIEW"):
                    pilot.execute(dict(target.sample, reference=ref), preview["token"], True)
            assert target.records() == first
            proof = web.witness(target)
            if target.tag == "stock":
                assert proof["balance"] == 20 and proof["entry"]["ref"] == STOCK["reference"]
            else:
                assert proof["count"] == 1 and proof["receipt"] == first[0]["id"]
            events = (trial / target.tag / "web-events.jsonl").read_text(encoding="utf8")
            assert '"method": "POST"' not in events
