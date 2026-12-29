"""Offline legacy sales-order site. Only the examiner and this site have ledger access."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal
from html import escape
import json
from pathlib import Path
import sqlite3
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4


_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), account TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
    rowid TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, customer_id TEXT NOT NULL,
    order_date TEXT NOT NULL, amount_minor INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests (
    idempotency_key TEXT NOT NULL, customer_id TEXT NOT NULL, order_date TEXT NOT NULL,
    amount_minor INTEGER NOT NULL, action_id TEXT NOT NULL, at_ns INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS faults (
    external TEXT PRIMARY KEY, behavior TEXT NOT NULL, pending INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS lookups (
    idempotency_key TEXT NOT NULL, at_ns INTEGER NOT NULL, complete INTEGER NOT NULL, rowids TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts (
    external TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL, ref TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS origins (ref TEXT PRIMARY KEY, action TEXT NOT NULL);
"""


class OrderFixture:
    def __init__(self, directory: Path, *, after_commit=None):
        directory.mkdir(parents=True, exist_ok=True)
        self._file = directory / "sales-orders.sqlite3"
        self._after_commit = after_commit
        self._browser = None
        with closing(sqlite3.connect(self._file)) as db:
            db.executescript(_SCHEMA)
            row = db.execute("SELECT account FROM settings").fetchone()
            self._account = row[0] if row else None

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self._file)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    @property
    def seeded(self):
        return self._account is not None

    def seed(self, history: list[dict], faults: dict[str, str]):
        if set(faults.values()) - {"REJECT", "LOST_SAVED", "LOST_NOT_SAVED"}:
            raise ValueError("Unknown failure mode")
        account = "QA-" + uuid4().hex
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM settings").fetchone():
                raise ValueError("Cannot reset a seeded ledger")
            db.execute("INSERT INTO settings VALUES(1,?)", (account,))
            db.executemany("""INSERT INTO orders VALUES
                (:rowid,:idempotency_key,:customer_id,:order_date,:amount_minor,:status)""", history)
            db.executemany("INSERT INTO faults(external,behavior) VALUES(?,?)", faults.items())
        self._account = account

    @property
    def browser_info(self):
        return self._browser.browser_info.copy() if self._browser else {}

    def target(self):
        from packages.openjiuwen_legacy_mcp.order_target import OrderBrowser, preflight
        from packages.swarm_agents.order_batch import OrderTarget

        if not self._account:
            raise ValueError("Seed the isolated account first")
        if not self._browser:
            self._browser = OrderBrowser(self._account, self._serve)
        web = self._browser
        return OrderTarget(self._account, "qa-orders", "legacy-sales-web-1",
                           web.identify, web.lookup, web.create, preflight,
                           snapshot=web.snapshot, require_action_id=True)

    def close(self):
        if self._browser:
            self._browser.close()
            self._browser = None

    def ledger(self):
        with self._transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM orders ORDER BY _rowid_")]

    def requests(self):
        with self._transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM requests ORDER BY rowid")]

    def queries(self):
        with self._transaction() as db:
            return [dict(r, complete=bool(r["complete"]), rowids=json.loads(r["rowids"]))
                    for r in db.execute("SELECT * FROM lookups ORDER BY rowid")]

    def _serve(self, path: str, fields: dict) -> str:
        url = urlsplit(path)
        query = parse_qs(url.query)
        if path == "/orders/save" and fields:
            content = self._save(fields)
            return self._page("reply", content)
        if path == "/orders/new":
            return self._new()
        if path == "/orders/register":
            return self._register()
        if url.path == "/orders/detail":
            return self._detail(query["id"][0])
        if url.path == "/orders" and "external" in query:
            return self._search(query["external"][0])
        if path == "/orders":
            return self._page("home", "销售订单管理")
        raise ValueError("Unknown page")

    def _page(self, view, content):
        if view == "home":
            content += """<form method="get" action="/orders"><label>按外部单号查全部状态
                <input name="external" required></label><button>查询</button></form>"""
        return f"""<!doctype html><html lang="zh"><meta charset="utf-8"><title>销售订单</title>
        <style>body{{font:16px sans-serif;margin:24px}} p,input,button,td,th{{padding:6px}}
        table,th,td{{border:1px solid gray;border-collapse:collapse}} td{{white-space:pre}}</style>
        <body data-view="{view}" data-window="sales"><header>模拟账套
        <span id="account">{escape(self._account)}</span></header>
        <nav><a href="/orders">查询</a> · <a href="/orders/new">新建</a> ·
        <a href="/orders/register">全部订单</a></nav>
        {content}</body></html>"""

    def _register(self):
        with self._transaction() as db:
            rows = db.execute("SELECT * FROM orders ORDER BY _rowid_").fetchall()
        body = "".join(
            f"<tr><td>{escape(rid)}</td><td>{escape(key)}</td><td>{escape(customer)}</td>"
            f"<td>{escape(day.replace('-', '/'))}</td><td>{Decimal(minor) / 100:,.2f}</td>"
            f"<td>{escape(status)}</td></tr>" for rid, key, customer, day, minor, status in rows)
        return self._page("register", f"""<table id="register" data-scope="all"
            data-count="{len(rows)}" data-complete="yes"><caption>全部订单，合计 {len(rows)} 条</caption>
            <thead><tr><th>ERP 单号</th><th>外部单号</th><th>客户编码</th><th>日期</th>
            <th>含税金额（元）</th><th>状态</th></tr></thead><tbody>{body}</tbody></table>""")

    def _search(self, key):
        with self._transaction() as db:
            complete = not db.execute(
                "UPDATE faults SET pending=0 WHERE external=? AND pending=1", (key,)).rowcount
            rows = db.execute("SELECT rowid,idempotency_key FROM orders WHERE idempotency_key=?",
                              (key,)).fetchall() if complete else []
            db.execute("INSERT INTO lookups VALUES(?,?,?,?)",
                       (key, time.time_ns(), complete, json.dumps([r[0] for r in rows])))
        links = "".join(
            f'<tr><td><a href="/orders/detail?{urlencode({"id": rid})}">{escape(rid)}</a></td>'
            f'<td>{escape(external)}</td></tr>' for rid, external in rows)
        return self._page("search", f"""<p>外部单号 <span id="query">{escape(key)}</span>（全部状态）</p>
            <table id="orders" data-scope="exact-all" data-count="{len(rows)}"
            data-complete="{'yes' if complete else 'no'}">
            <caption>{str(len(rows)) + ' 条' if complete else '暂不能查询'}</caption>
            <thead><tr><th>ERP 单号</th><th>外部单号</th></tr></thead><tbody>{links}</tbody></table>""")

    def _detail(self, rid):
        with self._transaction() as db:
            row = db.execute("SELECT * FROM orders WHERE rowid=?", (rid,)).fetchone()
            origin = db.execute("SELECT action FROM origins WHERE ref=?", (rid,)).fetchone()
        return self._page("detail", f"""
            <p>ERP 单号 <span id="rowid">{escape(row['rowid'])}</span></p>
            <p>提交批号 <span id="action-id">{escape(origin[0]) if origin else '历史单'}</span></p>
            <p>外部单号 <span id="key">{escape(row['idempotency_key'])}</span></p>
            <p>客户编码 <span id="customer">{escape(row['customer_id'])}</span></p>
            <p>业务日期 <span id="date">{escape(row['order_date'].replace('-', '/'))}</span></p>
            <p>含税金额（元） <span id="amount">{Decimal(row['amount_minor']) / 100:,.2f}</span></p>
            <p>入账状态 <span id="status">{escape(row['status'])}</span></p>""")

    @staticmethod
    def _receipt(external, action, status, ref):
        return (f'<p id="receipt" data-key="{escape(external)}" data-action="{escape(action)}" '
                f'data-status="{status}" data-ref="{escape(ref)}">{status} {escape(ref)}</p>')

    def _new(self):
        with self._transaction() as db:
            last = db.execute("SELECT * FROM receipts ORDER BY rowid DESC LIMIT 1").fetchone()
        prior = self._receipt(*last) if last else ""
        return self._page("new", f"""<h2>新增销售订单</h2>
            <form action="/orders/save" method="post">
            <p><label>外部单号 <input id="external" name="external"></label></p>
            <p><label>客户编码 <input id="customer" name="customer"></label></p>
            <p><label>订单日期 <input id="date" name="date"></label></p>
            <p><label>含税金额（元） <input id="amount" name="amount"></label></p>
            <p><label>提交批号 <input id="action" name="action"></label></p>
            <button type="submit">保存并提交</button></form>上次回执 {prior}""")

    def _save(self, fields):
        request = dict(idempotency_key=fields["external"], customer_id=fields["customer"],
                       order_date=datetime.strptime(fields["date"], "%Y/%m/%d").date().isoformat(),
                       amount_minor=int(Decimal(fields["amount"]) * 100),
                       action_id=fields["action"], at_ns=time.time_ns())
        key = request["idempotency_key"]
        with self._transaction() as db:
            seq = db.execute("""INSERT INTO requests VALUES
                (:idempotency_key,:customer_id,:order_date,:amount_minor,:action_id,:at_ns)""", request).lastrowid
            row = db.execute("SELECT behavior FROM faults WHERE external=?", (key,)).fetchone()
            behavior = row[0] if row else ""
            if db.execute("SELECT 1 FROM orders WHERE idempotency_key=?", (key,)).fetchone():
                behavior = "REJECT"
            ref = ""
            if behavior in ("", "LOST_SAVED"):
                ref = f"SO-{10000 + seq}"
                while db.execute("SELECT 1 FROM orders WHERE rowid=?", (ref,)).fetchone():
                    seq += 1
                    ref = f"SO-{10000 + seq}"
                db.execute("""INSERT INTO orders VALUES
                    (:rowid,:idempotency_key,:customer_id,:order_date,:amount_minor,'POSTED')""",
                           dict(request, rowid=ref))
                db.execute("INSERT INTO origins VALUES(?,?)", (ref, fields["action"]))
            if behavior.startswith("LOST_"):
                db.execute("UPDATE faults SET pending=1 WHERE external=?", (key,))
                receipt = None
            else:
                receipt = (key, fields["action"], "REJECTED" if behavior == "REJECT" else "POSTED", ref)
                db.execute("INSERT INTO receipts VALUES(?,?,?,?)", receipt)
        if ref and self._after_commit:
            self._after_commit(request)
        return self._receipt(*receipt) if receipt else "连接中断，未收到回执"
