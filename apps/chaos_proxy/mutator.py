"""Step 3：实时老系统改版混沌注入器（HTML DOM 变异 + Playwright CDP Init Script 生成）。"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Set

from bs4 import BeautifulSoup

from apps.chaos_proxy.fault_catalog import FaultId


class ChaosMutator:
    """在不修改目标老系统源码前提下，对 HTML 响应与写载荷执行可控变异。"""

    def __init__(self, active_faults: Iterable[FaultId] = ()) -> None:
        self.active_faults: Set[FaultId] = set(active_faults)

    def mutate_html(self, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        submit_btn = soup.find("button", id="btn-submit-voucher")

        if FaultId.F01 in self.active_faults and submit_btn is not None:
            submit_btn["id"] = "btn-x92a-mutated"
            submit_btn["class"] = ["legacy-btn-v2", "mutated-cls"]

        if FaultId.F02 in self.active_faults and submit_btn is not None:
            submit_btn.string = "保存并提交"

        if FaultId.F07 in self.active_faults and submit_btn is not None:
            rival = soup.new_tag("button", attrs={"id": "btn-save-draft", "name": "saveDraft", "type": "button", "role": "button"})
            rival.string = "保存并新增"
            submit_btn.insert_before(rival)

        if FaultId.F05 in self.active_faults and soup.body is not None:
            modal = soup.new_tag("div", attrs={"id": "weekend-security-modal", "data-chaos-fault": "F05", "role": "dialog"})
            modal.append(soup.new_string("财务合规安全须知：请勾选我已阅读并同意条款后继续"))
            cb = soup.new_tag("input", attrs={"id": "security-consent-check", "type": "checkbox", "aria-label": "同意合规声明"})
            confirm = soup.new_tag("button", attrs={"id": "btn-security-confirm", "type": "button"})
            confirm.string = "确认并返回"
            modal.append(cb)
            modal.append(confirm)
            soup.body.insert(0, modal)

        if FaultId.F06 in self.active_faults and soup.body is not None:
            dlg = soup.new_tag("div", attrs={"id": "double-confirm-dialog", "data-chaos-fault": "F06"})
            btn = soup.new_tag("button", attrs={"id": "btn-double-confirm", "type": "button"})
            btn.string = "二次确认入账"
            dlg.append(btn)
            soup.body.append(dlg)

        if FaultId.F08 in self.active_faults and submit_btn is not None:
            canvas = soup.new_tag("canvas", attrs={"id": "canvas-submit-btn", "width": "140", "height": "36", "data-visual-label": "提交财务凭证"})
            submit_btn.replace_with(canvas)

        if FaultId.F10 in self.active_faults and soup.body is not None:
            cap = soup.new_tag("div", attrs={"id": "captcha-gate", "data-chaos-fault": "F10"})
            cap.append(soup.new_string("请输入图形验证码"))
            soup.body.insert(0, cap)

        if FaultId.F04 in self.active_faults:
            form = soup.find("form", id="voucher-form")
            if form is not None:
                iframe = soup.new_tag("iframe", attrs={"id": "legacy-nested-frame", "data-chaos-fault": "F04"})
                form.wrap(iframe)

        return str(soup)

    def mutate_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """模拟 F12 静默丢字段（前端假成功但后端入库金额偏差）。"""
        mutated = dict(payload)
        if FaultId.F12 in self.active_faults and "amount" in mutated:
            mutated["amount"] = round(float(mutated["amount"]) * 0.9, 2)
        return mutated

    def build_playwright_init_script(self) -> str:
        """生成可注入真实 Playwright 浏览器的 CDP 初始化变异脚本。"""
        fault_codes = sorted(f.value for f in self.active_faults)
        return (
            "window.__BEEBRIDGE_CHAOS_FAULTS__ = "
            + repr(fault_codes)
            + ";\n"
            + "console.info('[BeeBridge ChaosProxy] Active faults:', window.__BEEBRIDGE_CHAOS_FAULTS__);\n"
        )
