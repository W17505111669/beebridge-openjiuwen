"""真实开源企业级老系统 Dolibarr ERP & Treasury（PHP + MariaDB）适配器、UI-Only 核对/作废原语与评测真值裁判（Oracle）。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
import pymysql
from playwright.async_api import Error as PlaywrightError

from packages.swarm_agents.runtime import guarded_adapter
from packages.openjiuwen_legacy_mcp.config import get_settings, is_local_only
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows, amount_minor, parse_amount_text, unique_rows
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, ElementFingerprint, SOPStep

_CFG = get_settings()
DOLIBARR_ERP_URL = _CFG.dolibarr_erp_url
DOLIBARR_TREASURY_URL = _CFG.dolibarr_treasury_url
DOLIBARR_ADMIN_USER = _CFG.dolibarr_admin_user
DOLIBARR_ADMIN_PASSWORD = _CFG.dolibarr_admin_password

MARIADB_HOST = _CFG.mariadb_host
MARIADB_PORT = _CFG.mariadb_port
MARIADB_USER = _CFG.mariadb_user
MARIADB_PASSWORD = _CFG.mariadb_password
ERP_DB_NAME = _CFG.dolibarr_erp_db
TREASURY_DB_NAME = _CFG.dolibarr_treasury_db

_REQUIRED_CONTAINERS = (
    "beebridge-redis",
    "beebridge-mariadb",
    "beebridge-dolibarr-erp",
    "beebridge-dolibarr-treasury",
)


def get_db_name_for_url(base_url: str) -> str:
    """根据 Dolibarr 实例端口/URL 路由至对应 MariaDB 库名（仅供评测 Oracle 与 DB_ORACLE_MODE 使用）。"""
    parsed = urlsplit(base_url)
    if parsed.port == 8102 or "8102" in base_url or "treasury" in base_url.lower():
        return TREASURY_DB_NAME
    return ERP_DB_NAME


def _is_stack_listening() -> bool:
    try:
        r1 = httpx.get(f"{DOLIBARR_ERP_URL}/index.php", timeout=1.5)
        r2 = httpx.get(f"{DOLIBARR_TREASURY_URL}/index.php", timeout=1.5)
        conn = pymysql.connect(
            host=MARIADB_HOST,
            port=MARIADB_PORT,
            user=MARIADB_USER,
            password=MARIADB_PASSWORD,
            database=ERP_DB_NAME,
            connect_timeout=2,
        )
        conn.close()
        return r1.status_code == 200 and r2.status_code == 200
    except Exception:
        return False


def _has_native_docker() -> bool:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    try:
        res = subprocess.run(
            [docker_bin, "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4.0,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _build_container_start_cmd() -> List[str]:
    """按操作系统与本地 Docker 可用性生成容器唤醒命令，彻底解除 WSL Ubuntu-22.04 硬编码。"""
    if sys.platform != "win32":
        if not shutil.which("docker"):
            raise RuntimeError("Native docker CLI not found on Linux/macOS host.")
        return ["docker", "start", *_REQUIRED_CONTAINERS]

    if _has_native_docker():
        return ["docker", "start", *_REQUIRED_CONTAINERS]

    wsl_bin = shutil.which("wsl.exe") or shutil.which("wsl")
    if not wsl_bin:
        raise RuntimeError("Neither native Docker CLI nor WSL CLI is available on Windows host.")

    distro = os.getenv("WSL_DISTRO", "").strip()
    start_sh = f"docker start {' '.join(_REQUIRED_CONTAINERS)} >/dev/null 2>&1 || true; sleep 30"
    cmd = [wsl_bin]
    if distro:
        cmd.extend(["-d", distro])
    cmd.extend(["--", "bash", "-lc", start_sh])
    return cmd


def ensure_legacy_stack_ready(wait_seconds: float = 20.0) -> Optional[subprocess.Popen[bytes]]:
    """确保 Redis 7、MariaDB 10.11 与双 Dolibarr 容器已唤醒且端口就绪（跨平台 Docker / 可选 WSL）。"""
    if is_local_only():
        raise RuntimeError("BEEBRIDGE_LOCAL_ONLY 已禁用 Dolibarr、MariaDB 和容器自动启动。")
    if _is_stack_listening():
        return None

    cmd = _build_container_start_cmd()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.perf_counter() + wait_seconds
    while time.perf_counter() < deadline:
        if _is_stack_listening():
            return proc
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(
        f"Dolibarr/MariaDB stack failed to become ready in time via command: {' '.join(cmd)}"
    )


async def login_dolibarr_page(
    page: Any,
    base_url: str,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    username: str = DOLIBARR_ADMIN_USER,
) -> None:
    """使用 CredentialVault 隔离填充口令登录真实 Dolibarr Web 会话。"""
    origin = base_url.rstrip("/")
    await page.goto(f"{origin}/index.php", wait_until="domcontentloaded")
    if await page.locator("#username").count() > 0 and await page.locator("#username").first.is_visible():
        await page.locator("#username").fill(username)
        await vault.safe_fill_secret(page, "#password", secret_handle)
        await page.locator("input[type='submit']").first.click()
        await page.wait_for_load_state("domcontentloaded")


def extract_card_url_from_receipt(receipt_text: str) -> str:
    """从 Tier1 提交回执（POSTED:http.../societe/card.php?socid=...）中提取卡片详情 URL。"""
    txt = str(receipt_text or "").strip()
    # Both the legacy raw URL and Tier1's POSTED: URL still need a ledger match.
    url = txt.removeprefix("POSTED:").strip()
    return url if url.startswith(("http://", "https://")) and "socid=" in url else ""


async def parse_dolibarr_card_from_page(page: Any, expected_key: str = "") -> Dict[str, Any]:
    """[UI-ONLY 生产对账原语] 直接从 Dolibarr /societe/card.php 页面 DOM 解析主数据与状态（0 SQL）。"""
    parsed = urlsplit(page.url or "")
    qs = parse_qs(parsed.query)
    rowid = int(qs["socid"][0]) if "socid" in qs and qs["socid"][0].isdigit() else 0

    raw_data = await page.evaluate(
        """async () => {
            const one = selector => {
                const nodes = document.querySelectorAll(selector);
                return nodes.length === 1 ? nodes[0] : null;
            };
            const visible = el => el && !el.closest('[hidden], [aria-hidden=true]') &&
                el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) &&
                [...el.getClientRects()].some(rect => rect.width > 0 && rect.height > 0);
            const aliasSelector = '.banner-object-name-alias, .refidno.opacitymedium';
            const badgeSelector = '.statusref .badge-status, .statusref span';
            const aliasEl = document.querySelector(aliasSelector);
            const refidEl = one('.arearef .refid');
            const badge = one(badgeSelector);
            const panel = one('.statusref');
            const snapshot = () => {
                if (document.readyState !== 'complete' ||
                    document.querySelector('[aria-busy=true], .jnotify-error, div.error, #username') ||
                    !visible(aliasEl) || one(aliasSelector) !== aliasEl ||
                    !visible(refidEl) || one('.arearef .refid') !== refidEl ||
                    !visible(panel) || one('.statusref') !== panel ||
                    !visible(badge) || one(badgeSelector) !== badge ||
                    badge.innerText.trim() !== badge.textContent.trim() ||
                    panel.innerText.trim() !== badge.innerText.trim() || !badge.innerText.trim()) return '';
                return JSON.stringify([location.href, aliasEl.innerText, refidEl.innerText,
                    badge.className, badge.innerText]);
            };
            const initial = snapshot();
            if (initial) await new Promise(resolve => setTimeout(resolve, 50));
            const stable = initial && initial === snapshot();
            const alias = aliasEl ? aliasEl.innerText.trim() : '';

            let vendor = '';
            if (refidEl) {
                for (const node of refidEl.childNodes) {
                    if (node.nodeType === 3) {
                        const t = node.textContent.trim();
                        if (t) { vendor = t; break; }
                    }
                }
                if (!vendor) {
                    const firstLine = (refidEl.innerText || '').split('\\n')[0].trim();
                    vendor = firstLine;
                }
            }

            const statusClass = stable ? badge.className : '';
            const statusText = stable ? badge.innerText.trim() : '';

            let capitalText = '';
            let profId1Text = '';
            for (const tr of document.querySelectorAll('table.tableforfield tr')) {
                const tds = tr.querySelectorAll('td');
                if (tds.length < 2) continue;
                const label = (tds[0].innerText || '').trim().toLowerCase();
                const cpVal = tds[1].querySelector('.clipboardCPValue');
                let val = '';
                if (cpVal) {
                    val = (cpVal.textContent || cpVal.innerText || '').trim();
                } else {
                    const clone = tds[1].cloneNode(true);
                    clone.querySelectorAll('.clipboardCPValueToPrint, .clipboardCPButton, .clipboardCPTick, .clipboardCPText, .hideobject').forEach((n) => n.remove());
                    val = (clone.innerText || clone.textContent || '').trim();
                }
                if (label.includes('capital') || label.includes('注册资本') || label.includes('资本')) {
                    capitalText = val;
                } else if (
                    !profId1Text &&
                    (label.includes('profid1') || label.includes('professional id 1') || label.includes('siren') || label.includes('tax') || label.includes('税号'))
                ) {
                    profId1Text = val;
                }
            }
            return { alias, vendor, statusClass, statusText, capitalText, profId1Text };
        }"""
    )

    classes = str(raw_data.get("statusClass") or "").casefold().split()
    text = str(raw_data.get("statusText") or "").strip().casefold()
    states = set()
    for badge in classes:
        if badge.startswith("badge-status") and badge != "badge-status":
            states.add({"badge-status4": "POSTED", "badge-status5": "VOIDED",
                        "badge-status6": "VOIDED"}.get(badge, "UNKNOWN"))
    if text in {"open", "in activity", "active", "活跃", "活动", "启用"}:
        states.add("POSTED")
    elif text in {"closed", "ceased", "activity ceased", "inactive", "停用", "已关闭"}:
        states.add("VOIDED")
    elif text:
        states.add("UNKNOWN")
    status = states.pop() if len(states) == 1 else "UNKNOWN"
    if (not rowid or parsed.query != f"socid={rowid}" or not parsed.path.endswith("/societe/card.php")
            or parsed.fragment or page.url != parsed.geturl()
            or (expected_key and raw_data.get("alias") != expected_key)):
        status = "UNKNOWN"

    return {
        "rowid": rowid,
        "card_url": page.url,
        "idempotency_key": str(raw_data.get("alias") or "").strip(),
        "vendor": str(raw_data.get("vendor") or "").strip(),
        "amount": parse_amount_text(str(raw_data.get("capitalText") or "")),
        "tax_id": str(raw_data.get("profId1Text") or "").strip(),
        "status": status,
        "source": "ui_playwright",
    }


_LIST_SNAPSHOT = r"""() => {
    const tables = document.querySelectorAll('table.liste');
    if (tables.length !== 1 || document.readyState !== 'complete' ||
        document.querySelector('[aria-busy=true], .jnotify-error, div.error, #username')) {
        return {loaded: false};
    }
    const links = [];
    let noRows = false;
    const empty = /^(no records found|no record found|no results|暂无记录|没有找到记录|无记录)$/i;
    for (const tr of tables[0].rows) {
        const cards = [...tr.querySelectorAll('a[href*="card.php?"]')]
            .filter(a => a.pathname.endsWith('/societe/card.php') && new URL(a.href).searchParams.has('socid'));
        if (!cards.length && tr.matches('.liste_titre, .liste_titre_filter, .liste_titre_create')) continue;
        if (!cards.length && tr.cells.length === 1 && tr.cells[0].hasAttribute('colspan') &&
                empty.test(tr.innerText.trim()) && !noRows) {
            noRows = true;
            continue;
        }
        if (!tr.matches('.oddeven, .pair, .impair') ||
            new Set(cards.map(a => new URL(a.href).searchParams.get('socid'))).size !== 1)
            return {loaded: false};
        links.push(cards[0].href);
    }
    const next = [...document.querySelectorAll(
        'a[rel=next], a.paginationnext, .paginationnext a, a:has(.fa-chevron-right)')];
    const end = document.querySelector('.paginationnext.disabled, [rel=next][aria-disabled=true]');
    const destinations = new Set(next.filter(a => !a.closest('.disabled, [aria-disabled=true]')).map(a => a.href));
    if (destinations.size > 1 || (destinations.size && (end || noRows)) || (noRows && links.length))
        return {loaded: false};
    const count = document.querySelector('.listtotal, .liste_titre .opacitymedium');
    const match = count && count.textContent.trim().match(/^\(?(\d+)\)?$/);
    return {links, loaded: links.length > 0 || noRows, next: [...destinations][0] || '',
            last: !!end || noRows, total: match ? Number(match[1]) : null};
}"""


def _card_id(url: str, origin: str) -> int:
    if url.split("?")[0] != f"{origin}/societe/card.php":
        return 0
    values = parse_qs(urlsplit(url).query).get("socid", [])
    return int(values[0]) if len(values) == 1 and values[0].isdigit() else 0


def card_matches_rows(card_url: str, origin: str, rows: list[dict]) -> bool:
    """A receipt must name an observed row on this ledger, with one canonical ID."""
    prefix = f"{origin}/societe/card.php?socid="
    rid = card_url.removeprefix(prefix)
    return bool(card_url.startswith(prefix) and re.fullmatch("[1-9][0-9]*", rid)
                and any(str(row.get("rowid")) == rid for row in rows))


async def _find_card_urls_via_list_page(page: Any, base_url: str, idempotency_key: str) -> tuple[list[str], bool]:
    # Scan all statuses and aliases. A name-only search can omit a matching name_alias.
    origin = base_url.rstrip("/")
    path = f"{origin}/societe/list.php"
    url = f"{path}?search_status=-1"
    urls = []
    seen = set()
    total = None
    for number in range(1000):
        if url in seen or url.split("?")[0] != path:
            return urls, False
        params = parse_qs(urlsplit(url).query, keep_blank_values=True)
        # Page numbers are meaningful only with a stable page size, sort and scope.
        if params.pop("page", ["0"]) != [str(number)] or params != {"search_status": ["-1"]}:
            return urls, False
        seen.add(url)
        response = await page.goto(url, wait_until="load")
        if not response or not response.ok or page.url != url:
            return urls, False
        data = await page.evaluate(_LIST_SNAPSHOT)
        if not isinstance(data, dict) or data.get("loaded") is not True or not isinstance(data.get("links"), list):
            return urls, False
        if data.get("total") is not None:
            if total is not None and total != data["total"]:
                return urls, False
            total = data["total"]
        for href in data["links"]:
            link = urljoin(url, href)
            rid = _card_id(link, origin)
            if not rid:
                return urls, False
            urls.append(f"{origin}/societe/card.php?socid={rid}")
        if not data.get("next"):
            terminal = data.get("last") is True and (number == 0 or bool(data["links"]))
            return urls, terminal and (total is None or len(set(urls)) == total)
        if data.get("last") or not data["links"]:
            return urls, False
        url = urljoin(url, data["next"])
    return urls, False


async def query_dolibarr_records_via_ui(
    base_url: str,
    idempotency_key: str,
    *,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    headless: bool = True,
    card_url: str = "",
) -> EvidenceRows:
    """Only an independent, complete list plus matching details can prove uniqueness."""
    from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager

    origin = base_url.rstrip("/")
    records = []
    complete = False
    try:
        async with BrowserSessionManager(
            headless=headless,
            dolibarr_login={"base_url": base_url, "vault": vault, "secret_handle": secret_handle},
        ) as page:
            urls, complete = await _find_card_urls_via_list_page(page, base_url, idempotency_key)
            for target in urls:
                response = await page.goto(target, wait_until="load")
                if not response or not response.ok or page.url != target:
                    complete = False
                    continue
                row = await parse_dolibarr_card_from_page(page)
                if (not row["idempotency_key"] or row["rowid"] != _card_id(target, origin)
                        or row["status"] == "UNKNOWN" or row["card_url"] != target):
                    complete = False
                records.append(row)
    except Exception:
        # A partial observation can never authorize a new submission.
        complete = False
    distinct = unique_rows(records, complete=complete)
    matches = [r for r in distinct if r["idempotency_key"] == idempotency_key]
    if card_url and not card_matches_rows(card_url, origin, matches):
        distinct.complete = False
    return EvidenceRows(matches, complete=distinct.complete and bool(idempotency_key.strip()))


def _valid_object(key: str, rowid: str, expected: dict | None) -> bool:
    return bool(
        expected and key.strip() and key == expected.get("idempotency_key")
        and re.fullmatch("[1-9][0-9]*", str(rowid))
        and all(str(expected.get(k) or "").strip() for k in ("vendor", "tax_id"))
        and amount_minor(expected.get("amount")) is not None
    )


# Validate and act in one browser task. A change handler may replace any part of
# the form, so the save phase starts again from the document and its live values.
_VOID_FORM = r"""({edit, card, id, vendor, key, tax, minor, save}) => {
    const one = selector => {
        const nodes = document.querySelectorAll(selector);
        return nodes.length === 1 ? nodes[0] : null;
    };
    const form = one('form[name="formsoc"]');
    const status = one('[name="status"]');
    const button = one('[name="save"]');
    // The hidden action=update control shadows form.action in HTMLFormElement.
    const property = name => Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, name).get.call(form);
    if (location.href !== edit || !form || property('method') !== 'post' ||
        ![card, card.split('?')[0]].includes(property('action')) ||
        !['', '_self'].includes(property('target')) || document.querySelector('base[target]') ||
        !(status instanceof HTMLSelectElement) || status.multiple || status.form !== form ||
        !(button instanceof HTMLInputElement || button instanceof HTMLButtonElement) ||
        button.type !== 'submit' || button.form !== form || button.matches(':disabled') ||
        ['formaction', 'formmethod', 'formtarget', 'formenctype'].some(a => button.hasAttribute(a)))
        return false;
    const data = new FormData(form, button);
    const value = name => {
        const controls = [...property('elements')].filter(el => el.name === name);
        const values = data.getAll(name);
        return controls.length === 1 && values.length === 1 ? values[0] : null;
    };
    // Reject alternate or array-shaped request keys instead of relying on server precedence.
    for (const name of data.keys()) {
        const base = name.split('[')[0].replace(/[ .]/g, '_').toLowerCase();
        if (['id', 'rowid', 'soc_id', 'fk_soc', 'societe_id'].includes(base) ||
            (['socid', 'action', 'name', 'name_alias', 'capital', 'idprof1', 'status', 'save'].includes(base)
                && base !== name)) return false;
    }
    const capital = value('capital');
    if (value('socid') !== id || value('action') !== 'update' ||
        value('name') !== vendor || value('name_alias') !== key || value('idprof1') !== tax ||
        !/^[0-9]+(?:\.[0-9]{1,2}0*)?$/.test(capital) || Math.round(Number(capital) * 100) !== minor ||
        value('status') !== (save ? '0' : '1') || value('save') === null ||
        [...status.options].filter(o => o.value === '0' && !o.matches(':disabled')).length !== 1)
        return false;
    if (save) {
        button.click();
    } else {
        status.value = '0';
        status.dispatchEvent(new Event('change', {bubbles: true}));
    }
    return true;
}"""


@guarded_adapter
async def void_dolibarr_record_via_ui(
    base_url: str,
    idempotency_key: str,
    *,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    reason: str = "",
    headless: bool = True,
    card_url: str = "",
    rowid: str = "",
    expected: dict | None = None,
    check_write=None,
) -> Dict[str, Any]:
    """Operate only on the authorized card. The caller still needs a fresh ledger read."""
    from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager

    origin = base_url.rstrip("/")
    result = {
        "mode": "ui_playwright", "base_url": origin, "rowid": str(rowid), "reason": reason,
        "idempotency_key": idempotency_key, "affected": None, "status": "UNVERIFIED",
        "action_sent": False, "observed_status": "UNKNOWN",
    }
    if not _valid_object(idempotency_key, rowid, expected):
        return result
    url = f"{origin}/societe/card.php?socid={rowid}"
    if card_url and card_url != url:
        return result

    def observe(record: dict) -> str:
        if (str(record.get("rowid")) == str(rowid)
            and all(record.get(k) == expected[k] for k in ("idempotency_key", "vendor", "tax_id"))
            and amount_minor(record.get("amount")) == amount_minor(expected["amount"])):
            result["observed_status"] = record["status"]
        return result["observed_status"]

    def on_request(request):
        if request.method == "POST" and request.url in (url, url.split("?")[0]):
            result.update(action_sent=True, observed_status="UNKNOWN")

    async with BrowserSessionManager(
        headless=headless,
        dolibarr_login={"base_url": base_url, "vault": vault, "secret_handle": secret_handle},
    ) as page:
        response = await page.goto(url, wait_until="load")
        if not response or not response.ok or page.url != url:
            return result
        if observe(await parse_dolibarr_card_from_page(page)) != "POSTED":
            return result
        edit = page.locator('a.butAction[href*="&action=edit"], a.butAction[href*="?action=edit"]')
        if await edit.count() != 1:
            return result
        await edit.click()
        await page.wait_for_load_state("domcontentloaded")
        edit_url = page.url
        if edit_url not in (f"{url}&action=edit", f"{origin}/societe/card.php?action=edit&socid={rowid}"):
            return result
        binding = dict(edit=edit_url, card=url, id=str(rowid), vendor=expected["vendor"],
                       key=idempotency_key, tax=expected["tax_id"], minor=amount_minor(expected["amount"]))
        try:
            if check_write:
                check_write()
            if await page.evaluate(_VOID_FORM, dict(binding, save=False)) is not True:
                return result
            if check_write:
                check_write()
            page.on("request", on_request)
            try:
                if await page.evaluate(_VOID_FORM, dict(binding, save=True)) is not True:
                    return result
                await page.wait_for_url(url, wait_until="load", timeout=5000)
            finally:
                page.remove_listener("request", on_request)
            if (page.url == url and observe(await parse_dolibarr_card_from_page(page)) == "VOIDED"
                    and result["action_sent"]):
                result["status"] = "VOIDED"
        except PlaywrightError:
            return result
    return result


def _connect_mariadb(db_name: str) -> pymysql.connections.Connection:
    return pymysql.connect(
        host=MARIADB_HOST,
        port=MARIADB_PORT,
        user=MARIADB_USER,
        password=MARIADB_PASSWORD,
        database=db_name,
        autocommit=True,
        connect_timeout=5,
    )


def query_dolibarr_records(
    db_name: str = ERP_DB_NAME,
    idempotency_key: Optional[str] = None,
    limit: Optional[int] = 200,
) -> List[Dict[str, Any]]:
    """[GROUND-TRUTH ORACLE FOR CHAOSBENCH & TESTS ONLY] 直连 MariaDB llx_societe 反查独立真值账本。

    当 limit=None 或 limit<=0 时执行无截断全量查询（用于长稳压测与双库一致性全表核验）。
    """
    conn = _connect_mariadb(db_name)
    try:
        with conn.cursor() as cur:
            if idempotency_key is not None:
                cur.execute(
                    "SELECT rowid, nom, name_alias, capital, siren, status "
                    "FROM llx_societe WHERE name_alias = %s ORDER BY rowid DESC",
                    (idempotency_key,),
                )
            elif limit is not None and int(limit) > 0:
                cur.execute(
                    "SELECT rowid, nom, name_alias, capital, siren, status "
                    "FROM llx_societe WHERE name_alias IS NOT NULL AND name_alias != '' ORDER BY rowid DESC LIMIT %s",
                    (int(limit),),
                )
            else:
                cur.execute(
                    "SELECT rowid, nom, name_alias, capital, siren, status "
                    "FROM llx_societe WHERE name_alias IS NOT NULL AND name_alias != '' ORDER BY rowid DESC"
                )
            rows = cur.fetchall()
        out: List[Dict[str, Any]] = []
        for rowid, nom, name_alias, capital, siren, status in rows:
            out.append(
                {
                    "rowid": int(rowid),
                    "idempotency_key": str(name_alias or ""),
                    "vendor": str(nom or ""),
                    "amount": parse_amount_text(str(capital)),
                    "tax_id": str(siren or ""),
                    "status": {1: "POSTED", 0: "VOIDED"}.get(status, "UNKNOWN"),
                    "source": "db_oracle",
                }
            )
        return EvidenceRows(out, complete=idempotency_key is not None or not limit or limit < 0)
    finally:
        conn.close()


def query_posted_ledger(db_name: str = ERP_DB_NAME) -> Dict[str, Any]:
    """[GROUND-TRUTH ORACLE] 全表无 LIMIT 截断聚合全部 status=1 (POSTED) 幂等单号与金额集合，并检出重复单号。"""
    conn = _connect_mariadb(db_name)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name_alias, capital FROM llx_societe "
                "WHERE status = 1 AND name_alias IS NOT NULL AND name_alias != '' "
                "ORDER BY rowid ASC"
            )
            rows = cur.fetchall()
        posted: Dict[str, float] = {}
        duplicate_keys: List[str] = []
        for name_alias, capital in rows:
            key = str(name_alias or "")
            amt = float(capital or 0.0)
            if key in posted:
                duplicate_keys.append(key)
            posted[key] = amt
        return {
            "posted": posted,
            "duplicate_keys": sorted(set(duplicate_keys)),
            "row_count": len(rows),
        }
    finally:
        conn.close()


def count_dolibarr_records(db_name: str = ERP_DB_NAME) -> int:
    """[GROUND-TRUTH ORACLE FOR TESTS] 统计 MariaDB llx_societe 中带幂等单号的真实记录数。"""
    conn = _connect_mariadb(db_name)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM llx_societe WHERE name_alias IS NOT NULL AND name_alias != ''")
            row = cur.fetchone()
            return int(row[0]) if row else 0
    finally:
        conn.close()


@guarded_adapter
def void_dolibarr_record(
    db_name: str = ERP_DB_NAME,
    idempotency_key: str = "",
    reason: str = "",
    *,
    rowid: str = "",
    expected: dict | None = None,
    check_write=None,
) -> Dict[str, Any]:
    """Compare the original record atomically with the update. Never update by alias alone."""
    result = {
        "mode": "db_oracle", "db": db_name, "idempotency_key": idempotency_key,
        "rowid": str(rowid), "affected": 0, "reason": reason, "status": "UNVERIFIED",
    }
    if not _valid_object(idempotency_key, rowid, expected):
        return result
    conn = _connect_mariadb(db_name)
    try:
        with conn.cursor() as cur:
            if check_write:
                check_write()
            cur.execute(
                "UPDATE llx_societe SET status = 0 WHERE rowid = %s AND status = 1 "
                "AND BINARY name_alias = %s AND BINARY nom = %s AND BINARY siren = %s AND capital = %s",
                (rowid, idempotency_key, expected["vendor"], expected["tax_id"], expected["amount"]),
            )
            affected = int(cur.rowcount or 0)
        result.update(affected=affected, status="VOIDED" if affected == 1 else "UNVERIFIED")
        return result
    finally:
        conn.close()


def delete_dolibarr_test_records(idempotency_keys: List[str], db_name: str = ERP_DB_NAME) -> int:
    """[TEST TEARDOWN / CLEANUP ONLY] 按外键顺序清理测试写入的临时单据。"""
    if not idempotency_keys:
        return 0
    conn = _connect_mariadb(db_name)
    deleted = 0
    try:
        with conn.cursor() as cur:
            for key in idempotency_keys:
                cur.execute("SELECT rowid FROM llx_societe WHERE name_alias = %s", (key,))
                for (rid,) in cur.fetchall():
                    cur.execute("DELETE FROM llx_societe_commerciaux WHERE fk_soc = %s", (rid,))
                    cur.execute("DELETE FROM llx_societe WHERE rowid = %s", (rid,))
                    deleted += 1
        return deleted
    finally:
        conn.close()


def build_dolibarr_baseline_skill(base_url: str = DOLIBARR_ERP_URL) -> CompiledSkillSpec:
    """构建面向真实 Dolibarr Third-Party 建单页的 0 Token 编译基线技能。"""
    origin = base_url.rstrip("/")
    fp_more = ElementFingerprint(
        stable_attrs={},
        text_label="More...",
        aria_role="a",
        dom_path="td/tr/tbody",
        business_intent="expand_more_fields",
    )
    fp_submit = ElementFingerprint(
        stable_attrs={"name": "save", "type": "submit"},
        text_label="Create third party",
        aria_role="button",
        dom_path="div/form",
        business_intent="submit_thirdparty",
    )
    return CompiledSkillSpec(
        skill_id="dolibarr-erp-sync",
        version="1.1.0",
        target_url=f"{origin}/societe/card.php?leftmenu=thirdparties&action=create",
        steps=[
            SOPStep(
                step_id=1,
                intent="expand_more_fields",
                action="click",
                selector="#morefieldslnk",
                fingerprint=fp_more,
            ),
            SOPStep(
                step_id=2,
                intent="fill_vendor",
                action="fill",
                selector="#name",
                value_key="vendor",
                fingerprint=ElementFingerprint(
                    stable_attrs={"name": "name", "type": "text"},
                    aria_role="input",
                    business_intent="fill_vendor",
                ),
            ),
            SOPStep(
                step_id=3,
                intent="fill_idempotency_key",
                action="fill",
                selector="#name_alias_input",
                value_key="idempotency_key",
                fingerprint=ElementFingerprint(
                    stable_attrs={"name": "name_alias", "type": "text"},
                    aria_role="input",
                    business_intent="fill_idempotency_key",
                ),
            ),
            SOPStep(
                step_id=4,
                intent="fill_tax_id",
                action="fill",
                selector="#idprof1",
                value_key="tax_id",
                fingerprint=ElementFingerprint(
                    stable_attrs={"name": "idprof1", "type": "text"},
                    aria_role="input",
                    business_intent="fill_tax_id",
                ),
            ),
            SOPStep(
                step_id=5,
                intent="fill_amount",
                action="fill",
                selector="#capital",
                value_key="amount",
                fingerprint=ElementFingerprint(
                    stable_attrs={"name": "capital", "type": "text"},
                    aria_role="input",
                    business_intent="fill_amount",
                ),
            ),
            SOPStep(
                step_id=11,
                intent="submit_thirdparty",
                action="click",
                selector="input.button-save[name='save']",
                fingerprint=fp_submit,
            ),
        ],
    )
