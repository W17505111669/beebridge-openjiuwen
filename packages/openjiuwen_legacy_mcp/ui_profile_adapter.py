"""基于 TargetSystemProfile 驱动的零核心改码通用老系统 UI 适配与 Twin 闭环执行器。"""
from __future__ import annotations

from packages.swarm_agents.runtime import guarded_adapter, SnapshotReader, WriteGate

import asyncio
import base64
from contextlib import AsyncExitStack
import logging

import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote, urljoin, urlsplit

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from packages.openjiuwen_legacy_mcp.skill_stage import SkillStage
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.errors import (
    ConfigurationError,
    LocatorNotFoundError,
    ModelOutputInvalidError,
)
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver as WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows, amount_minor, parse_amount_text, unique_rows
from packages.openjiuwen_legacy_mcp.web_readback import custom_columns, receipt_reference, web_readback
from packages.openjiuwen_legacy_mcp.submission import action_tab, classify, visible_text
from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission, write_paths_for
from packages.openjiuwen_legacy_mcp.schemas import (
    CompiledSkillSpec,
    ElementFingerprint,
    SOPStep,
    TargetSystemProfile,
)
from packages.openjiuwen_legacy_mcp.tier1_compiled import (
    BrowserSessionManager,
    Tier1CompiledExecutor,
    managed_playwright_browser,
)
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox

logger = logging.getLogger(__name__)

_EXPENSE_PROFILES = {"legacy-expense-portal", "internal-expense-ticket"}
_EXPENSE_HEADERS = ["ID", "报销单号", "收款供应商", "报销金额", "成本中心", "状态", "操作"]


def build_profile_baseline_skill(
    profile: TargetSystemProfile,
    *,
    base_url: Optional[str] = None,
    version: str = "1.0.0",
) -> CompiledSkillSpec:
    """仅依据 TargetSystemProfile 声明生成初始 0-Token Tier-1 确定性 Playwright SOP。"""
    origin = (base_url or profile.base_url).rstrip("/")
    entry_url = f"{origin}{profile.entry_path}"
    alias_map = {
        "idempotency_key": profile.idempotency_field_aliases[0] if profile.idempotency_field_aliases else "idempotency_key",
        "vendor": profile.entity_field_aliases[0] if profile.entity_field_aliases else "vendor",
        "amount": profile.amount_field_aliases[0] if profile.amount_field_aliases else "amount",
        "tax_id": profile.secondary_field_aliases[0] if profile.secondary_field_aliases else "tax_id",
    }
    steps: List[SOPStep] = [
        SOPStep(step_id=1, intent="open_profile_entry", action="goto", selector=entry_url),
    ]
    if profile.custom_fields:
        for field in profile.custom_fields:
            if not field.selector:
                continue
            attr_name = field.aliases[0] if field.aliases else field.key
            step_action: Literal["select", "check", "fill", "upload_file"]
            if field.field_type == "select":
                step_action = "select"
            elif field.field_type in {"checkbox", "radio"}:
                step_action = "check"
            elif field.field_type == "file":
                step_action = "upload_file"
            else:
                step_action = "fill"
            steps.append(
                SOPStep(
                    step_id=len(steps) + 1,
                    intent=f"fill_{field.key}",
                    action=step_action,
                    selector=field.selector,
                    value_key=field.key,
                    fingerprint=ElementFingerprint(
                        stable_attrs={"name": attr_name},
                        text_label=field.label,
                        business_intent=f"fill_{field.key}",
                    ),
                )
            )
    else:
        for logical_key in ("idempotency_key", "vendor", "amount", "tax_id"):
            sel = profile.field_selectors.get(logical_key)
            if not sel:
                continue
            attr_name = alias_map[logical_key]
            steps.append(
                SOPStep(
                    step_id=len(steps) + 1,
                    intent=f"fill_{logical_key}",
                    action="fill",
                    selector=sel,
                    value_key=logical_key,
                    fingerprint=ElementFingerprint(
                        stable_attrs={"name": attr_name},
                        business_intent=f"fill_{logical_key}",
                    ),
                )
            )

    submit_sel = profile.submit_button_selector or "button[type='submit'], input[type='submit']"
    submit_id = submit_sel.lstrip("#") if submit_sel.startswith("#") else ""
    submit_attrs: Dict[str, str] = {"type": "submit"}
    if submit_id:
        submit_attrs["id"] = submit_id
    submit_label = profile.submit_button_label or (
        "提交报销单" if profile.profile_id == "legacy-expense-portal" else "Submit"
    )
    steps.append(
        SOPStep(
            step_id=len(steps) + 1,
            intent="submit_profile_entry",
            action="click",
            selector=submit_sel,
            fingerprint=ElementFingerprint(
                stable_attrs=submit_attrs,
                text_label=submit_label,
                aria_role="button",
                dom_path="html/body/form/button",
                business_intent="submit_profile_entry",
            ),
        )
    )
    return CompiledSkillSpec(
        skill_id=profile.profile_id,
        version=version,
        target_url=entry_url,
        steps=steps,
        zero_token_ready=True,
    )


