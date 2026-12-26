"""Step 3：实时老系统改版混沌注入器（Dolibarr HTML DOM 变异 + Playwright Init Script 生成）。"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Set

from bs4 import BeautifulSoup
from bs4.element import AttributeValueList

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.playwright_interceptor import build_playwright_chaos_js


class ChaosMutator:
    """在不修改 Dolibarr 源码前提下，对 HTML 响应与写载荷执行可控变异。"""

    def __init__(self, active_faults: Iterable[FaultId] = ()) -> None:
        self.active_faults: Set[FaultId] = set(active_faults)

    def mutate_html(self, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        submit_btn = soup.find("input", attrs={"name": "save"}) or soup.find("button", attrs={"name": "save"})

        if FaultId.F07 in self.active_faults and submit_btn is not None:
            rival = soup.new_tag(
                "input",
                attrs={
                    "id": "btn-save-draft",
                    "name": "saveDraft",
                    "type": "button",
                    "role": "button",
                    "value": "Save as Draft",
                },
            )
            submit_btn.insert_before(rival)

        if FaultId.F02 in self.active_faults and submit_btn is not None:
            if submit_btn.name == "input":
                submit_btn["value"] = "Save and Submit"
            else:
                submit_btn.string = "Save and Submit"

        if FaultId.F01 in self.active_faults and submit_btn is not None:
            submit_btn["id"] = "btn-x92a-mutated"
            submit_btn["class"] = AttributeValueList(["button", "mutated-btn-cls"])

        if FaultId.F05 in self.active_faults and soup.body is not None:
            modal = soup.new_tag("div", attrs={"id": "compliance-gate-modal", "data-chaos-fault": "F05", "role": "dialog"})
            modal.append(soup.new_string("Enterprise Compliance Interstitial Gate: acknowledge policy to continue"))
            cb = soup.new_tag("input", attrs={"id": "compliance-consent-check", "type": "checkbox", "aria-label": "Agree compliance policy"})
            confirm = soup.new_tag("button", attrs={"id": "btn-compliance-confirm", "type": "button"})
            confirm.string = "Confirm & Continue"
            modal.append(cb)
            modal.append(confirm)
            soup.body.insert(0, modal)

        if FaultId.F06 in self.active_faults and soup.body is not None:
            dlg = soup.new_tag("div", attrs={"id": "double-confirm-dialog", "data-chaos-fault": "F06"})
            btn = soup.new_tag("button", attrs={"id": "btn-double-confirm", "type": "button"})
            btn.string = "Confirm Persist"
            dlg.append(btn)
            soup.body.append(dlg)

        if FaultId.F08 in self.active_faults and submit_btn is not None:
            canvas = soup.new_tag("canvas", attrs={"id": "canvas-submit-btn", "width": "180", "height": "40", "data-visual-label": "Create third party"})
            submit_btn.replace_with(canvas)

        if FaultId.F10 in self.active_faults and soup.body is not None:
            cap = soup.new_tag("div", attrs={"id": "captcha-gate", "data-chaos-fault": "F10"})
            cap.append(soup.new_string("CAPTCHA Required"))
            soup.body.insert(0, cap)

        if FaultId.F04 in self.active_faults:
            form = soup.find("form", attrs={"name": "formsoc"}) or soup.find("form")
            if form is not None:
                iframe = soup.new_tag("iframe", attrs={"id": "legacy-nested-frame", "data-chaos-fault": "F04"})
                form.wrap(iframe)

        return str(soup)

    def mutate_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """模拟 F12 静默丢字段（前端假成功但后端入库 capital 金额偏差 0.9x）。"""
        mutated = dict(payload)
        if FaultId.F12 in self.active_faults:
            if "capital" in mutated:
                mutated["capital"] = round(float(mutated["capital"]) * 0.9, 2)
            elif "amount" in mutated:
                mutated["amount"] = round(float(mutated["amount"]) * 0.9, 2)
        return mutated

    def build_playwright_init_script(self) -> str:
        """生成可注入真实 Playwright 浏览器的 Init Script。"""
        return build_playwright_chaos_js([f.value for f in self.active_faults])
