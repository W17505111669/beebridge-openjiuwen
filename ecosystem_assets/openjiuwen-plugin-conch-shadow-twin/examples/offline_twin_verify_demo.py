"""Example: Verify an offline Shadow Twin invariant suite with zero outbound production calls."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openjiuwen_plugin_conch_shadow_twin import (
    ConchShadowTwinSandbox,
    ShadowProfile,
    annotate_som,
    capture_sanitized_snapshot,
)

SAMPLE_HTML = """<!DOCTYPE html>
<html><body>
  <form id="ticket-form">
    <input id="ticket_no" name="ticket_no" type="text" />
    <input id="amount" name="amount" type="number" />
    <button id="btn-submit" type="button" onclick="fetch('/api/submit', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ticket_no: document.getElementById('ticket_no').value, amount: Number(document.getElementById('amount').value)})}).then(() => { const d=document.createElement('div'); d.id='ok'; d.textContent='OK'; document.body.appendChild(d); })">Submit</button>
  </form>
</body></html>"""


async def main() -> None:
    snap = capture_sanitized_snapshot(
        "snap_demo_001",
        "http://offline-legacy.local/submit.html",
        SAMPLE_HTML,
        registered_secrets=["DummyProdSecret99!"],
    )
    sandbox = ConchShadowTwinSandbox(ShadowProfile(entry_path="/submit.html", write_paths=["/api/submit"]))

    async def agent_action(page, tc) -> None:
        _, marks = await annotate_som(page)
        assert len(marks) >= 3
        await page.fill("#ticket_no", tc["idempotency_key"])
        await page.fill("#amount", str(tc["amount"]))
        await page.click("#btn-submit")
        await page.wait_for_selector("#ok")

    cases = [
        {"idempotency_key": "TWIN-EX-1", "amount": 1200.0},
        {"idempotency_key": "TWIN-EX-2", "amount": 25000.5},
        {"idempotency_key": "TWIN-EX-3", "amount": 880.0},
    ]
    report = await sandbox.verify_invariants(snap, agent_action, cases)
    assert report.status == "VERIFIED_READY_FOR_APPROVAL"
    assert report.outbound_prod_calls == 0
    print(json.dumps(report.model_dump(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
