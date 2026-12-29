---
name: legacy-expense-portal
description: Zero-token compiled Playwright skill for legacy-expense-portal (1.1.0)
version: 1.1.0
evolved_from: 1.0.0
zero_token_ready: true
---
# legacy-expense-portal (v1.1.0)

## 演进记录（openjiuwen EvolutionStore & WorkSwarm /evolve 自动生成）
- ~ Step 6 [L1_healed]: #btn-submit-expense -> #canvas-submit-btn

## 确定性步骤清单
1. `goto` · open_profile_entry (`http://127.0.0.1:8104/expense/submit.html`)
2. `fill` · fill_idempotency_key (`#ticket_no`)
3. `fill` · fill_vendor (`#vendor_name`)
4. `fill` · fill_amount (`#expense_amount`)
5. `fill` · fill_tax_id (`#cost_center`)
6. `click_canvas` · submit_profile_entry (`#canvas-submit-btn`)

## 编译产出的确定性 Playwright 指令 (0 Token)
```python
async def run_legacy_expense_portal(page, payload, vault, secret_handle, base_url=None):
    if base_url:
        await page.goto(f'{base_url}/index.php', wait_until='domcontentloaded')
        await page.fill('#username', 'admin')
        await vault.safe_fill_secret(page, '#password', secret_handle)
        await page.click("input[type='submit']")
    await page.goto('http://127.0.0.1:8104/expense/submit.html', wait_until='domcontentloaded')
    await page.locator('#ticket_no').fill(str(payload['idempotency_key']))
    await page.locator('#vendor_name').fill(str(payload['vendor']))
    await page.locator('#expense_amount').fill(str(payload['amount']))
    await page.locator('#cost_center').fill(str(payload['tax_id']))
    box = await page.locator('#canvas-submit-btn').bounding_box()
    await page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
```

<!-- evolution-index-start -->
## Evolution Experiences

Use this section as an index of lessons learned from previous executions. Before applying this skill, check whether the current task matches any listed experience summary. If it matches, read the linked detail section first and use the guidance while planning and executing the task.

For narrative guidance, read the relevant `evolution/*.md#...` detail section. For reusable helper code, first review `evolution/scripts/_index.md`, then inspect the specific script source before adapting or running it. Scripts are implementation aids, not mandatory steps.

This skill has accumulated **2** evolution experiences (2 body).

### Experience Index

| Summary | Type | Score | Detail |
|---------|------|-------|--------|
| JIT compile v1.1.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_cb294c61](evolution/instructions.md#ev_cb294c61) |
| JIT compile v1.1.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_44d6e7e7](evolution/instructions.md#ev_44d6e7e7) |

*Last updated: 2026-12-03T13:38:38+00:00*
<!-- evolution-index-end -->