async def login_profile_page(
    page: Page,
    profile: TargetSystemProfile,
    base_url: str,
    vault: CredentialVault,
    secret_handle: Optional[VaultHandle],
) -> None:
    """按 Profile 声明完成表单登录；密文仅通过 CredentialVault 密文句柄注入。"""
    origin = base_url.rstrip("/")
    login = origin + profile.login_path if profile.login_path and secret_handle is not None else ""
    if hasattr(page, "route"):
        async def restrict_login(route):
            nonlocal login
            request = route.request
            if request.method in ("GET", "HEAD", "OPTIONS"):
                await route.fallback()
            elif login and request.url == login and request.method == "POST":
                login = ""
                page._beebridge_allowed_request = request
                await route.fallback()
            else:
                await route.abort()

        await page.route("**/*", restrict_login)
        page._beebridge_write_fence = restrict_login
    if not login:
        return
    if urlsplit(login).path in write_paths_for(profile):
        raise PermissionError("Ambiguous login endpoint")
    await page.goto(f"{origin}{profile.login_path}", wait_until="domcontentloaded")
    await page.fill(profile.login_user_selector, profile.login_username)
    await vault.safe_fill_secret(page, profile.login_password_selector, secret_handle)
    async with page.expect_navigation(wait_until="domcontentloaded"):
        await page.click(profile.login_submit_selector)
    login = ""


async def query_profile_records_via_ui(
    profile: TargetSystemProfile,
    base_url: str,
    idempotency_key: str,
    vault: CredentialVault,
    secret_handle: Optional[VaultHandle],
    *,
    headless: bool = True,
) -> List[Dict[str, Any]]:
    """纯 UI 浏览器读取台账页表格核对凭单（0 SQL），用于生产态对账。"""
    origin = base_url.rstrip("/")
    async with managed_playwright_browser(headless=headless, viewport={"width": 1280, "height": 860},
                                          kind="live") as (_, _, page), action_tab(page):
        await login_profile_page(page, profile, origin, vault, secret_handle)
        return await _read_profile_ledger(page, profile, origin, idempotency_key)


def _known_ledger_columns(profile: TargetSystemProfile, headers: list[str]) -> bool:
    """Check the meaning of each positional column as well as the DOM/profile match."""
    def normalized(label: str) -> str:
        return label.casefold().replace("_", "").replace(" ", "")

    columns = [
        {"id", "rowid"},
        {"ticketno", "aliaskey", "idempotencykey", "单号", "报销单号", "订单号"},
        {"vendorname", "vendor", "entity", "供应商", "收款供应商"},
        {"expenseamount", "amount", "金额", "报销金额"},
        {"costcenter", "taxid", "secondaryid", "税号", "成本中心"},
        {"status", "状态"},
        {"action", "操作"},
    ]
    for names, attr in zip(columns[1:5], ("idempotency_field_aliases", "entity_field_aliases",
                                         "amount_field_aliases", "secondary_field_aliases"), strict=True):
        names.update(normalized(s) for s in getattr(profile, attr, ()))
    if len(headers) < 6:
        return False
    for position, label in enumerate(headers[:6]):
        name = normalized(label)
        if not name or [i for i, names in enumerate(columns) if name in names] != [position]:
            return False
    additions = custom_columns(profile)
    extras = headers[6:]
    if extras and normalized(extras[0]) in columns[6]:
        extras = extras[1:]
    return (len(set(map(normalized, headers))) == len(headers)
            and all(label in additions and not any(normalized(label) in names for names in columns)
                    for label in extras))


