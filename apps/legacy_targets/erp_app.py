"""真实双老系统靶场：若依风格无接口 ERP（8101）+ 财务对账系统（8102）。

具备真实 Cookie Session 认证、SQLite 持久化、凭证录入表单、列表回查页与作废冲销端点，
支持在零外部依赖环境下本地启动，也可无缝替换为 Docker 版若依 RuoYi。
"""
from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Cookie, FastAPI, Form, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse

DB_PATH = Path(__file__).resolve().parent / "legacy_targets.db"


def _init_db(db_path: Path = DB_PATH) -> None:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS erp_vouchers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotency_key TEXT UNIQUE NOT NULL,
            vendor TEXT NOT NULL,
            amount REAL NOT NULL,
            tax_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'POSTED'
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS finance_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotency_key TEXT UNIQUE NOT NULL,
            amount REAL NOT NULL,
            tax_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'RECONCILED'
        )
        """
    )
    conn.commit()
    conn.close()


_init_db()
SESSIONS: Dict[str, str] = {"dev-session-token": "erp_operator"}

erp_app = FastAPI(title="Legacy RuoYi-Style ERP Target", version="1.0.0")
finance_app = FastAPI(title="Legacy Finance Ledger Target", version="1.0.0")


@erp_app.get("/health")
def erp_health() -> Dict[str, str]:
    return {"status": "HEALTHY", "service": "target-erp"}


@erp_app.post("/login")
def erp_login(response: Response, username: str = Form(...), password: str = Form(...)) -> Dict[str, str]:
    if username == "erp_operator" and password == "BeeBridge#2026!":
        token = secrets.token_hex(12)
        SESSIONS[token] = username
        response.set_cookie("LEGACY_SID", token, httponly=True)
        return {"status": "ok", "user": username}
    raise HTTPException(status_code=401, detail="Invalid credentials")


@erp_app.get("/voucher/new", response_class=HTMLResponse)
def erp_voucher_form() -> str:
    return """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><title>若依老 ERP · 记账凭证录入</title></head>
<body>
  <h1>记账凭证录入</h1>
  <form id="voucher-form" action="/voucher/submit" method="post">
    <label for="voucher-no">凭证编号</label>
    <input id="voucher-no" name="idempotency_key" type="text" aria-label="凭证编号" />
    <label for="vendor-name">往来单位</label>
    <input id="vendor-name" name="vendor" type="text" aria-label="往来单位" />
    <label for="amount-input">借方金额</label>
    <input id="amount-input" name="amount" type="number" step="0.01" aria-label="借方金额" />
    <label for="tax-input">税号</label>
    <input id="tax-input" name="tax_id" type="text" aria-label="税号" />
    <label for="op-secret">操作员口令</label>
    <input id="op-secret" name="operator_secret" type="password" aria-label="操作员口令" />
    <button id="btn-submit-voucher" name="saveSubmit" type="submit" role="button">提交财务凭证</button>
  </form>
</body>
</html>"""


@erp_app.post("/voucher/submit")
def erp_submit_voucher(
    idempotency_key: str = Form(...),
    vendor: str = Form(...),
    amount: float = Form(...),
    tax_id: str = Form(...),
    operator_secret: str = Form(""),
    legacy_sid: Optional[str] = Cookie(default=None, alias="LEGACY_SID"),
) -> JSONResponse:
    if legacy_sid and legacy_sid not in SESSIONS:
        raise HTTPException(status_code=401, detail="Session expired")
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO erp_vouchers (idempotency_key, vendor, amount, tax_id, status) VALUES (?, ?, ?, ?, 'POSTED')",
            (idempotency_key, vendor, float(amount), tax_id),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return JSONResponse({"status": "DUPLICATE_IGNORED", "idempotency_key": idempotency_key}, status_code=200)
    conn.close()
    return JSONResponse({"status": "POSTED", "idempotency_key": idempotency_key, "amount": float(amount)})


@erp_app.post("/voucher/void")
def erp_void_voucher(idempotency_key: str = Form(...), reason: str = Form("Saga rollback")) -> Dict[str, Any]:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "UPDATE erp_vouchers SET status = 'VOIDED' WHERE idempotency_key = ?",
        (idempotency_key,),
    )
    updated = cur.rowcount
    conn.commit()
    conn.close()
    return {"status": "VOIDED" if updated else "NOT_FOUND", "idempotency_key": idempotency_key, "reason": reason}


@erp_app.get("/voucher/list")
def erp_voucher_list() -> Dict[str, List[Dict[str, Any]]]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT idempotency_key, vendor, amount, tax_id, status FROM erp_vouchers ORDER BY id DESC").fetchall()]
    conn.close()
    return {"items": rows}


@finance_app.get("/health")
def finance_health() -> Dict[str, str]:
    return {"status": "HEALTHY", "service": "target-finance"}


@finance_app.post("/ledger/post")
def finance_post_ledger(
    idempotency_key: str = Form(...),
    amount: float = Form(...),
    tax_id: str = Form(...),
) -> Dict[str, Any]:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT OR REPLACE INTO finance_ledger (idempotency_key, amount, tax_id, status) VALUES (?, ?, ?, 'RECONCILED')",
        (idempotency_key, float(amount), tax_id),
    )
    conn.commit()
    conn.close()
    return {"status": "RECONCILED", "idempotency_key": idempotency_key, "amount": float(amount)}


@finance_app.get("/ledger/list")
def finance_ledger_list() -> Dict[str, List[Dict[str, Any]]]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT idempotency_key, amount, tax_id, status FROM finance_ledger ORDER BY id DESC").fetchall()]
    conn.close()
    return {"items": rows}
