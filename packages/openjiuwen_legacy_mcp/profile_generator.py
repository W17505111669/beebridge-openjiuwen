"""DOM 多信号自动探测与 TargetSystemProfile 草稿生成器（`beebridge profile-init`）。"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import Page, async_playwright

from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile

logger = logging.getLogger(__name__)

_KEY_HINTS = ("ticket", "alias", "idempotency", "key", "ref", "code", "order_no", "voucher")
_VENDOR_HINTS = ("vendor", "supplier", "company", "merchant", "name", "applicant", "counterparty")
_AMOUNT_HINTS = ("amount", "capital", "total", "money", "price", "fee", "cost", "sum")
_TAX_HINTS = ("tax", "siren", "idprof", "cost_center", "dept", "department", "center", "org")
_SUBMIT_HINTS = ("submit", "save", "create", "post", "提交", "保存", "创建", "确认")
_USERNAME_HINTS = ("user", "login", "account", "email", "username")
_PASSWORD_HINTS = ("pass", "pwd", "password")


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return slug or "auto-generated-profile"


def _match_score(el: Dict[str, Any], hints: Tuple[str, ...]) -> int:
    haystack = " ".join(
        [
            str(el.get("name") or ""),
            str(el.get("id") or ""),
            str(el.get("aria_label") or ""),
            str(el.get("placeholder") or ""),
            str(el.get("label_text") or ""),
            str(el.get("text") or ""),
        ]
    ).lower()
    score = 0
    for idx, tok in enumerate(hints):
        if tok in haystack:
            score += max(2, len(hints) - idx + 2)
    return score


async def _extract_interactive_elements(page: Page) -> Dict[str, Any]:
    return await page.evaluate(
        """() => {
          const getXPath = (el) => {
            if (!el || el.nodeType !== 1) return '';
            if (el.id) return `//*[@id="${el.id}"]`;
            const parts = [];
            let cur = el;
            while (cur && cur.nodeType === 1 && parts.length < 5) {
              let idx = 1;
              let sib = cur.previousElementSibling;
              while (sib) {
                if (sib.tagName === cur.tagName) idx++;
                sib = sib.previousElementSibling;
              }
              parts.unshift(`${cur.tagName.toLowerCase()}[${idx}]`);
              cur = cur.parentElement;
            }
            return '//' + parts.join('/');
          };

          const labelsByFor = {};
          document.querySelectorAll('label[for]').forEach((lb) => {
            labelsByFor[lb.getAttribute('for')] = (lb.innerText || '').trim();
          });

          const elements = [];
          document.querySelectorAll('input, select, textarea, button').forEach((el) => {
            const tag = el.tagName.toLowerCase();
            const type = (el.getAttribute('type') || (tag === 'button' ? 'button' : 'text')).toLowerCase();
            if (type === 'hidden') return;
            const id = (el.id || '').trim();
            const name = (el.getAttribute('name') || '').trim();
            const role = (el.getAttribute('role') || (tag === 'button' || type === 'submit' ? 'button' : 'textbox')).trim();
            const ariaLabel = (el.getAttribute('aria-label') || '').trim();
            const placeholder = (el.getAttribute('placeholder') || '').trim();
            let labelText = id && labelsByFor[id] ? labelsByFor[id] : '';
            if (!labelText && el.closest('label')) {
              labelText = (el.closest('label').innerText || '').trim();
            }
            if (!labelText && el.previousElementSibling && el.previousElementSibling.tagName === 'LABEL') {
              labelText = (el.previousElementSibling.innerText || '').trim();
            }
            const text = (el.innerText || el.value || '').trim();
            let css = '';
            if (id) css = '#' + id;
            else if (name) css = `${tag}[name="${name}"]`;
            else if (type === 'submit') css = `${tag}[type="submit"]`;
            else css = tag;
            elements.push({
              tag, type, id, name, role,
              aria_label: ariaLabel,
              placeholder,
              label_text: labelText,
              text: text.slice(0, 80),
              css_selector: css,
              xpath: getXPath(el),
            });
          });

          const forms = Array.from(document.querySelectorAll('form')).map((f) => ({
            id: (f.id || '').trim(),
            name: (f.getAttribute('name') || '').trim(),
            action: (f.getAttribute('action') || '').trim(),
            method: (f.getAttribute('method') || 'GET').toUpperCase(),
          }));

          return {
            title: (document.title || '').trim(),
            forms,
            elements,
          };
        }"""
    )


async def _maybe_login(page: Page, login_url: str, username: str, password: str) -> Dict[str, str]:
    info = await _extract_interactive_elements(page)
    els = info.get("elements") or []
    user_el = max(
        (e for e in els if e.get("tag") == "input" and e.get("type") in {"text", "email", ""}),
        key=lambda e: _match_score(e, _USERNAME_HINTS),
        default=None,
    )
    pwd_el = next(
        (e for e in els if e.get("type") == "password" or _match_score(e, _PASSWORD_HINTS) > 0),
        None,
    )
    sub_el = next(
        (e for e in els if e.get("type") == "submit" or e.get("tag") == "button"),
        None,
    )
    user_sel = user_el["css_selector"] if user_el else "#username"
    pwd_sel = pwd_el["css_selector"] if pwd_el else "#password"
    sub_sel = sub_el["css_selector"] if sub_el else "button[type='submit'], input[type='submit']"
    if username and password and user_el and pwd_el:
        await page.locator(user_sel).first.fill(username)
        await page.locator(pwd_sel).first.fill(password)
        await page.locator(sub_sel).first.click()
        await page.wait_for_load_state("domcontentloaded")
    return {
        "login_path": urlparse(login_url).path or "/login",
        "login_username": username,
        "login_user_selector": user_sel,
        "login_password_selector": pwd_sel,
        "login_submit_selector": sub_sel,
    }


def build_profile_from_dom_info(
    *,
    target_url: str,
    dom_info: Dict[str, Any],
    purpose: str = "voucher_entry",
    profile_id: str = "",
    display_name: str = "",
    list_path: str = "",
    login_meta: Optional[Dict[str, str]] = None,
) -> TargetSystemProfile:
    """将 Playwright 采集的多信号 DOM 特征归一化并校验为 TargetSystemProfile。"""
    parsed = urlparse(target_url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    entry_path = parsed.path or "/"
    forms = dom_info.get("forms") or []
    elements = dom_info.get("elements") or []
    primary_form = forms[0] if forms else {}

    if primary_form.get("id"):
        form_selector = f"form#{primary_form['id']}"
    elif primary_form.get("name"):
        form_selector = f'form[name="{primary_form["name"]}"]'
    else:
        form_selector = "form"

    action_raw = str(primary_form.get("action") or "").strip()
    write_path = urlparse(action_raw).path if "://" in action_raw else (action_raw or entry_path)
    if not write_path.startswith("/"):
        write_path = entry_path

    input_els = [
        e for e in elements if e.get("tag") in {"input", "select", "textarea"} and e.get("type") not in {"submit", "button", "password"}
    ]
    submit_els = [e for e in elements if e.get("tag") == "button" or e.get("type") == "submit"]

    used_selectors: set[str] = set()

    def _pick_field(hints: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
        scored = [
            (_match_score(el, hints), el)
            for el in input_els
            if el.get("css_selector") and el["css_selector"] not in used_selectors
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        if scored and scored[0][0] > 0:
            used_selectors.add(scored[0][1]["css_selector"])
            return scored[0][1]
        for el in input_els:
            if el.get("css_selector") and el["css_selector"] not in used_selectors:
                used_selectors.add(el["css_selector"])
                return el
        return None

    key_el = _pick_field(_KEY_HINTS)
    vendor_el = _pick_field(_VENDOR_HINTS)
    amount_el = _pick_field(_AMOUNT_HINTS)
    tax_el = _pick_field(_TAX_HINTS)

    field_selectors: Dict[str, str] = {}
    idem_aliases = ["idempotency_key"]
    entity_aliases = ["vendor"]
    amt_aliases = ["amount"]
    sec_aliases = ["tax_id"]

    if key_el:
        field_selectors["idempotency_key"] = key_el["css_selector"]
        if key_el.get("name") and key_el["name"] not in idem_aliases:
            idem_aliases.insert(0, key_el["name"])
    if vendor_el:
        field_selectors["vendor"] = vendor_el["css_selector"]
        if vendor_el.get("name") and vendor_el["name"] not in entity_aliases:
            entity_aliases.insert(0, vendor_el["name"])
    if amount_el:
        field_selectors["amount"] = amount_el["css_selector"]
        if amount_el.get("name") and amount_el["name"] not in amt_aliases:
            amt_aliases.insert(0, amount_el["name"])
    if tax_el:
        field_selectors["tax_id"] = tax_el["css_selector"]
        if tax_el.get("name") and tax_el["name"] not in sec_aliases:
            sec_aliases.insert(0, tax_el["name"])

    submit_el = max(submit_els, key=lambda e: _match_score(e, _SUBMIT_HINTS), default=None)
    submit_selector = submit_el["css_selector"] if submit_el else "button[type='submit'], input[type='submit']"

    eff_list_path = (list_path or "").strip()
    if not eff_list_path:
        parent = entry_path.rsplit("/", 1)[0]
        eff_list_path = f"{parent}/ledger.html" if parent else "/list"

    eff_profile_id = profile_id.strip() or _slugify(f"{parsed.hostname or 'target'}-{entry_path}")
    eff_display = display_name.strip() or dom_info.get("title") or f"{purpose} ({parsed.netloc})"

    candidate: Dict[str, Any] = {
        "profile_id": eff_profile_id,
        "display_name": eff_display,
        "base_url": base_url,
        "entry_path": entry_path,
        "write_endpoint_paths": [write_path],
        "list_path": eff_list_path,
        "form_selector": form_selector,
        "submit_button_selector": submit_selector,
        "field_selectors": field_selectors,
        "idempotency_field_aliases": idem_aliases,
        "entity_field_aliases": entity_aliases,
        "amount_field_aliases": amt_aliases,
        "secondary_field_aliases": sec_aliases,
    }
    if login_meta:
        candidate.update(login_meta)

    return TargetSystemProfile.model_validate(candidate)


async def generate_profile_from_url(
    url: str,
    *,
    purpose: str = "voucher_entry",
    profile_id: str = "",
    display_name: str = "",
    login_url: str = "",
    username: str = "",
    password: str = "",
    list_path: str = "",
    headless: bool = True,
) -> tuple[TargetSystemProfile, List[Dict[str, Any]]]:
    """启动 Playwright 自动巡检目标网页可交互控件信号，生成通过 Schema 校验的 TargetSystemProfile。"""
    # Validate target URL upfront via schema validator before opening Playwright
    TargetSystemProfile._validate_safe_url(url, "target_url", allow_relative=False)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 900})
            page = await context.new_page()
            login_meta: Optional[Dict[str, str]] = None
            if login_url.strip():
                TargetSystemProfile._validate_safe_url(login_url, "login_url", allow_relative=False)
                await page.goto(login_url.strip(), wait_until="domcontentloaded")
                login_meta = await _maybe_login(page, login_url.strip(), username, password)
            await page.goto(url, wait_until="domcontentloaded")
            dom_info = await _extract_interactive_elements(page)
            profile = build_profile_from_dom_info(
                target_url=url,
                dom_info=dom_info,
                purpose=purpose,
                profile_id=profile_id,
                display_name=display_name,
                list_path=list_path,
                login_meta=login_meta,
            )
            return profile, list(dom_info.get("elements") or [])
        finally:
            await browser.close()