async def _read_profile_ledger(page: Page, profile: TargetSystemProfile, origin: str, idempotency_key: str) -> EvidenceRows:
    """Read an authenticated ledger without acquiring another browser slot."""
    list_url = f"{origin}{profile.list_path}?q={quote(idempotency_key, safe='')}"
    response = await page.goto(list_url, wait_until="load")
    table_sel = f"#{profile.list_table_id}" if profile.list_table_id else "table"
    await page.wait_for_selector(table_sel, timeout=5000)
    table = page.locator(table_sel)
    if not response or not response.ok or page.url != list_url or await table.count() != 1:
        return EvidenceRows(complete=False)
    # Check the declared mapping first. Only then compare it with the live table.
    expense = profile.profile_id in _EXPENSE_PROFILES
    headers = _EXPENSE_HEADERS if expense else profile.list_columns
    if not _known_ledger_columns(profile, headers):
        return EvidenceRows(complete=False)
    extra_fields = custom_columns(profile)
    snapshot = await table.evaluate("""table => {
        const visible = el => !el.closest('[hidden], [aria-hidden=true]') &&
            el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) && el.getClientRects().length;
        const plain = cell => cell.rowSpan === 1 && cell.colSpan === 1 && visible(cell);
        const head = table.tHead;
        if (!head || head.rows.length !== 1 || table.tBodies.length !== 1 || table.tFoot ||
            table.querySelector('table') || table.querySelectorAll('thead').length !== 1 ||
            ![...head.rows[0].cells].every(c => c.tagName === 'TH' && plain(c))) return null;
        const inputs = document.querySelectorAll('input[name=q]');
        return {
            headers: [...head.rows[0].cells].map(c => c.innerText.trim()),
            complete: table.dataset.complete === "true",
            total: table.dataset.total,
            query: inputs.length === 1 ? inputs[0].value : null,
            partial: !!document.querySelector('[aria-busy=true], [rel=next]:not([aria-disabled=true]), .paginationnext:not(.disabled)'),
            rows: Array.from(table.tBodies[0].rows, tr => {
                const links = tr.querySelectorAll('a[href]');
                return {
                    cells: Array.from(tr.cells, td => td.innerText.trim()),
                    plain: [...tr.cells].every(c => c.tagName === 'TD' && plain(c)),
                    empty: tr.cells.length === 1 && tr.cells[0].tagName === 'TD' &&
                        tr.cells[0].colSpan === 7 && tr.cells[0].rowSpan === 1 && !!visible(tr.cells[0]),
                    href: links.length === 1 ? links[0].href : ''
                };
            })
        };
    }""")
    if not snapshot or snapshot["headers"] != headers:
        return EvidenceRows(complete=False)
    rows = snapshot["rows"]
    complete = snapshot["complete"]
    if expense:
        # Built-in SSR ledger echoes q and truncates LIKE matches at 100.
        complete = (profile.list_path == "/expense/ledger.html" and profile.list_table_id == "expense-ledger-table"
                    and snapshot.get("query") == idempotency_key and 0 < len(rows) < 100)
        if len(rows) == 1 and rows[0]["empty"] and rows[0]["cells"] == ["暂无报销记录"]:
            rows = []
    if snapshot["partial"] or snapshot.get("total") not in (None, str(len(rows))):
        complete = False
    records = []
    for r in rows:
        cells = r.get("cells") or []
        if not r["plain"] or len(cells) != len(headers) or not cells[0] or not cells[1]:
            complete = False
            continue
        # Generic ledger IDs are opaque. Only convert when the spelling round-trips.
        raw_id = cells[0]
        canonical = raw_id.isascii() and raw_id.isdecimal() and not raw_id.startswith("0")
        if expense and (not canonical or r["href"] != f"{origin}/expense/detail.html?id={raw_id}"):
            return EvidenceRows(complete=False)
        row_id = int(raw_id) if canonical else raw_id
        records.append({
            "id": row_id, "rowid": row_id,
            "idempotency_key": cells[1],
            "vendor": cells[2],
            "amount": parse_amount_text(cells[3]),
            "tax_id": cells[4],
            "status": cells[5],
            "detail_url": urljoin(origin, r.get("href") or ""),
            **{extra_fields[h]: cells[i] for i, h in enumerate(headers) if i >= 6 and h in extra_fields},
        })
    distinct = unique_rows(records, complete=complete and bool(idempotency_key.strip()))
    if not distinct.complete:
        return EvidenceRows(complete=False)
    return EvidenceRows((r for r in distinct if r["idempotency_key"] == idempotency_key), complete=True)


