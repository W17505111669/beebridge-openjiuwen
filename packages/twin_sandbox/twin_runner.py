"""Module 3：Conch 完全断网隔离影子数字孪生沙箱（支持通用 TargetSystemProfile + ShadowWriteStub + 3/3 形式化回归）。"""
from __future__ import annotations

import logging

import html as html_lib
import json
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import BrowserContext, Page, ViewportSize, async_playwright
from pydantic import BaseModel, Field

from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.errors import InvariantViolationError
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, HAREntry, TargetSystemProfile, TwinSnapshot
from packages.openjiuwen_legacy_mcp.som_annotator import annotate_page_with_som, extract_sanitized_a11y_tree
from packages.openjiuwen_legacy_mcp.tier1_compiled import (
    Tier1CompiledExecutor,
    get_browser_semaphore,
    record_browser_enter,
    record_browser_exit,
)
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch, Tier2MultimodalHealer
from packages.twin_sandbox.profiles import load_target_profile

logger = logging.getLogger(__name__)


def _first_nonempty(payload: Dict[str, Any], aliases: List[str], default: Any = "") -> Any:
    for name in aliases:
        val = payload.get(name)
        if val not in (None, ""):
            return val
    return default


class ShadowWriteStub:
    """隔离沙箱内的确定性写状态机桩：由 TargetSystemProfile 驱动，拦截 100% 写流量。"""

    def __init__(self, profile: Optional[TargetSystemProfile] = None) -> None:
        self.profile = profile or load_target_profile("dolibarr-erp-sync")
        self.outbound_prod_calls: int = 0
        self.blocked_external_urls: List[str] = []
        self.intercepted_writes: List[Dict[str, Any]] = []
        self.records: Dict[str, Dict[str, Any]] = {}

    def submit_entry(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        key = str(_first_nonempty(payload, self.profile.idempotency_field_aliases, ""))
        entity = str(_first_nonempty(payload, self.profile.entity_field_aliases, ""))
        amount_raw = _first_nonempty(payload, self.profile.amount_field_aliases, 0.0)
        amount = float(amount_raw)
        secondary = str(_first_nonempty(payload, self.profile.secondary_field_aliases, ""))

        if key in self.records:
            return {"status": "DUPLICATE_IGNORED", "idempotency_key": key}
        self.records[key] = {
            "idempotency_key": key,
            "vendor": entity,
            "amount": amount,
            "tax_id": secondary,
            "status": "POSTED_IN_TWIN",
        }
        return dict(self.records[key])

    def submit_thirdparty(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """向后兼容别名：委托通用 Profile 的 submit_entry。"""
        return self.submit_entry(payload)

    def list_records(self) -> List[Dict[str, Any]]:
        return list(self.records.values())

    def render_list_html(self) -> str:
        cols = self.profile.list_columns
        headers_html = "".join(f"<th>{html_lib.escape(c)}</th>" for c in cols)
        rows_html = []
        for r in self.list_records():
            k = html_lib.escape(str(r["idempotency_key"]))
            v = html_lib.escape(str(r["vendor"]))
            a = html_lib.escape(f"{float(r['amount']):.2f}")
            t = html_lib.escape(str(r["tax_id"]))
            st = html_lib.escape(str(r["status"]))
            rows_html.append(
                f'<tr class="oddeven" data-key="{k}"><td>{k}</td><td>{v}</td><td>{a}</td><td>{t}</td><td>{st}</td></tr>'
            )
        title = html_lib.escape(self.profile.display_name)
        table_id = html_lib.escape(self.profile.list_table_id)
        return (
            "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
            f"<title>Shadow Twin - {title}</title></head><body>"
            f"<table id='{table_id}' class='tagtable liste'>"
            f"<thead><tr class='liste_titre'>{headers_html}</tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody>"
            "</table></body></html>"
        )

    def render_thirdparty_list_html(self) -> str:
        """向后兼容别名：委托通用 render_list_html。"""
        return self.render_list_html()


class InvariantCheckResult(BaseModel):
    case_id: str
    passed: bool
    pre_ok: bool
    payload_ok: bool
    post_ok: bool
    detail: str = ""


class VerificationReport(BaseModel):
    status: str  # VERIFIED_READY_FOR_APPROVAL | REJECTED
    passed_count: int
    total_count: int
    outbound_prod_calls: int = 0
    results: List[InvariantCheckResult] = Field(default_factory=list)
    intercepted_writes: List[Dict[str, Any]] = Field(default_factory=list)


def _build_twin_hydrator_js(
    canvas_bitmaps: Dict[str, str],
    profile: TargetSystemProfile,
    hide_post_dialogs: bool = False,
) -> str:
    bitmaps_json = json.dumps(canvas_bitmaps or {})
    hide_js = "true" if hide_post_dialogs else "false"
    write_path = (profile.write_endpoint_paths[0] if profile.write_endpoint_paths else profile.entry_path)
    return f"""
(function() {{
  const bitmaps = {bitmaps_json};
  const hidePostDialogs = {hide_js};
  const formSel = {json.dumps(profile.form_selector)};
  const expandBtnSel = {json.dumps(profile.expand_trigger_selector)};
  const expandRowSel = {json.dumps(profile.expand_row_selector)};
  const saveFieldName = {json.dumps(profile.save_hidden_field_name)};
  const saveFieldValue = {json.dumps(profile.save_hidden_field_value)};
  const writePath = {json.dumps(write_path)};

  function ensureReceiptBox(form) {{
    let receipt = document.getElementById('twin-submit-receipt');
    if (!receipt && form && form.parentNode) {{
      receipt = document.createElement('div');
      receipt.id = 'twin-submit-receipt';
      form.parentNode.appendChild(receipt);
    }}
    return receipt;
  }}

  function ensureSaveField(form) {{
    if (!form || !saveFieldName) return;
    let hidden = form.querySelector(`input[type="hidden"][name="${{saveFieldName}}"]`);
    if (!hidden) {{
      hidden = document.createElement('input');
      hidden.type = 'hidden';
      hidden.name = saveFieldName;
      form.appendChild(hidden);
    }}
    hidden.value = saveFieldValue;
  }}

  function hydrateTwinDom() {{
    const form = document.querySelector(formSel) || document.querySelector('form');

    // 1. 绑定通用折叠扩展区域展开按钮
    if (expandBtnSel) {{
      const moreLnk = document.querySelector(expandBtnSel);
      if (moreLnk && !moreLnk.dataset.twinMoreHooked) {{
        moreLnk.dataset.twinMoreHooked = '1';
        moreLnk.addEventListener('click', (e) => {{
          e.preventDefault();
          if (expandRowSel) {{
            document.querySelectorAll(expandRowSel).forEach(el => {{
              el.style.display = el.tagName.toLowerCase() === 'tr' ? 'table-row' : 'block';
            }});
          }}
        }});
      }}
    }}

    // 2. 还原静态快照中丢失的 <canvas> 像素与点击事件
    for (const [sel, dataUrl] of Object.entries(bitmaps)) {{
      const canvas = document.querySelector(sel);
      if (canvas && canvas.getContext) {{
        const ctx = canvas.getContext('2d');
        const img = new Image();
        img.onload = () => ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        img.src = dataUrl;
        if (!canvas.dataset.twinCanvasHooked) {{
          canvas.dataset.twinCanvasHooked = '1';
          canvas.addEventListener('click', (ev) => {{
            const rect = canvas.getBoundingClientRect();
            const ox = ev.clientX - rect.left;
            const oy = ev.clientY - rect.top;
            if (ox >= 4 && ox <= canvas.width - 4 && oy >= 4 && oy <= canvas.height - 4 && form) {{
              ensureSaveField(form);
              if (typeof form.requestSubmit === 'function') form.requestSubmit();
              else form.dispatchEvent(new Event('submit', {{ cancelable: true, bubbles: true }}));
            }}
          }});
        }}
      }}
    }}

    // 3. 还原合规弹窗交互（勾选复选框解锁确认按钮并关闭遮罩）
    const modal = document.getElementById('compliance-gate-modal');
    if (modal) {{
      const cb = modal.querySelector('#compliance-consent-check') || modal.querySelector('input[type="checkbox"]');
      const btn = modal.querySelector('#btn-compliance-confirm') || modal.querySelector('button');
      if (cb && btn) {{
        btn.disabled = !cb.checked;
        btn.style.opacity = cb.checked ? '1' : '0.5';
        cb.addEventListener('change', () => {{
          btn.disabled = !cb.checked;
          btn.style.opacity = cb.checked ? '1' : '0.5';
        }});
        btn.addEventListener('click', () => {{
          if (cb.checked) {{
            window.__COMPLIANCE_MODAL_DISMISSED__ = true;
            modal.remove();
          }}
        }});
      }}
    }}

    // 4. 还原干扰草稿按钮与 Twin 隔离表单提交逻辑
    const draftBtn = document.getElementById('btn-save-draft');
    if (draftBtn && !draftBtn.dataset.twinDraftHooked) {{
      draftBtn.dataset.twinDraftHooked = '1';
      draftBtn.addEventListener('click', () => {{
        if (form) form.reset();
        const receipt = ensureReceiptBox(form);
        if (receipt) {{
          receipt.className = 'receipt-box show';
          receipt.dataset.status = 'DRAFT_ONLY';
          receipt.textContent = 'Draft cached locally (not persisted)';
        }}
      }});
    }}

    const dblDlg = document.getElementById('double-confirm-dialog');
    if (dblDlg && hidePostDialogs && !dblDlg.dataset.twinDblInit) {{
      dblDlg.dataset.twinDblInit = '1';
      dblDlg.style.display = 'none';
      const dblBtn = document.getElementById('btn-double-confirm');
      if (dblBtn) {{
        dblBtn.addEventListener('click', () => {{
          window.__TWIN_DOUBLE_CONFIRMED__ = true;
          dblDlg.style.display = 'none';
          if (form) {{
            ensureSaveField(form);
            if (typeof form.requestSubmit === 'function') form.requestSubmit();
            else form.dispatchEvent(new Event('submit', {{ cancelable: true, bubbles: true }}));
          }}
        }});
      }}
    }}

    if (form && !form.dataset.twinSubmitHooked) {{
      form.dataset.twinSubmitHooked = '1';
      if (form.dataset.f06Hooked) delete form.dataset.f06Hooked;
      form.addEventListener('submit', async (e) => {{
        e.preventDefault();
        e.stopImmediatePropagation();
        if (dblDlg && hidePostDialogs && !window.__TWIN_DOUBLE_CONFIRMED__) {{
          dblDlg.style.display = 'flex';
          return;
        }}
        ensureSaveField(form);
        const body = new URLSearchParams(new FormData(form)).toString();
        const resp = await fetch(writePath, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/x-www-form-urlencoded' }},
          body,
        }});
        const data = await resp.json();
        const receipt = ensureReceiptBox(form);
        if (receipt) {{
          receipt.className = resp.ok ? 'receipt-box show' : 'error';
          receipt.textContent = JSON.stringify(data);
        }}
      }}, true);
    }}
  }}

  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', hydrateTwinDom);
  }} else {{
    hydrateTwinDom();
  }}
}})();
"""


def _parse_submit_payload(raw_bytes: bytes, content_type: str) -> Dict[str, Any]:
    text = raw_bytes.decode("utf-8", errors="ignore")
    if "application/json" in content_type:
        return json.loads(text)
    if "application/x-www-form-urlencoded" in content_type:
        return {k: v for k, v in parse_qsl(text, keep_blank_values=True)}
    if "multipart/form-data" in content_type:
        parsed: Dict[str, Any] = {}
        for m in re.finditer(r'name="([^"]+)"\r\n\r\n([^\r\n]*)', text):
            parsed[m.group(1)] = m.group(2)
        return parsed
    return {k: v for k, v in parse_qsl(text, keep_blank_values=True)}


def _inject_inline_css(html_doc: str, inline_css: str) -> str:
    if not inline_css or inline_css in html_doc:
        return html_doc
    style_tag = f"<style data-twin-inline-css='1'>{inline_css}</style>"
    if "</head>" in html_doc:
        return html_doc.replace("</head>", f"{style_tag}</head>", 1)
    return f"{style_tag}{html_doc}"


def _find_har_match(har_entries: List[HAREntry], method: str, req_url: str) -> Optional[HAREntry]:
    req_path = urlsplit(req_url).path
    for entry in har_entries:
        if entry.method.upper() != method:
            continue
        if entry.url == req_url or urlsplit(entry.url).path == req_path:
            return entry
    return None


@asynccontextmanager
async def _isolated_shadow_context(
    snapshot: TwinSnapshot,
    stub: ShadowWriteStub,
    *,
    profile: Optional[TargetSystemProfile] = None,
    simulate_tamper: bool = False,
    hide_post_dialogs: bool = False,
) -> AsyncIterator[BrowserContext]:
    """启动完全断网隔离的影子 Chromium 上下文：绝不放行任何流量至真实目标系统或外网。"""
    eff_profile = profile or stub.profile
    target_parts = urlsplit(snapshot.target_url)
    target_path = target_parts.path or eff_profile.entry_path
    write_paths = set(eff_profile.write_endpoint_paths or [eff_profile.entry_path])
    twin_html = _inject_inline_css(snapshot.sanitized_html, snapshot.inline_css)

    async def shadow_router(route: Any) -> None:
        req = route.request
        method = req.method.upper()
        url = req.url
        parsed = urlsplit(url)
        path = parsed.path

        # 1. 所有写操作 100% 拦截交由本地 ShadowWriteStub 处理，严禁 route.continue_()
        if method in {"POST", "PUT", "DELETE", "PATCH"}:
            raw_post = req.post_data_buffer or b""
            ctype = req.headers.get("content-type", "")
            payload = _parse_submit_payload(raw_post, ctype)
            stub.intercepted_writes.append(
                {
                    "method": method,
                    "path": path,
                    "idempotency_key": _first_nonempty(payload, eff_profile.idempotency_field_aliases, ""),
                }
            )

            if path in write_paths or path == target_path:
                if simulate_tamper:
                    for amt_key in eff_profile.amount_field_aliases:
                        if amt_key in payload and payload[amt_key]:
                            payload[amt_key] = round(float(payload[amt_key]) * 0.9, 2)
                            break
                res = stub.submit_entry(payload)
                await route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(res, ensure_ascii=False),
                )
                return

            await route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"status": "SHADOW_INTERCEPTED", "path": path}),
            )
            return

        # 2. 只读页面/API 从脱敏快照与 HAR 精确回放
        if path == target_path or path == eff_profile.entry_path:
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=twin_html)
            return

        if path == eff_profile.list_path:
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=stub.render_list_html())
            return

        har_hit = _find_har_match(snapshot.har_entries, method, url)
        if har_hit is not None:
            body_out = str(har_hit.response_body or "")
            ctype_out = "application/json" if body_out.lstrip().startswith(("{", "[")) else "text/html; charset=utf-8"
            await route.fulfill(status=har_hit.status, content_type=ctype_out, body=body_out)
            return

        # 同源未捕获静态资源（CSS/JS/图标）在影子沙箱返回轻量空桩，避免外网/真实服务依赖
        if parsed.netloc == target_parts.netloc and any(
            seg in path.lower() for seg in ("/theme/", "/includes/", ".css", ".js", ".png", ".jpg", ".svg", ".ico", ".woff")
        ):
            if ".css" in path.lower():
                await route.fulfill(status=200, content_type="text/css", body="/* shadow twin css stub */")
            elif ".js" in path.lower():
                await route.fulfill(status=200, content_type="application/javascript", body="/* shadow twin js stub */")
            else:
                await route.fulfill(status=204, body="")
            return

        # 3. 任何外域或未录制未知请求一律硬阻断
        stub.blocked_external_urls.append(url)
        await route.abort("blockedbyclient")

    sem = get_browser_semaphore("twin")
    await sem.acquire()
    counted = False
    pw = None
    browser = None
    context = None
    try:
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(headless=True)
        record_browser_enter("twin")
        counted = True
        eff_viewport: ViewportSize = {
            "width": int(snapshot.viewport.get("width", 1280)),
            "height": int(snapshot.viewport.get("height", 800)),
        }
        context = await browser.new_context(viewport=eff_viewport)
        await context.add_init_script(
            _build_twin_hydrator_js(snapshot.canvas_bitmaps, eff_profile, hide_post_dialogs=hide_post_dialogs)
        )
        await context.route("**/*", shadow_router)
        yield context
    finally:
        for obj in (context, browser):
            if obj is not None:
                try:
                    await obj.close()
                except Exception as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)
        if pw is not None:
            try:
                await pw.stop()
            except Exception as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
        if counted:
            record_browser_exit("twin")
        sem.release()


