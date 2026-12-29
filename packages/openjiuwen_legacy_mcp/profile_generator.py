"""DOM 多信号自动探测与 TargetSystemProfile 草稿生成器（`beebridge profile-init`）。"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import parse_qsl, urljoin, urlparse, urlsplit

from playwright.async_api import Page, async_playwright

from packages.openjiuwen_legacy_mcp.schemas import FormFieldSpec, TargetSystemProfile
from packages.openjiuwen_legacy_mcp.web_submission import native_defaults

logger = logging.getLogger(__name__)

_VALID_BROWSER_CHANNELS = frozenset(
    {
        "msedge",
        "chrome",
        "chrome-beta",
        "chrome-dev",
        "chrome-canary",
        "msedge-beta",
        "msedge-dev",
        "msedge-canary",
    }
)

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
    info = await page.evaluate(
        r"""() => {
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

          const esc = (s) => String(s || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"');
          const cleanText = (s) => String(s || '').replace(/\s+/g, ' ').trim();

          const labelsByFor = {};
          document.querySelectorAll('label[for]').forEach((lb) => {
            labelsByFor[lb.getAttribute('for')] = cleanText(lb.innerText);
          });

          const resolveLabelText = (el, id) => {
            let labelText = id && labelsByFor[id] ? labelsByFor[id] : '';
            if (!labelText) {
              const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
              if (labelledBy) {
                labelText = labelledBy
                  .split(/\s+/)
                  .map((lid) => {
                    const target = document.getElementById(lid);
                    return target ? cleanText(target.innerText) : '';
                  })
                  .filter(Boolean)
                  .join(' ');
              }
            }
            if (!labelText && el.closest('label')) {
              labelText = cleanText(el.closest('label').innerText);
            }
            if (!labelText && el.previousElementSibling && el.previousElementSibling.tagName === 'LABEL') {
              labelText = cleanText(el.previousElementSibling.innerText);
            }
            if (!labelText) {
              const formItem = el.closest('.ant-form-item, .el-form-item');
              const itemLbl = formItem
                ? formItem.querySelector('.ant-form-item-label, .el-form-item__label, label')
                : null;
              if (itemLbl) {
                labelText = cleanText(itemLbl.innerText);
              }
            }
            return labelText;
          };

          const resolveGroupLabel = (el) => {
            const fs = el.closest('fieldset');
            if (fs) {
              const leg = fs.querySelector('legend');
              if (leg && cleanText(leg.innerText)) return cleanText(leg.innerText).slice(0, 64);
            }
            const rg = el.closest('[role="radiogroup"]');
            if (rg) {
              const rgAria = cleanText(rg.getAttribute('aria-label'));
              if (rgAria) return rgAria.slice(0, 64);
              const rgLbBy = (rg.getAttribute('aria-labelledby') || '').trim();
              if (rgLbBy) {
                const txt = rgLbBy
                  .split(/\s+/)
                  .map((lid) => {
                    const t = document.getElementById(lid);
                    return t ? cleanText(t.innerText) : '';
                  })
                  .filter(Boolean)
                  .join(' ');
                if (txt) return txt.slice(0, 64);
              }
            }
            const formItem = el.closest('.ant-form-item, .el-form-item, .form-group, .radio-group');
            if (formItem) {
              const itemLbl = formItem.querySelector(
                '.ant-form-item-label, .el-form-item__label, .form-label, .group-label'
              );
              if (itemLbl && !itemLbl.querySelector('input[type="radio"]')) {
                const txt = cleanText(itemLbl.innerText);
                if (txt) return txt.slice(0, 64);
              }
              const directLbl = Array.from(formItem.children).find(
                (c) => c.tagName === 'LABEL' && !c.querySelector('input[type="radio"]')
              );
              if (directLbl && cleanText(directLbl.innerText)) return cleanText(directLbl.innerText).slice(0, 64);
            }
            return '';
          };

          const resolveSectionHeading = (el) => {
            const fs = el.closest('fieldset');
            if (fs) {
              const leg = fs.querySelector('legend');
              if (leg && cleanText(leg.innerText)) return cleanText(leg.innerText).slice(0, 40);
            }
            let cur = el.parentElement;
            let depth = 0;
            while (cur && cur !== document.body && depth < 6) {
              const cls = cur.className && typeof cur.className === 'string' ? cur.className.toLowerCase() : '';
              const tag = cur.tagName.toLowerCase();
              if (
                tag === 'section' ||
                tag === 'article' ||
                cls.includes('card') ||
                cls.includes('section') ||
                cls.includes('group') ||
                cls.includes('panel')
              ) {
                const heading = cur.querySelector(
                  ':scope > legend, :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > h6, ' +
                  ':scope > .card-title, :scope > .section-title, :scope > .card-header, :scope > .el-card__header, ' +
                  ':scope > .ant-card-head .ant-card-head-title, :scope > label'
                );
                if (heading && !heading.querySelector('input, select, textarea')) {
                  const txt = cleanText(heading.innerText);
                  if (txt) return txt.slice(0, 40);
                }
              }
              cur = cur.parentElement;
              depth++;
            }
            return '';
          };

          const seen = new Set();
          const elements = [];
          const skippedFields = [];
          document.querySelectorAll('input, select, textarea, button').forEach((el) => {
            seen.add(el);
            const tag = el.tagName.toLowerCase();
            const type = (el.getAttribute('type') || (tag === 'button' ? 'button' : 'text')).toLowerCase();
            const disabled = Boolean(el.disabled);
            const readonly = Boolean(el.readOnly);
            if (type === 'hidden' || ['image', 'reset'].includes(type)) return;
            const id = (el.id || '').trim();
            const name = (el.getAttribute('name') || '').trim();
            const ariaLabel = (el.getAttribute('aria-label') || '').trim();
            const placeholder = (el.getAttribute('placeholder') || '').trim();
            const labelText = resolveLabelText(el, id);
            const explicitVal = el.hasAttribute('value') ? String(el.getAttribute('value') || '').trim() : '';
            const rawVal = type === 'password' ? '' : (el.value !== undefined && el.value !== null ? String(el.value).trim() : '');
            let css = '';
            if (id) css = '#' + id;
            else if (type === 'radio' && name && explicitVal) css = `input[type="radio"][name="${esc(name)}"][value="${esc(explicitVal)}"]`;
            else if (name) css = `${tag}[name="${esc(name)}"]`;
            else if (type === 'submit') css = `${tag}[type="submit"]`;
            else css = tag;
            if (disabled || readonly) {
              if (tag !== 'button' && type !== 'submit') {
                const skipLabel = (labelText || ariaLabel || placeholder || name || id || tag).slice(0, 64);
                skippedFields.push({
                  label: skipLabel,
                  selector: css,
                  reason: disabled ? 'disabled' : 'readonly',
                });
              }
              return;
            }
            const role = (
              el.getAttribute('role') ||
              (tag === 'button' || type === 'submit' ? 'button' : (tag === 'select' ? 'combobox' : (type === 'radio' ? 'radio' : (type === 'checkbox' ? 'checkbox' : 'textbox'))))
            ).trim();
            const text = type === 'password' ? '' : (el.innerText || el.value || '').trim();
            const options = tag === 'select'
              ? Array.from(el.options || []).map(o => (o.value || o.text || '').trim()).filter(Boolean).slice(0, 50)
              : [];
            const multiple = Boolean(el.multiple) || el.hasAttribute('multiple');
            const accept = type === 'file' ? (el.getAttribute('accept') || '').trim() : '';
            const groupLabel = type === 'radio' ? resolveGroupLabel(el) : '';
            const sectionHeading = resolveSectionHeading(el);
            elements.push({
              tag, type, id, name, role,
              disabled,
              readonly,
              required: Boolean(el.required) || el.getAttribute('aria-required') === 'true',
              multiple,
              accept,
              value: rawVal,
              explicit_value: type === 'password' ? '' : explicitVal,
              options,
              aria_label: ariaLabel,
              placeholder,
              label_text: labelText,
              group_label: groupLabel,
              section_heading: sectionHeading,
              text: text.slice(0, 80),
              css_selector: css,
              xpath: getXPath(el),
            });
          });

          document.querySelectorAll('[role="combobox"], [role="textbox"], [contenteditable="true"]').forEach((el) => {
            if (seen.has(el)) return;
            const tag = el.tagName.toLowerCase();
            if (['input', 'select', 'textarea', 'button'].includes(tag)) return;
            const rawType = (el.getAttribute('type') || '').toLowerCase();
            const disabled = Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true' || el.hasAttribute('disabled');
            const readonly = Boolean(el.readOnly) || el.getAttribute('aria-readonly') === 'true' || el.hasAttribute('readonly');
            const isHidden = Boolean(el.hidden) || el.getAttribute('aria-hidden') === 'true' || rawType === 'hidden';
            if (isHidden || ['image', 'reset'].includes(rawType)) return;
            seen.add(el);
            const id = (el.id || '').trim();
            const name = (el.getAttribute('name') || el.getAttribute('data-name') || '').trim();
            const isContentEditable = (el.getAttribute('contenteditable') || '').toLowerCase() === 'true';
            const role = (el.getAttribute('role') || (isContentEditable ? 'textbox' : '')).trim().toLowerCase();
            const type = rawType || (role === 'combobox' ? 'combobox' : 'text');
            const ariaLabel = (el.getAttribute('aria-label') || '').trim();
            const placeholder = (el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '').trim();
            const labelText = resolveLabelText(el, id);
            const text = (el.innerText || el.textContent || '').trim();
            const dataTestId = (el.getAttribute('data-testid') || '').trim();
            let css = '';
            if (id) css = '#' + id;
            else if (name) css = `${tag}[name="${esc(name)}"]`;
            else if (dataTestId) css = `${tag}[data-testid="${esc(dataTestId)}"]`;
            else if (ariaLabel && role) css = `${tag}[role="${role}"][aria-label="${esc(ariaLabel)}"]`;
            else if (ariaLabel && isContentEditable) css = `${tag}[contenteditable="true"][aria-label="${esc(ariaLabel)}"]`;
            else if (role) css = `${tag}[role="${role}"]`;
            else if (isContentEditable) css = `${tag}[contenteditable="true"]`;
            else css = tag;
            if (disabled || readonly) {
              const skipLabel = (labelText || ariaLabel || placeholder || name || id || tag).slice(0, 64);
              skippedFields.push({
                label: skipLabel,
                selector: css,
                reason: disabled ? 'disabled' : 'readonly',
              });
              return;
            }
            elements.push({
              tag, type, id, name, role,
              disabled,
              readonly,
              required: Boolean(el.required) || el.getAttribute('aria-required') === 'true',
              multiple: false,
              accept: '',
              contenteditable: isContentEditable,
              options: [],
              aria_label: ariaLabel,
              placeholder,
              label_text: labelText,
              group_label: '',
              section_heading: resolveSectionHeading(el),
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
            skipped_fields: skippedFields,
          };
        }"""
    )
    if len(info.get("forms", [])) == 1 and info["forms"][0].get("method") == "POST":
        info["native_post_defaults"] = await native_defaults(page, registration=True)
    return info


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


def _infer_field_type(
    el: Dict[str, Any],
) -> Literal[
    "text",
    "email",
    "url",
    "tel",
    "search",
    "number",
    "range",
    "color",
    "select",
    "textarea",
    "date",
    "time",
    "datetime-local",
    "month",
    "week",
    "checkbox",
    "radio",
    "file",
    "password",
]:
    tag = str(el.get("tag") or "").lower()
    etype = str(el.get("type") or "").lower()
    role = str(el.get("role") or "").lower()
    if etype == "password":
        return "password"
    if etype == "file":
        return "file"
    if etype == "email":
        return "email"
    if etype == "url":
        return "url"
    if etype == "tel":
        return "tel"
    if etype == "search":
        return "search"
    if etype == "color":
        return "color"
    if etype == "range":
        return "range"
    if etype == "radio":
        return "radio"
    if etype == "checkbox":
        return "checkbox"
    if tag == "select" or role == "combobox":
        return "select"
    if tag == "textarea":
        return "textarea"
    if etype == "number":
        return "number"
    if etype == "date":
        return "date"
    if etype == "time":
        return "time"
    if etype == "datetime-local":
        return "datetime-local"
    if etype == "month":
        return "month"
    if etype == "week":
        return "week"
    return "text"


_LOGIN_PATH_RE = re.compile(r"(?:^|/)(?:login|signin|sign-in|log-in|auth)(?:$|[./_-])", re.IGNORECASE)


def _is_standalone_login_page(
    entry_path: str,
    input_els: List[Dict[str, Any]],
    purpose: str,
) -> bool:
    if (purpose or "").strip().lower() == "login":
        return True
    has_pwd = any(str(e.get("type") or "").lower() == "password" for e in input_els)
    if not has_pwd:
        return False
    non_btn_count = sum(
        1
        for e in input_els
        if str(e.get("type") or "").lower() not in {"submit", "button", "hidden", "image", "reset"}
    )
    return bool(_LOGIN_PATH_RE.search(entry_path or "")) and non_btn_count <= 3


def _esc_css_attr(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def _build_custom_fields(
    input_els: List[Dict[str, Any]],
    *,
    include_password: bool = True,
) -> List[FormFieldSpec]:
    fields: List[FormFieldSpec] = []
    field_sections: List[str] = []
    used_keys: set[str] = set()
    radio_group_index: Dict[str, int] = {}
    radio_group_options: Dict[str, List[str]] = {}

    def _unique_key(raw_name: str, fallback_idx: int) -> str:
        base_key = re.sub(r"[^a-zA-Z0-9_]+", "_", raw_name.lower()).strip("_") or f"field_{fallback_idx}"
        key = base_key
        suffix = 2
        while key in used_keys:
            key = f"{base_key}_{suffix}"
            suffix += 1
        used_keys.add(key)
        return key

    for idx, el in enumerate(input_els, start=1):
        etype = str(el.get("type") or "").lower()
        if el.get("disabled") or el.get("readonly") or etype in {"image", "reset", "hidden", "submit", "button"}:
            continue
        if etype == "password" and not include_password:
            continue

        # Group <input type="radio" name="..."> sharing the same non-empty name
        if etype == "radio":
            group_name = str(el.get("name") or "").strip()
            if group_name:
                explicit_val = str(el.get("explicit_value") or "").strip()
                lbl_opt = (
                    str(el.get("label_text") or "").strip()
                    or str(el.get("aria_label") or "").strip()
                )
                raw_opt = explicit_val or lbl_opt or str(el.get("value") or "").strip()
                if group_name in radio_group_index:
                    first = fields[radio_group_index[group_name]]
                    first.required = first.required or bool(el.get("required"))
                    opts_list = radio_group_options[group_name]
                    if raw_opt and raw_opt not in opts_list:
                        opts_list.append(raw_opt)
                    continue
                opts_list = [raw_opt] if raw_opt else []
                radio_group_options[group_name] = opts_list
                key = _unique_key(group_name, idx)
                sec_heading = str(el.get("section_heading") or "").strip()
                grp_label = str(el.get("group_label") or "").strip()
                if not grp_label and sec_heading and sec_heading != lbl_opt:
                    grp_label = sec_heading
                if not grp_label:
                    grp_label = f"单选组 ({group_name})"
                radio_group_index[group_name] = len(fields)
                fields.append(
                    FormFieldSpec(
                        key=key,
                        label=grp_label[:64],
                        selector=f'input[type="radio"][name="{_esc_css_attr(group_name)}"]',
                        field_type="radio",
                        required=bool(el.get("required")),
                        aliases=[group_name],
                        options=opts_list,
                    )
                )
                field_sections.append(sec_heading)
                continue

        sel = str(el.get("css_selector") or "").strip()
        if not sel:
            continue
        raw_name = str(el.get("name") or el.get("id") or el.get("aria_label") or el.get("label_text") or "").strip()
        key = _unique_key(raw_name, idx)
        label = (
            str(el.get("label_text") or "").strip()
            or str(el.get("aria_label") or "").strip()
            or str(el.get("placeholder") or "").strip()
            or raw_name
            or key
        )
        aliases = [v for v in (str(el.get("name") or "").strip(), str(el.get("id") or "").strip()) if v]
        options = [str(x) for x in (el.get("options") or []) if str(x).strip()]
        ftype = _infer_field_type(el)
        is_multiple = bool(el.get("multiple")) if ftype in {"file", "select"} else False
        accept_str = str(el.get("accept") or "").strip() if ftype == "file" else ""
        fields.append(
            FormFieldSpec(
                key=key,
                label=label[:64],
                selector=sel,
                field_type=ftype,
                required=bool(el.get("required")),
                aliases=list(dict.fromkeys(aliases)),
                options=options,
                multiple=is_multiple,
                accept=accept_str,
            )
        )
        field_sections.append(str(el.get("section_heading") or "").strip())

    # Sync finalized radio group options back onto each grouped FormFieldSpec
    for gname, f_idx in radio_group_index.items():
        fields[f_idx].options = list(radio_group_options[gname])

    # Disambiguate duplicate field labels using section heading prefix (then key suffix)
    label_counts: Dict[str, int] = {}
    for f in fields:
        norm = f.label.strip()
        label_counts[norm] = label_counts.get(norm, 0) + 1
    seen_labels: Dict[str, int] = {}
    for idx_f, f in enumerate(fields):
        norm = f.label.strip()
        if label_counts.get(norm, 0) > 1:
            sec = field_sections[idx_f]
            if sec and not norm.startswith(sec):
                candidate_lbl = f"{sec} - {norm}"[:64]
            else:
                candidate_lbl = norm
            cnt = seen_labels.get(candidate_lbl, 0)
            if cnt > 0:
                candidate_lbl = f"{candidate_lbl} ({f.key})"[:64]
            seen_labels[candidate_lbl] = cnt + 1
            f.label = candidate_lbl
        else:
            seen_labels[norm] = seen_labels.get(norm, 0) + 1
    return fields


def business_entry(url: str) -> str:
    """Keep the original query order, repeated keys and encoding for navigation."""
    parsed = urlsplit(url)
    private = {"token", "access_token", "key", "api_key", "password", "session",
               "code", "signature", "sig", "session_id", "auth", "secret", "refresh_token"}
    if any(key.casefold() in private for key, _ in parse_qsl(parsed.query, keep_blank_values=True)):
        raise ValueError("请提供仅含固定业务参数的入口地址")
    return (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")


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
    entry_path = business_entry(target_url)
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
    write_path = urlsplit(urljoin(target_url, action_raw or entry_path)).path or "/"
    # An omitted action posts to the document, including its fixed query.
    # Never transfer an entry query to a different endpoint.
    if (str(primary_form.get("method", "")).upper() == "POST"
            and not action_raw.partition("#")[0].endswith("?")
            and urljoin(target_url, action_raw).split("#", 1)[0] == target_url.split("#", 1)[0]):
        write_path = entry_path

    # Collect disabled & readonly controls into skipped_fields (deduplicated)
    skipped_fields: List[Dict[str, str]] = []
    seen_skipped: set[Tuple[str, str]] = set()

    def _record_skipped(label: str, selector: str, reason: str) -> None:
        norm_reason = "disabled" if reason == "disabled" else "readonly"
        key_pair = (selector, norm_reason)
        if key_pair in seen_skipped:
            return
        seen_skipped.add(key_pair)
        skipped_fields.append(
            {
                "label": (label or selector or "unknown").strip()[:64],
                "selector": selector.strip(),
                "reason": norm_reason,
            }
        )

    for sk in dom_info.get("skipped_fields") or []:
        if isinstance(sk, dict):
            _record_skipped(
                str(sk.get("label") or ""),
                str(sk.get("selector") or ""),
                str(sk.get("reason") or "disabled"),
            )

    for el in elements:
        is_form_control = (
            el.get("tag") in {"input", "select", "textarea"}
            or str(el.get("role") or "").lower() in {"combobox", "textbox"}
            or bool(el.get("contenteditable"))
        )
        if is_form_control and (el.get("disabled") or el.get("readonly")):
            sel = str(el.get("css_selector") or "").strip()
            lbl = (
                str(el.get("label_text") or "").strip()
                or str(el.get("aria_label") or "").strip()
                or str(el.get("placeholder") or "").strip()
                or str(el.get("name") or "").strip()
                or str(el.get("id") or "").strip()
                or str(el.get("tag") or "")
            )
            _record_skipped(lbl, sel, "disabled" if el.get("disabled") else "readonly")

    all_active_inputs = [
        e
        for e in elements
        if (
            e.get("tag") in {"input", "select", "textarea"}
            or str(e.get("role") or "").lower() in {"combobox", "textbox"}
            or bool(e.get("contenteditable"))
        )
        and not e.get("disabled")
        and not e.get("readonly")
        and str(e.get("type") or "").lower() not in {"submit", "button", "image", "reset", "hidden"}
    ]
    input_els = [
        e
        for e in all_active_inputs
        if str(e.get("type") or "").lower() not in {"password", "file"}
    ]
    is_login_page = _is_standalone_login_page(parsed.path, all_active_inputs, purpose)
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
    submit_button_label = str(submit_el.get("text") or "").strip()[:64] if submit_el else ""

    eff_list_path = (list_path or "").strip()
    if not eff_list_path:
        parent = parsed.path.rsplit("/", 1)[0]
        eff_list_path = f"{parent}/ledger.html" if parent else "/list"

    suffix = "-" + hashlib.sha256(parsed.query.encode()).hexdigest()[:10] if parsed.query else ""
    eff_profile_id = profile_id.strip() or (_slugify(f"{parsed.hostname or 'target'}-{parsed.path or '/'}") + suffix)
    eff_display = display_name.strip() or dom_info.get("title") or f"{purpose} ({parsed.netloc})"
    custom_fields = _build_custom_fields(all_active_inputs, include_password=not is_login_page)

    candidate: Dict[str, Any] = {
        "profile_id": eff_profile_id,
        "display_name": eff_display,
        "base_url": base_url,
        "entry_path": entry_path,
        "write_endpoint_paths": [write_path],
        "list_path": eff_list_path,
        "form_selector": form_selector,
        "submit_button_selector": submit_selector,
        "submit_button_label": submit_button_label,
        "field_selectors": field_selectors,
        "custom_fields": [f.model_dump() for f in custom_fields],
        "native_post_defaults": dom_info.get("native_post_defaults", {}) if write_path == entry_path else {},
        "skipped_fields": skipped_fields,
        "reconcile_mode": "ui_table" if list_path.strip() else "none",
        "requires_auth": bool(login_meta and login_meta.get("login_path")),
        "idempotency_field_aliases": idem_aliases,
        "entity_field_aliases": entity_aliases,
        "amount_field_aliases": amt_aliases,
        "secondary_field_aliases": sec_aliases,
    }
    if login_meta:
        candidate.update(login_meta)

    return TargetSystemProfile.model_validate(candidate)


async def discover_profile_with_preview(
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
    capture_screenshot: bool = True,
    browser_channel: str = "",
    registered_login=None,
    require_entry: bool = False,
) -> tuple[TargetSystemProfile, List[Dict[str, Any]], str]:
    """启动 Playwright 自动巡检目标网页可交互控件信号，并返回草稿 Profile、元素清单及预览截图。"""
    # Validate target URL upfront via schema validator before opening Playwright
    TargetSystemProfile._validate_safe_url(url, "target_url", allow_relative=False)
    business_entry(url)

    async with async_playwright() as p:
        eff_channel = (browser_channel or "").strip().lower()
        browser = None
        if eff_channel in _VALID_BROWSER_CHANNELS:
            try:
                browser = await p.chromium.launch(headless=headless, channel=eff_channel)
            except Exception as exc:
                logger.warning(
                    "Failed to launch Chromium with channel=%r (%s); falling back to bundled Chromium",
                    eff_channel,
                    exc,
                )
        elif eff_channel:
            logger.debug("Ignoring unsupported browser_channel=%r; using bundled Chromium", eff_channel)
        if browser is None:
            browser = await p.chromium.launch(headless=headless)
        try:
            context = (
                await browser.new_context(viewport={"width": 1280, "height": 900})
                if headless else await browser.new_context(no_viewport=True)
            )
            page = await context.new_page()
            login_meta: Optional[Dict[str, str]] = None
            if registered_login:
                await registered_login(page)
            elif login_url.strip():
                TargetSystemProfile._validate_safe_url(login_url, "login_url", allow_relative=False)
                await page.goto(login_url.strip(), wait_until="domcontentloaded")
                login_meta = await _maybe_login(page, login_url.strip(), username, password)
            await page.goto(url, wait_until="domcontentloaded")
            if require_entry and page.url != url:
                raise ValueError("当前页面与登记的表单地址不一致，请核对登录状态和表单路径。")
            dom_info = await _extract_interactive_elements(page)
            screenshot_b64 = ""
            if capture_screenshot:
                try:
                    png_bytes = await page.screenshot(type="png", full_page=False)
                    screenshot_b64 = base64.b64encode(png_bytes).decode("ascii")
                except Exception as exc:
                    logger.warning("Failed to capture discovery preview screenshot for %s: %s", url, exc)
            profile = build_profile_from_dom_info(
                target_url=url,
                dom_info=dom_info,
                purpose=purpose,
                profile_id=profile_id,
                display_name=display_name,
                list_path=list_path,
                login_meta=login_meta,
            )
            return profile, list(dom_info.get("elements") or []), screenshot_b64
        finally:
            await browser.close()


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
    browser_channel: str = "",
) -> tuple[TargetSystemProfile, List[Dict[str, Any]]]:
    """启动 Playwright 自动巡检目标网页可交互控件信号，生成通过 Schema 校验的 TargetSystemProfile。"""
    profile, elements, _ = await discover_profile_with_preview(
        url,
        purpose=purpose,
        profile_id=profile_id,
        display_name=display_name,
        login_url=login_url,
        username=username,
        password=password,
        list_path=list_path,
        headless=headless,
        capture_screenshot=False,
        browser_channel=browser_channel,
    )
    return profile, elements