@guarded_adapter
async def void_profile_record_via_ui(
    profile: TargetSystemProfile,
    base_url: str,
    idempotency_key: str,
    vault: CredentialVault,
    secret_handle: Optional[VaultHandle],
    *,
    detail_url: str = "",
    headless: bool = True,
    rowid: str = "",
    expected: dict | None = None,
    check_write=None,
) -> Dict[str, Any]:
    """Only the expense portal has a known detail and void-form mapping."""
    origin = base_url.rstrip("/")
    unknown = {"status": "UNVERIFIED", "mode": "ui_playwright", "affected": None,
               "action_sent": False, "observed_status": "UNKNOWN"}
    if (profile.profile_id not in {"legacy-expense-portal", "internal-expense-ticket"}
            or not rowid.isascii() or not rowid.isdecimal() or rowid.startswith("0")
            or detail_url != f"{origin}/expense/detail.html?id={rowid}"
            or not expected or expected.get("idempotency_key") != idempotency_key
            or not all(str(expected.get(k) or "").strip() for k in ("idempotency_key", "vendor", "tax_id"))
            or not amount_minor(expected.get("amount")) or not profile.receipt_selector):
        return unknown

    async with managed_playwright_browser(headless=headless, viewport={"width": 1280, "height": 860},
                                          kind="live") as (_, _, page), action_tab(page):
        await login_profile_page(page, profile, origin, vault, secret_handle)

        async def ticket_status() -> str:
            receipt = page.locator(profile.receipt_selector)
            if page.url != detail_url or await receipt.count() != 1 or not await receipt.is_visible():
                return ""
            data = await receipt.evaluate("""el => {
                const unique = id => {
                    const nodes = el.querySelectorAll('#detail-' + id)
                    return nodes.length === 1 ? nodes[0].innerText.trim() : ''
                }
                return {key: el.dataset.ticketNo, ticket: unique('ticket-no'),
                    status: el.dataset.status, visible: unique('status'), vendor: unique('vendor-name'),
                    amount: unique('expense-amount'), tax: unique('cost-center')}
            }""", timeout=1000)
            if (data.get("key") == data["ticket"] == idempotency_key
                    and data["vendor"] == expected["vendor"] and data["tax"] == expected["tax_id"]
                    and amount_minor(parse_amount_text(data["amount"])) == amount_minor(expected["amount"])
                    and data.get("status") == data["visible"]):
                return data["visible"]
            return ""

        try:
            response = await page.goto(detail_url, wait_until="domcontentloaded")
            if (not response or not response.ok or response.url != detail_url
                    or response.request.redirected_from is not None):
                return unknown
            previous = await ticket_status()
            unknown["observed_status"] = previous or "UNKNOWN"
            if previous == "VOIDED":
                return {**unknown, "status": "ALREADY_VOIDED"}
            button = page.locator(profile.receipt_selector).locator(profile.void_button_selector or "#btn-void-expense")
            if previous != "POSTED" or await button.count() != 1 or not await button.is_visible():
                return unknown
            # Bind the actual submission, including submitter overrides and duplicate form fields.
            form = await button.evaluate("""el => {
                const f = el.form
                if (!f || el.type !== 'submit' || el.hasAttribute('formaction') ||
                    el.hasAttribute('formmethod') || el.hasAttribute('formtarget')) return {}
                return {ids: new FormData(f, el).getAll('id'), method: f.method, action: f.action,
                        target: f.target, url: location.href}
            }""", timeout=1000)
            if (form.get("ids") != [rowid] or form["method"] != "post" or form["url"] != detail_url
                    or form["action"] != origin + "/expense/void" or form["target"] not in ("", "_self")):
                return unknown
            observed_id = form["ids"][0]
            submission = FormSubmission.void(origin, idempotency_key, rowid)
            if not isinstance(check_write, WriteGate):
                if check_write:
                    check_write()
                return unknown
            if not submission.bound(check_write.action) or check_write.started:
                return unknown

            async def authorize_void(route):
                request = route.request
                if request.method in ("GET", "HEAD", "OPTIONS") and not submission.is_write_url(request.url):
                    await route.fallback()
                    return
                if unknown["action_sent"] or not submission.accepts(request):
                    await route.abort()
                    return
                try:
                    check_write()
                except Exception:
                    await route.abort()
                    return
                unknown.update(action_sent=True, observed_status="UNKNOWN")
                page._beebridge_allowed_request = request
                await route.fallback()

            previous_fence = getattr(page, "_beebridge_write_fence", None)
            await page.route("**/*", authorize_void)
            if previous_fence:
                await page.unroute("**/*", previous_fence)
            if check_write:
                check_write()
            async with page.expect_navigation(wait_until="domcontentloaded", timeout=5000) as navigation:
                await button.click(timeout=5000)
            response = await navigation.value
            if not response or not response.ok:
                return unknown
            unknown["observed_status"] = await ticket_status() or "UNKNOWN"
            if not unknown["action_sent"] or unknown["observed_status"] != "VOIDED":
                return unknown
        except PlaywrightError as exc:
            logger.debug("Could not establish void status on the original ticket: %s", exc)
            return unknown
        return {
            **unknown, "status": "VOIDED",
            "idempotency_key": idempotency_key, "detail_url": page.url, "rowid": observed_id,
        }


async def _expense_receipt(page: Page) -> dict:
    """Capture explicit references before the submission browser closes."""
    return await page.evaluate("""() => {
        const receipts = document.querySelectorAll('#expense-receipt');
        const fields = selector => Array.from(document.querySelectorAll(selector), el => el.innerText.trim());
        const receipt = receipts[0];
        return {
            url: location.href, count: receipts.length,
            key: receipt?.dataset.ticketNo, status: receipt?.dataset.status,
            titles: fields('#expense-receipt h2'),
            ids: Array.from(document.querySelectorAll('#expense-receipt [name=id]'), el => el.value),
            ticket: fields('#detail-ticket-no'), vendor: fields('#detail-vendor-name'),
            amount: fields('#detail-expense-amount'), tax: fields('#detail-cost-center'),
            state: fields('#detail-status')
        };
    }""")


