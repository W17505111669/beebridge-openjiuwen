"""Durable progress for a fill-only action in the existing B registration.

Field data and screen images never enter the log. A human disposition holds
the same business key permanently. Only confirmed manual dispositions stop
blocking unrelated orders. No observation can mark an action VERIFIED.
"""
from __future__ import annotations

import json
import time

from . import intent, operation_store as store

KIND = "desktop-field-handoff-v1"
CLOSED = {"MANUAL_SAVED", "MANUAL_DISCARDED", "NOT_SENT"}
_MESSAGES = {
    "NOT_SENT": "已确认未派发录入操作。原单号保留登记，请核对目标。",
    "SENDING": "上次录入可能中断，请保留原窗口，只读核对。",
    "INPUT_UNVERIFIED": "部分字段可能已改变。请保留原窗口，只读核对，禁止重复操作。",
    "HANDOFF": "已逐项回读，尚未由系统提交。请在原窗口人工核对，再查验结果。",
    "MANUAL_SAVED": "独立记录与本单一致，已人工保存，不计入自动新增。",
    "MANUAL_DISCARDED": "已核对人工放弃记录和空白草稿，原单号仍受保护。",
}


def view(record):
    status = record["status"]
    return dict(record["public"], status=status, message=_MESSAGES[status],
                fields=[dict(item) for item in record["fields"]])


def persist(db, record, status):
    action_id = record["public"]["action_id"]
    new_phase = ("HOLD" if status in CLOSED else
                 "UNVERIFIED" if status in {"HANDOFF", "INPUT_UNVERIFIED"} else None)
    with store.transaction(db) as con:
        row = con.execute("SELECT * FROM operations WHERE action_id=?", (action_id,)).fetchone()
        if not row or row["digest"] != record["digest"] or row["k"] != store._key(tuple(record["identity"])):
            raise store.StoreUnavailable("Lost operation")
        old = json.loads(row["result"])
        if old and (old.get("kind") != KIND or old.get("trace") != record["trace"]):
            raise store.StoreUnavailable("Stale handoff")
        if status in CLOSED:
            if row["state"] not in {"UNVERIFIED","SENDING"} or not old or not record.get("proof"):
                raise store.StoreUnavailable("No pending handoff")
        elif row["state"] not in {"RESERVED","AUTHORIZED","SENDING"}:
            raise store.StoreUnavailable("No current action")
        event = {"time": time.time_ns(), "status": status, "states": [f["state"] for f in record["fields"]]}
        updated = dict(record, status=status, kind=KIND, trace=[*record["trace"], event])
        store._one(con.execute("UPDATE operations SET result=?,state=? WHERE k=? AND action_id=?",
                               (store._json(updated),new_phase or row["state"],row["k"],action_id)))
        store._event(con, row["k"], intent.digest(updated))
    record.update(updated)


def records(db, action_id=None):
    with store.transaction(db) as con:
        sql = "SELECT result FROM operations WHERE k LIKE ? AND result LIKE ?"
        params = ['["local","desktop:%', '%"kind":"' + KIND + '"%']
        if action_id is not None:
            sql += " AND action_id=?"
            params.append(action_id)
        results = [json.loads(row[0]) for row in con.execute(sql + " ORDER BY rowid DESC",params)]
    return [item for item in results if item.get("kind") == KIND]
