"""Local desktop Excel jobs. Only allow one row in flight; a preview never reserves a number."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager, closing
from uuid import uuid4
from collections import Counter


class Conflict(ValueError):
    pass


def encode(x):
    return json.dumps(x, ensure_ascii=False, separators=(",",":"), allow_nan=False)


def unpack(row):
    return {**json.loads(row["data"]), "state":row["state"]}


class Queue:
    def __init__(self, directory):
        self.path=directory/"desktop_batches.sqlite3"
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY,state TEXT NOT NULL,revision INTEGER NOT NULL,
                    created REAL NOT NULL,profile TEXT NOT NULL,meta TEXT NOT NULL,phase_start INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS items(
                    job TEXT NOT NULL,source INTEGER NOT NULL,state TEXT NOT NULL,data TEXT NOT NULL,
                    PRIMARY KEY(job,source));
                CREATE TABLE IF NOT EXISTS claims(
                    profile TEXT NOT NULL,ref TEXT NOT NULL,signature TEXT NOT NULL,job TEXT NOT NULL,
                    source INTEGER NOT NULL,PRIMARY KEY(profile,ref));
                CREATE INDEX IF NOT EXISTS items_progress ON items(job,state,source);
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path,timeout=5)) as db, db:
            db.row_factory=sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _header(db,bid):
        head=db.execute("SELECT * FROM jobs WHERE id=?",(bid,)).fetchone()
        if not head:
            raise KeyError(bid)
        return head

    @staticmethod
    def _set(db,bid,state):
        db.execute("""UPDATE jobs SET state=?,revision=revision+1,
                   phase_start=CASE WHEN state=? THEN phase_start ELSE revision+1 END WHERE id=?""",(state,state,bid))

    @staticmethod
    def _save(db,bid,r):
        db.execute("INSERT OR REPLACE INTO items VALUES(?,?,?,?)",(bid,r["row"],r["state"],encode(r)))

    @staticmethod
    def _prior(db,profile,r):
        prior=db.execute("""SELECT c.signature,i.state,i.data FROM claims c
            JOIN items i ON i.job=c.job AND i.source=c.source
            WHERE c.profile=? AND c.ref=?""",(profile,r["ref"])).fetchone()
        if not prior:
            return False
        old=unpack(prior)
        if prior["signature"]!=r["signature"]:
            r.update(state="CONFLICT",note="历史同号内容不同，已拦截")
        elif old["state"] in {"SAVED","RECEIPT","FILLED"}:
            r.update(state="REUSED",note="相同内容已处理，不重复执行",run=old.get("run",""),audit=old.get("audit",""))
        else:
            r.update(state="HELD",note="单号已被占用、驳回或待核实，请查看原批次")
        return True

    def create(self,meta,rows,existing=()):
        bid=uuid4().hex
        key=meta["profile"].casefold()
        with self.transaction() as db:
            # Discard abandoned previews only. Never expire a dispatch or its source evidence.
            db.execute("DELETE FROM items WHERE job IN (SELECT id FROM jobs WHERE state='PREVIEW' AND created<?)",
                       (time.time()-86400,))
            db.execute("DELETE FROM jobs WHERE state='PREVIEW' AND created<?",(time.time()-86400,))
            db.execute("INSERT INTO jobs VALUES(?,'PREVIEW',1,?,?,?,1)",(bid,time.time(),key,encode(meta)))
            for r in rows:
                if r["state"] in {"READY","HIGH"}:
                    if not self._prior(db,key,r) and r["ref"] in existing:
                        r.update(state="HELD",note="该单号已有桌面任务，核对历史后处理，不重投")
                self._save(db,bid,r)
        return self.get(bid)

    def recent(self):
        """Dashboard projection. Do not return the worksheet payload or window binding."""
        with closing(sqlite3.connect(self.path,timeout=5)) as db:
            db.row_factory=sqlite3.Row
            db.execute("BEGIN")
            # A paused batch still needs attention, even with many newer completed batches.
            jobs=db.execute("""SELECT * FROM jobs WHERE state!='PREVIEW' ORDER BY
                (state IN ('RUNNING','PAUSING','CANCELLING','WAITING','HANDOFF')) DESC,
                (state='PAUSED') DESC, created DESC LIMIT 40""").fetchall()
            items=[]
            for job in jobs:
                meta=json.loads(job["meta"])
                bid=job["id"]
                counts=dict(db.execute("SELECT state,count(*) FROM items WHERE job=? GROUP BY state",(bid,)))
                row=db.execute("""SELECT data FROM items WHERE job=? AND state IN ('PENDING','RUNNING')
                                   ORDER BY source LIMIT 1""",(bid,)).fetchone()
                info=json.loads(row[0]) if row else {}
                items.append(dict(id=bid,state=job["state"],created=job["created"],revision=job["revision"],
                                  name=meta["name"],profile=meta["profile"],filename=meta.get("filename",""),
                                  worksheet=meta.get("worksheet",""),mode=meta["mode"],counts=counts,
                                  interrupt=info.get("interrupt",""),source_row=info.get("row")))
            return items

    def search(self,query):
        """Look up a literal business reference. A draft is not an execution record."""
        term=query.strip()
        if not term or len(term)>160:
            return []
        with closing(sqlite3.connect(self.path,timeout=5)) as db:
            return [dict(id=bid,row=n,ref=ref,state=state,name=name,filename=filename or "")
                    for bid,n,ref,state,name,filename in db.execute("""
                    SELECT j.id,i.source,json_extract(i.data,'$.ref'),i.state,
                           json_extract(j.meta,'$.name'),json_extract(j.meta,'$.filename')
                    FROM jobs j JOIN items i ON j.id=i.job
                    WHERE j.state!='PREVIEW' AND instr(lower(json_extract(i.data,'$.ref')),lower(?))>0
                    ORDER BY lower(json_extract(i.data,'$.ref'))=lower(?) DESC,j.created DESC,i.source LIMIT 24
                    """,(term,term))]

    def get(self,bid):
        with self.transaction() as db:
            h=self._header(db,bid)
            records=[unpack(row) for row in db.execute("SELECT * FROM items WHERE job=? ORDER BY source",(bid,))]
            return dict(**json.loads(h["meta"]),id=bid,revision=h["revision"],state=h["state"],
                        created=h["created"],rows=records,counts=dict(Counter(r["state"] for r in records)))

    def control(self,bid,revision,command):
        with self.transaction() as db:
            h=self._header(db,bid)
            state=h["state"]
            same_phase=h["phase_start"]<=revision<=h["revision"]
            if h["revision"]!=revision and not (same_phase and command in ("pause","cancel")):
                raise Conflict("批次进度已变化，请刷新后核对。")
            if command in ("start","resume","next"):
                if state!={"start":"PREVIEW","resume":"PAUSED","next":"HANDOFF"}[command]:
                    raise Conflict("当前批次状态不能执行此操作。")
                if command=="start" and time.time()-h["created"]>1800:
                    raise Conflict("预检已超过 30 分钟，请重新核对原表和窗口。")
                if db.execute("SELECT 1 FROM jobs WHERE state IN ('RUNNING','PAUSING','CANCELLING','WAITING','HANDOFF') AND id!=?",(bid,)).fetchone():
                    raise Conflict("有其他桌面批次正在运行或等待处理，请先打开该批次。")
                if not db.execute("SELECT 1 FROM items WHERE job=? AND state IN ('READY','HIGH')",(bid,)).fetchone():
                    raise Conflict("没有可执行行，请核对重复、冲突和无效行。")
                self._set(db,bid,"RUNNING")
            elif command=="pause" and state=="RUNNING":
                self._set(db,bid,"PAUSING")
            elif command=="cancel" and state in {"RUNNING","PAUSED","HANDOFF","PAUSING","STOPPED"}:
                self._cancel(db,bid)
            else:
                raise Conflict("状态已变化。待审批的原单须先在审批中心作出决定。")

    def _cancel(self,db,bid):
        for row in db.execute("SELECT * FROM items WHERE job=? AND state IN ('READY','HIGH')",(bid,)).fetchall():
            self._save(db,bid,{**unpack(row),"state":"CANCELLED","note":"未派发，已取消"})
        running=db.execute("SELECT 1 FROM items WHERE job=? AND state='RUNNING'",(bid,)).fetchone()
        self._set(db,bid,"CANCELLING" if running else "CANCELLED")

    def take(self,bid):
        with self.transaction() as db:
            h=self._header(db,bid)
            if h["state"]=="PAUSING":
                self._set(db,bid,"PAUSED")
                return None
            if h["state"]!="RUNNING":
                return None
            if db.execute("SELECT 1 FROM items WHERE job=? AND state='RUNNING'",(bid,)).fetchone():
                raise Conflict("该批次仍有正在执行的行。")
            for rr in db.execute("SELECT * FROM items WHERE job=? AND state IN ('READY','HIGH') ORDER BY source",(bid,)).fetchall():
                row=unpack(rr)
                if self._prior(db,h["profile"],row):
                    self._save(db,bid,row)
                    continue
                db.execute("INSERT INTO claims VALUES(?,?,?,?,?)",
                           (h["profile"],row["ref"],row["signature"],bid,row["row"]))
                last=db.execute("""SELECT * FROM items WHERE job=? AND state IN ('RECEIPT','SAVED')
                                ORDER BY source DESC LIMIT 1""",(bid,)).fetchone()
                row["previous"]=unpack(last)["ref"] if last else ""
                row["approval"]=row["note"] if row["state"]=="HIGH" else ""
                row.update(state="RUNNING",note="正在核对窗口和字段")
                self._save(db,bid,row)
                self._set(db,bid,"RUNNING")
                return row
            self._set(db,bid,"COMPLETED")
            return None

    def complete(self,bid,number,result,note,*,approved=False,**facts):
        with self.transaction() as db:
            h=self._header(db,bid)
            row=unpack(db.execute("SELECT * FROM items WHERE job=? AND source=?",(bid,number)).fetchone())
            if row["state"]!=("PENDING" if approved else "RUNNING"):
                return
            row.update(state=result,note=note,**facts)
            self._save(db,bid,row)
            if result=="BLOCKED" and not approved:
                # Only preflight can return BLOCKED. It never attempts a write.
                db.execute("DELETE FROM claims WHERE job=? AND source=?",(bid,number))
            more=db.execute("SELECT 1 FROM items WHERE job=? AND state IN ('READY','HIGH')",(bid,)).fetchone()
            if result=="PENDING":
                state="WAITING"
            elif result in {"UNCERTAIN","BLOCKED"}:
                state="STOPPED"
            elif h["state"]=="CANCELLING":
                state="CANCELLED"
            elif not more:
                state="COMPLETED"
            elif result=="FILLED":
                state="HANDOFF"
            elif approved or h["state"]=="PAUSING":
                state="PAUSED"
            else:
                state="RUNNING"
            self._set(db,bid,state)

    def recover(self,bid):
        """Called only with the worker file lock held. No automatic retry after a crash."""
        with self.transaction() as db:
            h=self._header(db,bid)
            if h["state"] not in {"RUNNING","PAUSING","CANCELLING"}:
                return
            record=db.execute("SELECT * FROM items WHERE job=? AND state='RUNNING'",(bid,)).fetchone()
            if record:
                self._save(db,bid,{**unpack(record),"state":"UNCERTAIN","note":"执行曾中断，请按原单查账，禁止重投"})
                self._set(db,bid,"STOPPED")
            else:
                self._set(db,bid,"CANCELLED" if h["state"]=="CANCELLING" else "PAUSED")
