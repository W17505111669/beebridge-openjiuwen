from __future__ import annotations

import pytest

from openjiuwen_plugin_conch_shadow_twin import (
    ConchShadowTwinSandbox,
    SecretLeakError,
    ShadowProfile,
    annotate_som,
    capture_sanitized_snapshot,
    verify_no_secret_leak,
)

SAMPLE_FORM = """<!DOCTYPE html>
<html><body>
  <form id="generic-form">
    <input id="ticket_no" name="ticket_no" />
    <input id="amount" name="amount" />
    <button id="btn-submit" type="button" onclick="fetch('/api/submit', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ticket_no: document.getElementById('ticket_no').value, amount: Number(document.getElementById('amount').value)})}).then(() => { const el=document.createElement('span'); el.id='done'; el.textContent='OK'; document.body.appendChild(el); })">Save</button>
  </form>
</body></html>"""


def test_sanitizer_blocks_secret_leaks() -> None:
    fake_tok = "sk-" + "1234567890" * 2
    snap = capture_sanitized_snapshot(
        "s1",
        "http://twin.local/submit.html",
        SAMPLE_FORM + f"<!-- Bearer {fake_tok} -->",
        registered_secrets=["MyProdPassword#88"],
    )
    assert fake_tok not in snap.sanitized_html
    with pytest.raises(SecretLeakError):
        verify_no_secret_leak("contains MyProdPassword#88 raw", ["MyProdPassword#88"])


@pytest.mark.asyncio
async def test_shadow_twin_offline_3_of_3_and_tamper_rejection() -> None:
    snap = capture_sanitized_snapshot("s2", "http://twin.local/submit.html", SAMPLE_FORM)
    sandbox = ConchShadowTwinSandbox(ShadowProfile(entry_path="/submit.html", write_paths=["/api/submit"]))

    async def _act(page, tc) -> None:
        png, marks = await annotate_som(page)
        assert len(png) > 2000 and len(marks) >= 3
        await page.fill("#ticket_no", tc["idempotency_key"])
        await page.fill("#amount", str(tc["amount"]))
        await page.click("#btn-submit")
        await page.wait_for_selector("#done")

    cases = [
        {"idempotency_key": "ST-1", "amount": 100.0},
        {"idempotency_key": "ST-2", "amount": 950.25},
        {"idempotency_key": "ST-3", "amount": 4999.0},
    ]
    ok_rep = await sandbox.verify_invariants(snap, _act, cases, simulate_tamper=False)
    assert ok_rep.status == "VERIFIED_READY_FOR_APPROVAL"
    assert ok_rep.passed_count == 3 and ok_rep.total_count == 3
    assert ok_rep.outbound_prod_calls == 0
    assert len(ok_rep.intercepted_writes) == 3

    bad_rep = await sandbox.verify_invariants(snap, _act, cases, simulate_tamper=True)
    assert bad_rep.status == "REJECTED"
    assert bad_rep.passed_count == 0
