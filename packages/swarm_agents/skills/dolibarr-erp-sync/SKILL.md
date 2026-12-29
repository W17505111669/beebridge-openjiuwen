---
name: dolibarr-erp-sync
description: Zero-token compiled Playwright skill for dolibarr-erp-sync (1.2.0)
version: 1.2.0
evolved_from: 1.1.0
zero_token_ready: true
---
# dolibarr-erp-sync (v1.2.0)

## 演进记录（openjiuwen EvolutionStore & WorkSwarm /evolve 自动生成）
- ~ Step 6 [L1_healed]: input.button-save[name='save'] -> #canvas-submit-btn

## 确定性步骤清单
1. `click` · expand_more_fields (`#morefieldslnk`)
2. `fill` · fill_vendor (`#name`)
3. `fill` · fill_idempotency_key (`#name_alias_input`)
4. `fill` · fill_tax_id (`#idprof1`)
5. `fill` · fill_amount (`#capital`)
6. `click_canvas` · submit_thirdparty (`#canvas-submit-btn`)

## 编译产出的确定性 Playwright 指令 (0 Token)
```python
async def run_dolibarr_erp_sync(page, payload, vault, secret_handle, base_url=None):
    if base_url:
        await page.goto(f'{base_url}/index.php', wait_until='domcontentloaded')
        await page.fill('#username', 'admin')
        await vault.safe_fill_secret(page, '#password', secret_handle)
        await page.click("input[type='submit']")
    await page.goto('http://127.0.0.1:8101/societe/card.php?leftmenu=thirdparties&action=create', wait_until='domcontentloaded')
    await page.locator('#morefieldslnk').click()
    await page.locator('#name').fill(str(payload['vendor']))
    await page.locator('#name_alias_input').fill(str(payload['idempotency_key']))
    await page.locator('#idprof1').fill(str(payload['tax_id']))
    await page.locator('#capital').fill(str(payload['amount']))
    box = await page.locator('#canvas-submit-btn').bounding_box()
    await page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
```

<!-- evolution-index-start -->
## Evolution Experiences

Use this section as an index of lessons learned from previous executions. Before applying this skill, check whether the current task matches any listed experience summary. If it matches, read the linked detail section first and use the guidance while planning and executing the task.

For narrative guidance, read the relevant `evolution/*.md#...` detail section. For reusable helper code, first review `evolution/scripts/_index.md`, then inspect the specific script source before adapting or running it. Scripts are implementation aids, not mandatory steps.

This skill has accumulated **9** evolution experiences (9 body).

### Experience Index

| Summary | Type | Score | Detail |
|---------|------|-------|--------|
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_66340578](evolution/instructions.md#ev_66340578) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_78703093](evolution/instructions.md#ev_78703093) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_526c0966](evolution/instructions.md#ev_526c0966) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_ca22dc1d](evolution/instructions.md#ev_ca22dc1d) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_26f1451a](evolution/instructions.md#ev_26f1451a) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_d4012959](evolution/instructions.md#ev_d4012959) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_8152b6db](evolution/instructions.md#ev_8152b6db) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_a51bc1e4](evolution/instructions.md#ev_a51bc1e4) |
| JIT compile v1.2.0 after twin 3/3 verification (ui_drift) | Instructions | 1.00 | [evolution/instructions.md#ev_1828b258](evolution/instructions.md#ev_1828b258) |

*Last updated: 2026-12-04T02:32:29+00:00*
<!-- evolution-index-end -->
