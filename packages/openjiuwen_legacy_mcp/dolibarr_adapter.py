"""真实开源企业级老系统 Dolibarr ERP & Treasury（PHP + MariaDB）适配器、UI-Only 核对/作废原语与评测真值裁判（Oracle）。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx
import pymysql

from packages.openjiuwen_legacy_mcp.config import get_settings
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
    if txt.startswith("POSTED:") and "socid=" in txt:
        return txt.split("POSTED:", 1)[1].strip()
    return ""


def _parse_amount_text(raw: str) -> float:
    cleaned = str(raw or "").replace("\xa0", " ").replace(" ", "").replace(",", "")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", cleaned)
    return float(m.group(0)) if m else 0.0


async def parse_dolibarr_card_from_page(page: Any, expected_key: str = "") -> Dict[str, Any]:
    """[UI-ONLY 生产对账原语] 直接从 Dolibarr /societe/card.php 页面 DOM 解析主数据与状态（0 SQL）。"""
    parsed = urlsplit(page.url or "")
    qs = parse_qs(parsed.query)
    rowid = int(qs["socid"][0]) if "socid" in qs and qs["socid"][0].isdigit() else 0

    raw_data = await page.evaluate(
        """() => {
            const aliasEl = document.querySelector('.banner-object-name-alias, .refidno.opacitymedium');
            const alias = aliasEl ? aliasEl.textContent.trim() : '';

            let vendor = '';
            const refidEl = document.querySelector('.arearef .refid');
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

            const statusBadge = document.querySelector('.statusref .badge-status, .statusref span');
            const statusClass = statusBadge ? (statusBadge.className || '') : '';
            const statusText = statusBadge ? statusBadge.textContent.trim() : '';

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

    cls = str(raw_data.get("statusClass", "")).lower()
    stxt = str(raw_data.get("statusText", "")).lower()
    if "badge-status6" in cls or "badge-status5" in cls or "ceased" in stxt or "closed" in stxt or "停" in stxt:
        status = "VOIDED"
    elif "badge-status4" in cls or "open" in stxt or "in activity" in stxt or "活跃" in stxt or "活动" in stxt:
        status = "POSTED"
    else:
        status = "POSTED"

    return {
        "rowid": rowid,
        "card_url": page.url,
        "idempotency_key": str(raw_data.get("alias") or expected_key or "").strip(),
        "vendor": str(raw_data.get("vendor") or "").strip(),
        "amount": _parse_amount_text(str(raw_data.get("capitalText") or "")),
        "tax_id": str(raw_data.get("profId1Text") or "").strip(),
        "status": status,
        "source": "ui_playwright",
    }


async def _find_card_urls_via_list_page(page: Any, base_url: str, idempotency_key: str) -> List[str]:
    origin = base_url.rstrip("/")
    search_url = f"{origin}/societe/list.php?search_nom={quote(idempotency_key)}&search_status=-1"
    await page.goto(search_url, wait_until="domcontentloaded")
    hrefs = await page.evaluate(
        """() => {
            const urls = [];
            const seen = new Set();
            for (const a of document.querySelectorAll('table.liste a[href*="card.php?socid="], div.div-table-responsive a[href*="card.php?socid="]')) {
                const href = a.getAttribute('href') || '';
                const m = href.match(/socid=\\d+/);
                if (m && !seen.has(m[0])) {
                    seen.add(m[0]);
                    urls.push(a.href);
                }
            }
            return urls.slice(0, 5);
        }"""
    )
    return [str(u) for u in (hrefs or [])]


async def query_dolibarr_records_via_ui(
    base_url: str,
    idempotency_key: str,
    *,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    headless: bool = True,
    card_url: str = "",
) -> List[Dict[str, Any]]:
    """[UI-ONLY 生产对账] 经 Playwright 只读访问 Dolibarr 列表/详情页反查已入账单据（严禁直连 MariaDB）。"""
    from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager

    records: List[Dict[str, Any]] = []
    async with BrowserSessionManager(
        headless=headless,
        dolibarr_login={"base_url": base_url, "vault": vault, "secret_handle": secret_handle},
    ) as page:
        urls = [card_url] if (card_url and "socid=" in card_url) else await _find_card_urls_via_list_page(page, base_url, idempotency_key)
        for u in urls:
            target = u if u.startswith("http") else urljoin(base_url.rstrip("/") + "/", u)
            await page.goto(target, wait_until="domcontentloaded")
            if "socid=" not in (page.url or ""):
                continue
            row = await parse_dolibarr_card_from_page(page, expected_key=idempotency_key)
            if not idempotency_key or row["idempotency_key"] == idempotency_key or row["rowid"] > 0:
                records.append(row)
    return records


async def void_dolibarr_record_via_ui(
    base_url: str,
    idempotency_key: str,
    *,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    reason: str = "",
    headless: bool = True,
    card_url: str = "",
) -> Dict[str, Any]:
    """[UI-ONLY Saga 逆向补偿] 通过 Dolibarr 编辑页面 UI 将 Status 置为 0 (ActivityCeased/Closed) 并点击 Save。"""
    from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager

    affected = 0
    async with BrowserSessionManager(
        headless=headless,
        dolibarr_login={"base_url": base_url, "vault": vault, "secret_handle": secret_handle},
    ) as page:
        urls = [card_url] if (card_url and "socid=" in card_url) else await _find_card_urls_via_list_page(page, base_url, idempotency_key)
        for u in urls:
            target = u if u.startswith("http") else urljoin(base_url.rstrip("/") + "/", u)
            await page.goto(target, wait_until="domcontentloaded")
            parsed_before = await parse_dolibarr_card_from_page(page, expected_key=idempotency_key)
            if parsed_before["idempotency_key"] and idempotency_key and parsed_before["idempotency_key"] != idempotency_key:
                continue
            edit_loc = page.locator('a.butAction[href*="&action=edit"], a.butAction[href*="?action=edit"]').first
            if await edit_loc.count() == 0:
                continue
            await edit_loc.click()
            await page.wait_for_load_state("domcontentloaded")

            status_sel = page.locator('select[name="status"]').first
            await status_sel.wait_for(state="attached", timeout=5000)
            await page.evaluate(
                """() => {
                    const s = document.querySelector('select[name="status"]');
                    if (s) {
                        s.value = '0';
                        s.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }"""
            )
            save_btn = page.locator('form[name="formsoc"] input[name="save"], input.button-save[name="save"], input[name="save"]').first
            await save_btn.click()
            await page.wait_for_load_state("domcontentloaded")
            parsed_after = await parse_dolibarr_card_from_page(page, expected_key=idempotency_key)
            if parsed_after["status"] == "VOIDED":
                affected += 1

    return {
        "status": "VOIDED",
        "mode": "ui_playwright",
        "base_url": base_url,
        "idempotency_key": idempotency_key,
        "affected": affected,
        "reason": reason,
    }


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
                    "amount": float(capital or 0.0),
                    "tax_id": str(siren or ""),
                    "status": "POSTED" if int(status or 0) == 1 else "VOIDED",
                    "source": "db_oracle",
                }
            )
        return out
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


def void_dolibarr_record(
    db_name: str = ERP_DB_NAME,
    idempotency_key: str = "",
    reason: str = "",
) -> Dict[str, Any]:
    """[GROUND-TRUTH ORACLE / DB_ORACLE_MODE ONLY] 直接在 MariaDB llx_societe 将对应单据置为 status=0。"""
    conn = _connect_mariadb(db_name)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE llx_societe SET status = 0 WHERE name_alias = %s",
                (idempotency_key,),
            )
            affected = int(cur.rowcount or 0)
        return {
            "status": "VOIDED",
            "mode": "db_oracle",
            "db": db_name,
            "idempotency_key": idempotency_key,
            "affected": affected,
            "reason": reason,
        }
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
