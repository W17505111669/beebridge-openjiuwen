"""第二真实异构老系统：企业报销与资金台账 Portal（SSR HTML + <form> POST + SQLite，无 JSON 写接口）。"""
from __future__ import annotations

import argparse
import hmac
import html
import math
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from packages.openjiuwen_legacy_mcp.logging_config import configure_logging

configure_logging()

DEFAULT_DB_PATH = Path(__file__).resolve().parent / ".runtime" / "expense_portal.db"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_MIGRATED_DBS: set[str] = set()


def get_db_path() -> Path:
    raw = (os.getenv("EXPENSE_DB_PATH") or "").strip()
    path = Path(raw) if raw else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _expected_credentials() -> tuple[str, str]:
    user = (os.getenv("EXPENSE_PORTAL_USER") or "finance_ops").strip()
    pwd = (os.getenv("EXPENSE_PORTAL_PASSWORD") or "ExpensePass2026!").strip()
    return user, pwd


def run_migrations(conn: sqlite3.Connection, migrations_dir: Optional[Path] = None) -> List[str]:
    """执行版本化 SQLite Schema 迁移并记录至 schema_migrations 校验表。"""
    mdir = migrations_dir or MIGRATIONS_DIR
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied_versions = {str(r[0]) for r in applied_rows}
    newly_applied: List[str] = []
    if mdir.exists():
        for sql_file in sorted(mdir.glob("*.sql")):
            ver = sql_file.name
            if ver in applied_versions:
                continue
            conn.executescript(sql_file.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (ver, datetime.now(timezone.utc).isoformat()),
            )
            newly_applied.append(ver)
    conn.commit()
    return newly_applied


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    eff_path = db_path or get_db_path()
    conn = sqlite3.connect(str(eff_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db_key = str(eff_path.resolve())
    if db_key not in _MIGRATED_DBS:
        run_migrations(conn)
        _MIGRATED_DBS.add(db_key)
    return conn


def query_expense_records(
    *,
    ticket_no: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """供外部 Independent Oracle（测试校验脚本）直接核验 SQLite 落库事实。"""
    conn = _connect(db_path)
    try:
        if ticket_no:
            cur = conn.execute(
                "SELECT id, ticket_no, vendor_name, expense_amount, cost_center, status, created_at "
                "FROM expense_tickets WHERE ticket_no = ? ORDER BY id DESC",
                (ticket_no,),
            )
        else:
            cur = conn.execute(
                "SELECT id, ticket_no, vendor_name, expense_amount, cost_center, status, created_at "
                "FROM expense_tickets ORDER BY id DESC LIMIT 100"
            )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def _render_layout(title: str, body_html: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>{html.escape(title)} - Legacy Expense Portal</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #f3f4f6; margin: 0; padding: 24px; color: #111827; }}
    .wrap {{ max-width: 820px; margin: 0 auto; background: #fff; border: 1px solid #d1d5db; border-radius: 8px; padding: 20px 24px; }}
    header {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #e5e7eb; padding-bottom: 12px; margin-bottom: 18px; }}
    nav a {{ margin-left: 14px; color: #2563eb; text-decoration: none; font-size: 14px; }}
    .field-row {{ margin-bottom: 14px; }}
    label {{ display: block; font-size: 13px; font-weight: 600; margin-bottom: 4px; color: #374151; }}
    input[type="text"], input[type="password"], input[type="number"] {{ width: 100%; box-sizing: border-box; padding: 8px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; }}
    .btn-primary {{ background: #1d4ed8; color: #fff; border: none; padding: 9px 18px; border-radius: 6px; cursor: pointer; font-size: 14px; font-weight: 600; }}
    .btn-danger {{ background: #dc2626; color: #fff; border: none; padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 13px; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 8px 10px; text-align: left; }}
    th {{ background: #f8fafc; }}
    .status-posted {{ color: #15803d; font-weight: 700; }}
    .status-voided {{ color: #b91c1c; font-weight: 700; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <strong>Legacy Expense &amp; Reimbursement Portal (v1998-SSR)</strong>
      <nav>
        <a href="/expense/submit.html">提交报销单</a>
        <a href="/expense/ledger.html">报销台账</a>
      </nav>
    </header>
    {body_html}
  </div>
</body>
</html>"""


def _is_authenticated(request: Request) -> Optional[str]:
    token = (request.cookies.get("exp_session") or "").strip()
    if not token:
        return None
    conn = _connect()
    try:
        row = conn.execute("SELECT username FROM expense_sessions WHERE token = ?", (token,)).fetchone()
        return str(row["username"]) if row else None
    finally:
        conn.close()


def create_expense_portal_app() -> FastAPI:
    app = FastAPI(title="Legacy Expense Portal (Heterogeneous SSR Target)")

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "system": "legacy_expense_portal"})

    @app.get("/", response_class=HTMLResponse)
    async def root(request: Request) -> RedirectResponse:
        if _is_authenticated(request):
            return RedirectResponse("/expense/submit.html", status_code=303)
        return RedirectResponse("/login", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(error: str = "") -> HTMLResponse:
        err_box = f"<p style='color:#dc2626;font-size:13px;'>{html.escape(error)}</p>" if error else ""
        body = f"""
        <h2>内部财务报销系统登录</h2>
        {err_box}
        <form id="expense-login-form" method="post" action="/login">
          <div class="field-row">
            <label for="username">登录账号</label>
            <input id="username" name="username" type="text" required />
          </div>
          <div class="field-row">
            <label for="password">登录密码</label>
            <input id="password" name="password" type="password" required />
          </div>
          <button type="submit" id="btn-login" class="btn-primary">登录系统</button>
        </form>
        """
        return HTMLResponse(_render_layout("登录", body))

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(
        username: str = Form(...),
        password: str = Form(...),
    ) -> Response:
        exp_user, exp_pwd = _expected_credentials()
        if not (hmac.compare_digest(username.strip(), exp_user) and hmac.compare_digest(password.strip(), exp_pwd)):
            return HTMLResponse(
                _render_layout("登录失败", "<p id='login-error' style='color:#dc2626;'>用户名或密码错误</p><a href='/login'>返回重试</a>"),
                status_code=401,
            )
        token = secrets.token_urlsafe(24)
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO expense_sessions (token, username, created_at) VALUES (?, ?, ?)",
                (token, exp_user, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
        finally:
            conn.close()
        resp = RedirectResponse("/expense/submit.html", status_code=303)
        resp.set_cookie("exp_session", token, httponly=True, samesite="lax")
        return resp

    @app.get("/expense/submit.html", response_class=HTMLResponse)
    async def submit_page(request: Request) -> Response:
        user = _is_authenticated(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        body = """
        <h2>新增企业报销凭单</h2>
        <form id="expense-form" name="expense_form" data-beebridge-form="expense" method="post" action="/expense/submit">
          <div class="field-row">
            <label for="ticket_no">报销单号</label>
            <input id="ticket_no" name="ticket_no" type="text" required />
          </div>
          <div class="field-row">
            <label for="vendor_name">收款供应商</label>
            <input id="vendor_name" name="vendor_name" type="text" required />
          </div>
          <div class="field-row">
            <label for="expense_amount">报销金额</label>
            <input id="expense_amount" name="expense_amount" type="text" required />
          </div>
          <div class="field-row">
            <label for="cost_center">成本中心</label>
            <input id="cost_center" name="cost_center" type="text" required />
          </div>
          <button type="submit" id="btn-submit-expense" class="btn-primary">提交报销单</button>
        </form>
        """
        return HTMLResponse(_render_layout("提交报销单", body))

    @app.post("/expense/submit", response_class=HTMLResponse)
    async def submit_post(
        request: Request,
        ticket_no: str = Form(...),
        vendor_name: str = Form(...),
        expense_amount: str = Form(...),
        cost_center: str = Form(...),
    ) -> Response:
        if not _is_authenticated(request):
            return RedirectResponse("/login", status_code=303)
        clean_ticket = ticket_no.strip()
        clean_vendor = vendor_name.strip()
        clean_cc = cost_center.strip()
        if not clean_ticket or len(clean_ticket) > 64 or not clean_vendor or len(clean_vendor) > 120 or not clean_cc:
            return HTMLResponse(
                _render_layout(
                    "提交校验失败",
                    '<div class="alert-error">参数校验失败：报销单号、供应商与成本中心均不能为空且不得超长。</div>',
                ),
                status_code=422,
            )
        try:
            amt = round(float(expense_amount.strip().replace(",", "")), 2)
        except ValueError:
            return HTMLResponse(
                _render_layout(
                    "提交校验失败",
                    '<div class="alert-error">参数校验失败：报销金额必须为合法数字。</div>',
                ),
                status_code=422,
            )
        if not math.isfinite(amt) or amt <= 0 or amt > 1_000_000_000:
            return HTMLResponse(
                _render_layout(
                    "提交校验失败",
                    '<div class="alert-error">参数校验失败：报销金额必须大于 0 且不超过 1,000,000,000。</div>',
                ),
                status_code=422,
            )
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO expense_tickets (ticket_no, vendor_name, expense_amount, cost_center, status, created_at) "
                "VALUES (?, ?, ?, ?, 'POSTED', ?)",
                (
                    ticket_no.strip(),
                    vendor_name.strip(),
                    amt,
                    cost_center.strip(),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()
            row_id = cur.lastrowid
        except sqlite3.IntegrityError:
            row = conn.execute(
                "SELECT id,vendor_name,expense_amount,cost_center,status FROM expense_tickets WHERE ticket_no = ?",
                (clean_ticket,),
            ).fetchone()
            if row is None:
                raise
            if (row["vendor_name"].strip(), row["expense_amount"], row["cost_center"].strip(), row["status"]) != (
                clean_vendor, amt, clean_cc, "POSTED"
            ):
                return HTMLResponse(
                    _render_layout("报销单冲突", '<div class="alert-error">报销单号与已有记录冲突，请核对原单。</div>'),
                    status_code=409,
                )
            row_id = int(row["id"])
        finally:
            conn.close()
        return RedirectResponse(f"/expense/detail.html?id={row_id}", status_code=303)

    @app.get("/expense/detail.html", response_class=HTMLResponse)
    async def detail_page(
        request: Request,
        id: Optional[int] = Query(default=None),
        ticket_no: Optional[str] = Query(default=None),
    ) -> Response:
        if not _is_authenticated(request):
            return RedirectResponse("/login", status_code=303)
        conn = _connect()
        try:
            if id is not None:
                row = conn.execute("SELECT * FROM expense_tickets WHERE id = ?", (id,)).fetchone()
            elif ticket_no:
                row = conn.execute("SELECT * FROM expense_tickets WHERE ticket_no = ?", (ticket_no.strip(),)).fetchone()
            else:
                row = None
        finally:
            conn.close()
        if not row:
            return HTMLResponse(_render_layout("未找到报销单", "<p>未找到对应报销凭单</p>"), status_code=404)
        st = str(row["status"])
        st_cls = "status-posted" if st == "POSTED" else "status-voided"
        void_form = (
            f"""
            <form id="void-expense-form" method="post" action="/expense/void" style="margin-top:16px;">
              <input type="hidden" name="id" value="{int(row['id'])}" />
              <button type="submit" id="btn-void-expense" class="btn-danger">作废报销单</button>
            </form>
            """
            if st == "POSTED"
            else "<p style='margin-top:14px;color:#b91c1c;'>该报销单已作废（VOIDED）</p>"
        )
        body = f"""
        <div id="expense-receipt" data-ticket-no="{html.escape(str(row['ticket_no']))}" data-status="{html.escape(st)}">
          <h2>报销单详情 #{int(row['id'])}</h2>
          <table>
            <tr><th>报销单号</th><td id="detail-ticket-no">{html.escape(str(row['ticket_no']))}</td></tr>
            <tr><th>收款供应商</th><td id="detail-vendor-name">{html.escape(str(row['vendor_name']))}</td></tr>
            <tr><th>报销金额</th><td id="detail-expense-amount">{float(row['expense_amount']):.2f}</td></tr>
            <tr><th>成本中心</th><td id="detail-cost-center">{html.escape(str(row['cost_center']))}</td></tr>
            <tr><th>状态</th><td id="detail-status" class="{st_cls}">{html.escape(st)}</td></tr>
          </table>
          {void_form}
        </div>
        """
        return HTMLResponse(_render_layout("报销单详情", body))

    @app.post("/expense/void", response_class=RedirectResponse)
    async def void_post(request: Request, id: int = Form(...)) -> RedirectResponse:
        if not _is_authenticated(request):
            return RedirectResponse("/login", status_code=303)
        conn = _connect()
        try:
            conn.execute("UPDATE expense_tickets SET status = 'VOIDED' WHERE id = ?", (id,))
            conn.commit()
        finally:
            conn.close()
        return RedirectResponse(f"/expense/detail.html?id={id}", status_code=303)

    @app.get("/expense/ledger.html", response_class=HTMLResponse)
    async def ledger_page(request: Request, q: str = Query(default="")) -> Response:
        if not _is_authenticated(request):
            return RedirectResponse("/login", status_code=303)
        conn = _connect()
        try:
            if q.strip():
                rows = conn.execute(
                    "SELECT * FROM expense_tickets WHERE ticket_no LIKE ? ORDER BY id DESC LIMIT 100",
                    (f"%{q.strip()}%",),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM expense_tickets ORDER BY id DESC LIMIT 100").fetchall()
        finally:
            conn.close()
        trs = []
        for r in rows:
            st = str(r["status"])
            st_cls = "status-posted" if st == "POSTED" else "status-voided"
            trs.append(
                f"<tr>"
                f"<td>{int(r['id'])}</td>"
                f"<td>{html.escape(str(r['ticket_no']))}</td>"
                f"<td>{html.escape(str(r['vendor_name']))}</td>"
                f"<td>{float(r['expense_amount']):.2f}</td>"
                f"<td>{html.escape(str(r['cost_center']))}</td>"
                f"<td class='{st_cls}'>{html.escape(st)}</td>"
                f"<td><a href='/expense/detail.html?id={int(r['id'])}'>查看</a></td>"
                f"</tr>"
            )
        rows_html = "".join(trs) or "<tr><td colspan='7'>暂无报销记录</td></tr>"
        body = f"""
        <h2>报销台账列表</h2>
        <form method="get" action="/expense/ledger.html" style="display:flex;gap:8px;margin-bottom:12px;">
          <input name="q" type="text" placeholder="按报销单号检索..." value="{html.escape(q)}" />
          <button type="submit" class="btn-primary">查询</button>
        </form>
        <table id="expense-ledger-table">
          <thead>
            <tr><th>ID</th><th>报销单号</th><th>收款供应商</th><th>报销金额</th><th>成本中心</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>{rows_html}</tbody>
        </table>
        """
        return HTMLResponse(_render_layout("报销台账", body))

    return app


app = create_expense_portal_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="Legacy Expense Portal (SSR HTML Target)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8104)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