@guarded_adapter
async def execute_profile_order_with_twin(
    profile: TargetSystemProfile,
    payload: Dict[str, Any],
    *,
    vault: CredentialVault,
    secret_handle: Optional[VaultHandle] = None,
    skills_root: Path,
    skill: Optional[CompiledSkillSpec] = None,
    base_url: Optional[str] = None,
    chaos_faults: Optional[List[FaultId]] = None,
    headless: bool = True,
    capture_screenshots: bool = True,
    include_screenshot_b64: bool = False,
    on_trace: Optional[Any] = None,
    browser_mode: str = "headless",
    browser_channel: str = "",
    cdp_url: str = "",
    user_data_dir: Optional[Path] = None,
    run_id: str = "",
    check_write=None,
    approval_bound: bool = False,
    uploads=None,
    on_phase=None,
    retire=None,
    renew=None,
    stage: SkillStage | None = None,
) -> Dict[str, Any]:
    """零核心改码通用闭环执行器：Tier-1 0-Token -> ShadowTwinSandbox 断网自愈 -> JIT 回编译 -> UI 对账。"""
    origin = (base_url or profile.base_url).rstrip("/")
    if not isinstance(check_write, WriteGate) or check_write.started:
        raise PermissionError("The Web submit adapter requires an unused Runner permit")
    run_id = run_id or f"prof_{uuid.uuid4().hex[:8]}"
    eff_skill = skill or build_profile_baseline_skill(profile, base_url=origin)
    stage = stage or SkillStage(run_id, profile.profile_id, None, skills_root)
    expected_entry_url = f"{origin}{profile.entry_path}"
    if eff_skill.target_url != expected_entry_url:
        rewritten_steps = [
            s.model_copy(update={"selector": expected_entry_url})
            if s.action == "goto" and s.intent == "open_profile_entry"
            else s
            for s in eff_skill.steps
        ]
        eff_skill = eff_skill.model_copy(
            update={"target_url": expected_entry_url, "steps": rewritten_steps}
        )
    interceptor = PlaywrightChaosInterceptor(chaos_faults) if chaos_faults else None

    trace_shots: List[str] = []

    def _collect_trace(ev: Any) -> None:
        if getattr(ev, "screenshot_b64", None):
            trace_shots.append(str(ev.screenshot_b64))
        if on_trace is not None:
            on_trace(ev)

    executor = Tier1CompiledExecutor(
        vault=vault,
        on_event=_collect_trace, check_write=check_write,
        capture_screenshots=capture_screenshots,
        include_screenshot_b64=include_screenshot_b64,
    )
    recorder = PlaywrightTrafficRecorder()
    heal_meta: Optional[Dict[str, Any]] = None

    check_table = profile.reconcile_mode == "ui_table"
    key = str(payload.get("idempotency_key") or "").strip()
    if check_table:
        payload = {**payload, "idempotency_key": key}
    executor.uploads = uploads or {}

    def halt(status: str, reason: str, *, submitted: bool = False) -> dict:
        # A blocked replay still consumed the model budget and ran the twin.
        # Keep only the counters and report summary, never raw capture data.
        meta = heal_meta or {}
        report = meta.get("verification_report", {})
        return {
            "status": status, "reason": reason, "run_id": run_id, "skill": eff_skill,
            "send_action_id": check_write.action_id if executor._sent_request else "",
            "skill_version": eff_skill.version, "healed": bool(meta.get("healed")),
            "evolved_from": meta.get("evolved_from", eff_skill.evolved_from or ""),
            "twin_passed": meta.get("twin_passed", "N/A"),
            "outbound_prod_calls": meta.get("outbound_prod_calls", 0),
            "verification_report": {k: report[k] for k in (
                "status", "passed_count", "total_count", "outbound_prod_calls",
                "run_id", "app_type", "profile_id", "skill_id", "skill_version", "candidate_sha256",
            ) if k in report},
            "token_used": meta.get("total_tokens", 0),
            "prompt_tokens": meta.get("prompt_tokens", 0),
            "completion_tokens": meta.get("completion_tokens", 0),
            "model_name": meta.get("model_name", "tier1-zero-token"),
            "latency_ms": 0.0, "reconciliation_rate": None, "ui_rows": [],
            "reconcile_checks": {"mode": profile.reconcile_mode, "submitted": submitted,
                                 "submission_verified": False, "observation_failed": status == "UNVERIFIED"},
        }

    async def phase(role, status, name="agent_phase", **data):
        if on_phase:
            await on_phase(name, {"role": role, "role_status": status, **data})

    async def handoff(sender, role, event):
        await phase(role, "RUNNING", "swarm_handoff", from_role=sender, to_role=role, event=event)

    async def precheck(active_page: Page | None = None) -> dict | None:
        if not profile.list_path.strip():
            return halt("UNVERIFIED", "未配置台账查询路径，未提交")
        if not key:
            return halt("UNVERIFIED", "台账查重缺少单号")
        try:
            if active_page is not None:
                before = await _read_profile_ledger(active_page, profile, origin, key)
            else:
                before = await query_profile_records_via_ui(
                    profile, origin, key, vault, secret_handle, headless=headless,
                )
        except (PlaywrightError, ValueError, RuntimeError, OSError):
            return halt("UNVERIFIED", "无法查询目标台账，未提交")
        if getattr(before, "complete", False) is not True:
            return halt("UNVERIFIED", "无法确认台账已完整读取，未提交")
        if before:
            return halt("REVIEW_REQUIRED", "目标台账中已有相同单号，未提交")
        return None

    if check_table and (blocked := await precheck()):
        return blocked

    # Popup navigations use the context route. Retire the action page before
    # releasing that route, including during cancellation and session teardown.
    async with AsyncExitStack() as guards, BrowserSessionManager(
        headless=headless,
        interceptor=interceptor,
        dolibarr_login=None,
        browser_mode=browser_mode,
        browser_channel=browser_channel,
        cdp_url=cdp_url,
        user_data_dir=user_data_dir,
        target_url_hint=f"{origin}{profile.entry_path}",
        action_page=True,
    ) as page:
        await guards.enter_async_context(action_tab(page, protected_paths=write_paths_for(profile)))
        if hasattr(page, "route"):
            executor.submission = FormSubmission.create(profile, origin, payload, executor.uploads)
            if not executor.submission.bound(check_write.action):
                raise PermissionError("The Runner permit identifies another Web target or order")
        recorder.attach(page)
        await login_profile_page(page, profile, origin, vault, secret_handle)

        async def run_skill() -> Dict[str, Any]:
            if isinstance(check_write, WriteGate):
                check_write.dispatch(executor.execute)
            elif check_write:
                check_write()
            if heal_meta:
                stage.begin()
            return await executor.execute(
                run_id, eff_skill, page, payload, secret_handle=secret_handle,
                write_paths=tuple(profile.write_endpoint_paths),
                receipt_selector=profile.receipt_selector,
            )

        try:
            exec_res = await run_skill()
        except LocatorNotFoundError as exc:
            from packages.openjiuwen_legacy_mcp.workflow_engine import BeeBridgeWorkflowEngine

            if ((isinstance(check_write, WriteGate) and (check_write.started or check_write.action.phase != "AUTHORIZED"))
                    or executor.write_phase != "PRE_SUBMIT" or executor._sent_request
                    or not BeeBridgeWorkflowEngine.can_replay(eff_skill, exc)):
                return halt("UNVERIFIED", "提交结果待核实，禁止自动重投", submitted=True)
            if approval_bound:
                return halt("REVIEW_REQUIRED", "原审批仅适用于已核验的技能，请重新审批变更后的计划")
            # Revoke before even the first awaited event. The successor is only a reservation.
            if isinstance(check_write, WriteGate):
                if retire:
                    retire()
                else:
                    check_write.action.renew(confirmed_unsent=True)
            failed_step = int(exc.details.get("failed_step", eff_skill.steps[-1].step_id))
            await phase("runner", "DRIFT_HALT")
            await handoff("runner", "scout", "capture_twin_snapshot_request")
            reader = SnapshotReader.bind(capture_live_twin_snapshot, page, recorder, vault.registered_plaintexts())
            snap = await reader.capture(
                snapshot_id=f"twin_{profile.profile_id}_{uuid.uuid4().hex[:6]}",
                failed_step_id=failed_step,
                error_code=exc.code.value,
            )
            await phase("scout", "COMPLETED", "twin_snapshot_ready", snapshot_id=snap.snapshot_id,
                        som_marks_count=len(snap.som_marks), som_screenshot_b64=snap.som_screenshot_b64)
            await handoff("scout", "weaver", "heal_in_twin_request")
            twin = ShadowTwinSandbox(healer=Tier2MultimodalHealer(), profile=profile)
            try:
                patch = await twin.run_offline_healing(
                    snap, eff_skill.model_copy(deep=True), registered_secrets=vault.registered_plaintexts()
                )
            except (
                httpx.HTTPStatusError,
                httpx.HTTPError,
                ConfigurationError,
                ModelOutputInvalidError,
                RuntimeError,
            ) as heal_exc:
                logger.warning(
                    "Tier-2 VLM self-healing failed for profile=%s after locator error (%s): %s",
                    profile.profile_id,
                    exc,
                    heal_exc,
                )
                hint = ""
                if isinstance(heal_exc, httpx.HTTPStatusError):
                    status_code = heal_exc.response.status_code
                    if status_code in {401, 403}:
                        hint = f" (HTTP {status_code}: invalid or unauthorized LLM_API_KEY / VLM_API_KEY)"
                    else:
                        hint = f" (VLM/LLM upstream returned HTTP {status_code})"
                elif isinstance(heal_exc, ConfigurationError):
                    hint = " (missing or placeholder LLM_API_KEY / VLM_API_KEY in .env)"
                raise RuntimeError(
                    f"Tier-1 locator failed ({exc}); VLM self-healing could not complete{hint}: {heal_exc}"
                ) from heal_exc
            evolved_from_ver = eff_skill.version
            base = eff_skill
            evolved, diff_lines = JITSkillCompiler().compile_candidate(base, patch, stage, failed_step=failed_step)
            alias_cases: List[Dict[str, Any]] = []
            for n in range(1, 4):
                case_data: Dict[str, Any] = {
                    "idempotency_key": f"TW-{uuid.uuid4().hex[:5]}",
                    "vendor": f"TwinVendor-{n}",
                    "amount": 1200.0 + n * 500,
                    "tax_id": f"CC-{n:02d}",
                }
                for cf in profile.custom_fields:
                    if cf.key not in case_data:
                        if cf.field_type == "email":
                            case_data[cf.key] = f"twin_{n}@example.com"
                        elif cf.field_type == "url":
                            case_data[cf.key] = f"https://example.com/twin/{n}"
                        elif cf.field_type == "tel":
                            case_data[cf.key] = f"1380013800{n}"
                        elif cf.field_type == "search":
                            case_data[cf.key] = f"twin_search_{n}"
                        elif cf.field_type == "color":
                            case_data[cf.key] = "#2563eb"
                        elif cf.field_type == "range":
                            case_data[cf.key] = str(20 * n)
                        elif cf.field_type == "date":
                            case_data[cf.key] = f"2026-01-0{n}"
                        elif cf.field_type == "time":
                            case_data[cf.key] = f"0{n}:30"
                        elif cf.field_type == "datetime-local":
                            case_data[cf.key] = f"2026-01-0{n}T09:30"
                        elif cf.field_type == "month":
                            case_data[cf.key] = f"2026-0{n}"
                        elif cf.field_type == "week":
                            case_data[cf.key] = f"2026-W0{n}"
                        elif cf.field_type == "number":
                            case_data[cf.key] = str(100 * n)
                        elif cf.field_type == "password":
                            case_data[cf.key] = f"TwinPass!{n}"
                        elif cf.field_type == "file":
                            case_data[cf.key] = ""
                        elif cf.field_type == "checkbox":
                            case_data[cf.key] = True
                        elif cf.field_type == "radio":
                            case_data[cf.key] = cf.options[0] if cf.options else True
                        elif cf.field_type == "select" and cf.options:
                            case_data[cf.key] = [cf.options[0]] if cf.multiple else cf.options[0]
                        else:
                            case_data[cf.key] = f"twin_{cf.key}_{n}"
                alias_cases.append(case_data)
            bound_report = await stage.verify(twin, snap, evolved, alias_cases)
            eff_skill = evolved
            heal_meta = {
                "healed": stage.twin == "VERIFIED" and not stage.reason,
                "evolved_from": evolved.evolved_from or evolved_from_ver,
                "twin_passed": f"{bound_report['passed_count']}/{bound_report['total_count']}",
                "outbound_prod_calls": bound_report["outbound_prod_calls"],
                "verification_report": bound_report,
                "som_marks_count": len(snap.som_marks),
                "som_screenshot_b64": snap.som_screenshot_b64,
                "prompt_tokens": int(patch.prompt_tokens),
                "completion_tokens": int(patch.completion_tokens),
                "total_tokens": int(patch.prompt_tokens + patch.completion_tokens),
                "model_name": str(patch.model_name),
                "diff_lines": diff_lines,
                "snapshot_id": snap.snapshot_id,
                "snapshot_sha256": snap.content_sha256,
            }
            await phase("weaver", "HEALED" if heal_meta["healed"] else "FAILED",
                        "twin_healed" if heal_meta["healed"] else "twin_failed", new_version=evolved.version,
                        **{k: heal_meta[k] for k in ("evolved_from", "twin_passed", "prompt_tokens",
                                                    "completion_tokens", "model_name", "diff_lines",
                                                    "som_screenshot_b64", "outbound_prod_calls", "verification_report")})
            if check_table and (blocked := await precheck(page)):
                return blocked
            await handoff("weaver", "guardian", "request_candidate_permit")
            if (not isinstance(check_write, WriteGate) or not renew or check_write.started
                    or check_write.action.phase != "RESERVED" or stage.run != run_id
                    or stage.profile != profile.profile_id or not stage.allow(executor.write_phase, base, evolved)
                    or renew(evolved) is not True):
                return halt("REVIEW_REQUIRED", "候选未获当前授权，已隔离，请人工复核")
            check_write = WriteGate(check_write.action, check_write.check)
            executor.check_write = check_write
            await handoff("guardian", "runner", "replay_healed_skill_request")
            try:
                exec_res = await run_skill()
            except (LocatorNotFoundError, PermissionError, PlaywrightError, RuntimeError):
                sent = check_write.started or executor.write_phase != "PRE_SUBMIT"
                return halt("UNVERIFIED" if sent else "REVIEW_REQUIRED",
                            "候选试用失败，已隔离，请人工核对，禁止重投", submitted=sent)

        receipt_text = ""
        http = exec_res.get("write_http")
        uncertain = exec_res.get("status") == "UNVERIFIED" or not exec_res.get("did_submit")
        rejected = False
        deadline = asyncio.get_running_loop().time() + 3.5
        try:
            while True:
                rejected = bool(await visible_text(page, profile.rejection_selector or ".error, .alert-error"))
                if rejected or uncertain or profile.reconcile_mode != "receipt_text" or not profile.receipt_selector:
                    break
                current = await visible_text(page, profile.receipt_selector)
                if current and current != exec_res.get("receipt_before"):
                    receipt_text = current
                    break
                if (http and http >= 400) or asyncio.get_running_loop().time() >= deadline:
                    break
                await asyncio.sleep(0.1)
        except PlaywrightError as exc:
            logger.debug("Could not verify the submission on the result page: %s", exc)
            uncertain = True
        detail_url = page.url
        expense_receipt = None
        if check_table and profile.profile_id in _EXPENSE_PROFILES and not rejected and exec_res.get("did_submit"):
            try:
                expense_receipt = await _expense_receipt(page)
                detail_url = expense_receipt["url"]
            except PlaywrightError:
                uncertain = True
        if include_screenshot_b64:
            is_custom_profile = profile.profile_id not in {"dolibarr-erp-sync", "legacy-expense-portal"}
            final_shot_b64: Optional[str] = None
            if is_custom_profile:
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=1500)
                except PlaywrightError as _wait_exc:
                    logger.debug("Post-execution domcontentloaded wait skipped: %s", _wait_exc)
                try:
                    # A short receipt may be mostly white. Keep it even when the
                    # intermediate-frame filter would discard it. Avoid expanding
                    # the rendering surface in a native visible window.
                    png_bytes = await page.screenshot(type="png", full_page=page.viewport_size is not None)
                    if png_bytes:
                        final_shot_b64 = base64.b64encode(png_bytes).decode("ascii")
                except PlaywrightError as _shot_exc:
                    logger.warning(
                        "Result screenshot failed for profile %s (%s); retrying viewport capture",
                        profile.profile_id,
                        _shot_exc,
                    )
            if not final_shot_b64:
                _, final_shot_b64 = await executor._screenshot_digest(page, encode_b64=True)
            if final_shot_b64:
                trace_shots.append(final_shot_b64)

    # A late rejection can invalidate an already visible receipt. Read the
    # action page's final guard state only after the browser session has exited.
    write_blocked = exec_res.get("write_blocked") or executor.write_blocked(page)
    uncertain = uncertain or write_blocked
    ui_rows: List[Dict[str, Any]] = []
    table_ok = None
    checks: Dict[str, Any] = {}
    verdict = ""
    reference = receipt_reference(expense_receipt, origin, payload)
    ledger = None
    if check_table and not (uncertain or rejected or (http and http >= 400)):
        try:
            ui_rows = await query_profile_records_via_ui(
                profile, origin, key, vault, secret_handle,
                headless=headless,
            )
            ledger = web_readback(profile, origin, payload, ui_rows, reference)
            checks.update(ledger.checks)
            table_ok = ledger.verified
            if not table_ok:
                verdict = ledger.status
                uncertain = verdict == "UNVERIFIED"
        except (PlaywrightError, ValueError, RuntimeError, OSError) as exc:
            logger.warning("Could not read reconciliation table for %s: %s", profile.profile_id, exc)
            uncertain = True
    status, recon_rate = classify(profile.reconcile_mode, http, rejected, bool(receipt_text), table_ok)
    if write_blocked:
        verdict = "REVIEW_REQUIRED"
    if verdict:
        status, recon_rate = verdict, None
    checks.update(mode=profile.reconcile_mode, submission_verified=status == "POSTED",
                  response_status=http, receipt_visible=bool(receipt_text), rejected=rejected,
                  submitted=bool(exec_res.get("did_submit")), observation_failed=uncertain)
    reason = ""
    if write_blocked:
        reason = ("已发送请求，后续请求被拦截，请只读核对，勿重复提交" if executor._sent_request else
                  "未发送获准的提交请求。请核对表单地址、请求方法、字段和已登记的默认值。")
    elif rejected:
        reason = "目标系统拒收，提交失败"
    elif checks.get("receipt_conflict"):
        reason = "报销详情回执与独立台账记录不一致，需人工复核"
    elif status == "REVIEW_REQUIRED":
        reason = "目标台账存在同号多条记录或业务字段不符，需人工复核"
    elif status == "UNVERIFIED":
        reason = (f"HTTP {http}，" if http and http >= 400 else "") + "提交结果待核实，请先查验目标系统，勿重复提交"
    if heal_meta and status != "POSTED":
        reason += "。候选已隔离，请人工核对"
    return {
        "status": status,
        "reason": reason,
        "send_action_id": check_write.action_id if (executor._sent_request or
            (not hasattr(page, "route") and exec_res.get("did_submit") is True)) else "",
        "write_http": http,
        "run_id": run_id,
        "skill": eff_skill,
        "skill_version": eff_skill.version,
        "evolved_from": heal_meta["evolved_from"] if heal_meta else (eff_skill.evolved_from or ""),
        "healed": heal_meta is not None,
        "token_used": heal_meta["total_tokens"] if heal_meta else 0,
        "prompt_tokens": heal_meta["prompt_tokens"] if heal_meta else 0,
        "completion_tokens": heal_meta["completion_tokens"] if heal_meta else 0,
        "model_name": heal_meta["model_name"] if heal_meta else "tier1-zero-token",
        "twin_passed": heal_meta["twin_passed"] if heal_meta else "N/A",
        "outbound_prod_calls": heal_meta["outbound_prod_calls"] if heal_meta else 0,
        "verification_report": heal_meta["verification_report"] if heal_meta else {},
        "diff_lines": heal_meta["diff_lines"] if heal_meta else [],
        "som_screenshot_b64": heal_meta["som_screenshot_b64"] if heal_meta else "",
        "prod_screenshot_b64": trace_shots[-1] if trace_shots else "",
        "heal_meta": heal_meta,
        "reconciliation_rate": recon_rate,
        "reconcile_checks": checks,
        "receipt_reference": reference,
        "ledger_result": ledger,
        "ui_rows": ui_rows,
        "detail_url": detail_url,
        "latency_ms": exec_res.get("latency_ms", 0.0),
        "field_readbacks": exec_res.get("field_readbacks", []),
        "step_timeline": exec_res.get("step_timeline", []),
    }