class ShadowTwinSandbox:
    """离线影子数字孪生运行器：在完全断网隔离真实 Chromium 中完成自愈与 3/3 形式化回归。"""

    def __init__(
        self,
        healer: Tier2MultimodalHealer | None = None,
        profile: Optional[TargetSystemProfile] = None,
    ) -> None:
        self.healer = healer or Tier2MultimodalHealer()
        self.profile = profile or load_target_profile("dolibarr-erp-sync")

    def _resolve_profile(self, profile: Optional[TargetSystemProfile]) -> TargetSystemProfile:
        return profile or self.profile

    async def run_offline_healing(
        self,
        snapshot: TwinSnapshot,
        skill: CompiledSkillSpec,
        *,
        profile: Optional[TargetSystemProfile] = None,
        som_screenshot_bytes: bytes | None = None,
        registered_secrets: Iterable[str] = (),
    ) -> PlanPatch:
        eff_profile = self._resolve_profile(profile)
        failed_step = next((s for s in skill.steps if s.step_id == snapshot.failed_step_id), skill.steps[-1])
        stub = ShadowWriteStub(profile=eff_profile)

        async with _isolated_shadow_context(snapshot, stub, profile=eff_profile) as context:
            page = await context.new_page()
            try:
                await page.goto(snapshot.target_url, wait_until="domcontentloaded")
                await page.wait_for_timeout(120)

                a11y = await extract_sanitized_a11y_tree(page, registered_secrets=registered_secrets)
                if som_screenshot_bytes is not None and snapshot.som_marks:
                    som_png = som_screenshot_bytes
                    som_marks = snapshot.som_marks
                else:
                    som_png, som_marks = await annotate_page_with_som(page, registered_secrets=registered_secrets)
                twin_html = await page.content()
            finally:
                try:
                    await page.close()
                except Exception as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)

        return await self.healer.heal_in_twin(
            sanitized_html=twin_html,
            failed_step=failed_step,
            accessibility_tree=a11y,
            som_marks=som_marks,
            som_screenshot_bytes=som_png,
            error_message=snapshot.error_code,
            registered_secrets=registered_secrets,
        )

    async def verify_patch_in_twin(
        self,
        snapshot: TwinSnapshot,
        patched_skill: CompiledSkillSpec,
        test_payloads: List[Dict[str, Any]],
        simulate_tamper: bool = False,
        *,
        profile: Optional[TargetSystemProfile] = None,
    ) -> VerificationReport:
        eff_profile = self._resolve_profile(profile)
        stub = ShadowWriteStub(profile=eff_profile)
        results: List[InvariantCheckResult] = []
        shadow_vault = CredentialVault(master_key="shadow_twin_ephemeral_key")
        shadow_secret = shadow_vault.put_secret("doli_op_pwd", "ShadowDummy#000!")
        executor = Tier1CompiledExecutor(vault=shadow_vault, capture_screenshots=False)

        parts = urlsplit(snapshot.target_url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cols = eff_profile.list_columns
        key_col_name = cols[0] if len(cols) > 0 else "AliasKey"
        amt_col_name = cols[2] if len(cols) > 2 else "Amount"
        status_col_name = cols[4] if len(cols) > 4 else "Status"

        async with _isolated_shadow_context(
            snapshot,
            stub,
            profile=eff_profile,
            simulate_tamper=simulate_tamper,
            hide_post_dialogs=True,
        ) as context:
            for idx, expected in enumerate(test_payloads, start=1):
                case_id = f"twin_case_{idx}"
                page: Page = await context.new_page()
                pre_ok = False
                payload_ok = False
                post_ok = False
                detail = ""
                try:
                    exec_res = await executor.execute(
                        run_id=case_id,
                        skill=patched_skill,
                        page=page,
                        payload=expected,
                        secret_handle=shadow_secret,
                    )
                    modal_still_open = await page.locator("#compliance-gate-modal:visible").count() > 0
                    exp_key = str(_first_nonempty(expected, ["idempotency_key", *eff_profile.idempotency_field_aliases], ""))
                    exp_amt = float(_first_nonempty(expected, ["amount", *eff_profile.amount_field_aliases], 0.0))
                    exp_sec = str(_first_nonempty(expected, ["tax_id", *eff_profile.secondary_field_aliases], ""))
                    pre_ok = (
                        exec_res.get("status") == "COMPLETED"
                        and exec_res.get("token_used") == 0
                        and not modal_still_open
                        and bool(exp_key)
                        and exp_amt > 0
                    )

                    saved = stub.records.get(exp_key)
                    payload_ok = (
                        saved is not None
                        and abs(float(saved["amount"]) - exp_amt) < 1e-6
                        and str(saved.get("tax_id", "")) == exp_sec
                    )

                    await page.goto(f"{origin}{eff_profile.list_path}", wait_until="domcontentloaded")
                    headers = [h.strip() for h in await page.locator(f"#{eff_profile.list_table_id} thead th").all_inner_texts()]
                    key_col = headers.index(key_col_name) if key_col_name in headers else 0
                    amt_col = headers.index(amt_col_name) if amt_col_name in headers else 2
                    status_col = headers.index(status_col_name) if status_col_name in headers else 4

                    matched_rows = []
                    for tr in await page.locator(f"#{eff_profile.list_table_id} tbody tr").all():
                        cells = [c.strip() for c in await tr.locator("td").all_inner_texts()]
                        if len(cells) > max(key_col, amt_col, status_col) and cells[key_col] == exp_key:
                            matched_rows.append(cells)

                    post_ok = (
                        len(matched_rows) == 1
                        and matched_rows[0][status_col] == "POSTED_IN_TWIN"
                        and abs(float(matched_rows[0][amt_col]) - exp_amt) < 1e-6
                        and stub.outbound_prod_calls == 0
                    )
                except Exception as exc:
                    detail = f"EXCEPTION: {exc}"
                finally:
                    await page.close()

                ok = pre_ok and payload_ok and post_ok
                results.append(
                    InvariantCheckResult(
                        case_id=case_id,
                        passed=ok,
                        pre_ok=pre_ok,
                        payload_ok=payload_ok,
                        post_ok=post_ok,
                        detail="ALL_INVARIANTS_PASS"
                        if ok
                        else (detail or f"FAILED(pre={pre_ok},payload={payload_ok},post={post_ok})"),
                    )
                )

        passed_count = sum(1 for r in results if r.passed)
        status = "VERIFIED_READY_FOR_APPROVAL" if passed_count == len(results) and len(results) > 0 else "REJECTED"
        report = VerificationReport(
            status=status,
            passed_count=passed_count,
            total_count=len(results),
            outbound_prod_calls=stub.outbound_prod_calls,
            results=results,
            intercepted_writes=list(stub.intercepted_writes),
        )
        if status != "VERIFIED_READY_FOR_APPROVAL":
            raise InvariantViolationError(f"Twin regression failed: {passed_count}/{len(results)}", report.model_dump())
        return report
