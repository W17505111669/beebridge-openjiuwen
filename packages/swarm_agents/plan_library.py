"""Immutable workflow definitions, atomic heads and one-use preview confirmations.

No workbook, desktop values, authorization or handle goes into a template. A
preview is process-local and expires on restart. This is not a write permit.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from threading import Lock
import time
from uuid import uuid4

from filelock import FileLock

from packages.openjiuwen_legacy_mcp import intent
from .plan_rules import Flow, validate


class PlanError(RuntimeError):
    def __init__(self, code, zh, en, status=409):
        self.code, self.zh, self.en, self.status = code, zh, en, status
        super().__init__(code)


def _stale():
    return PlanError("STALE_PLAN", "版本已改变，请刷新后重新比对。", "Version changed. Refresh and compare again.")


def _corrupt():
    return PlanError("PLAN_UNAVAILABLE", "流程存储不完整，已停止操作。", "Incomplete workflow storage. Operation blocked.", 503)


def _digest(flow, skill):
    return intent.digest(["plan-v1",flow.model_dump(exclude={"name"}),skill])


def _write(path, obj):
    tmp = path.with_name(uuid4().hex+".tmp")
    with tmp.open("x",encoding="utf8") as stream:
        json.dump(obj,stream,ensure_ascii=False,allow_nan=False,sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp,path)


@dataclass(frozen=True)
class Published:
    key: str
    revision: int
    epoch: int
    plan_version: str
    skill_version: str
    flow: Flow

    def ref(self):
        return dict(id=self.key,revision=self.revision,name=self.flow.name,
                    plan_version=self.plan_version,skill_version=self.skill_version)


class Library:
    def __init__(self, runtime: Path):
        self.root = runtime / "workflow_plans"

    @contextmanager
    def guard(self):
        self.root.mkdir(exist_ok=True,parents=True)
        if self.root.is_symlink() or self.root.resolve().parent != self.root.parent.resolve():
            raise _corrupt()
        with FileLock(str(self.root/"library.lock"),timeout=4):
            yield

    def _folder(self, key):
        if not re.fullmatch("[a-f0-9]{32}",key):
            raise _stale()
        folder = self.root/key
        if folder.is_symlink() or folder.resolve().parent != self.root.resolve():
            raise _corrupt()
        return folder

    def _read(self,key):
        folder = self._folder(key)
        index = folder/"index.json"
        if not index.is_file():
            raise _stale()
        if index.is_symlink():
            raise _corrupt()
        manifest = json.loads(index.read_text("utf8"))
        if (manifest["id"]!=key or manifest["checksum"]!=intent.digest(
                [key,manifest["revisions"],manifest["releases"],manifest["epoch"]])):
            raise _corrupt()
        versions = []
        for i, digest in enumerate(manifest["revisions"],1):
            if not re.fullmatch("[0-9a-f]{64}",digest):
                raise _corrupt()
            file=folder/(digest+".json")
            if file.is_symlink():
                raise _corrupt()
            item=json.loads(file.read_text("utf8"))
            if (intent.digest([key,item])!=digest or item["revision"]!=i
                    or item["plan_version"]!=_digest(Flow.model_validate(item["flow"]),item["skill_version"])):
                raise _corrupt()
            versions.append(dict(item,published=i in manifest["releases"]))
        releases=manifest["releases"]
        if not versions or releases!=sorted(set(releases)) or any(not 1<=r<=len(versions) for r in releases):
            raise _corrupt()
        return manifest,dict(id=key,head=len(versions),published=releases[-1] if releases else 0,versions=versions)

    def _commit(self, manifest):
        key=manifest["id"]
        manifest["checksum"]=intent.digest([key,manifest["revisions"],manifest["releases"],manifest["epoch"]])
        _write(self._folder(key)/"index.json",manifest)
        return self._read(key)[1]

    def list(self):
        with self.guard():
            items=[self._read(p.name)[1] for p in self.root.iterdir() if p.is_dir() and (p/"index.json").exists()]
            return sorted(items,key=lambda item:item["versions"][-1]["created_at"],reverse=True)

    def save(self,key,base,flow: Flow,skill):
        with self.guard():
            if key:
                info,record=self._read(key)
                if record["head"]!=base:
                    raise _stale()
                last=record["versions"][-1]["plan_version"]
            else:
                if base!=0:
                    raise _stale()
                key=uuid4().hex
                self._folder(key).mkdir()
                info=dict(id=key,revisions=[],releases=[],epoch=0)
                last=None
            semantic=_digest(flow,skill)
            item=dict(revision=base+1,flow=flow.model_dump(),plan_version=semantic,skill_version=skill,
                      created_at=datetime.now(timezone.utc).isoformat())
            tag=intent.digest([key,item])
            _write(self._folder(key)/(tag+".json"),item)
            info["revisions"].append(tag)
            if last!=semantic:
                info["epoch"]+=1
            return self._commit(info)

    def publish(self,key,base,resolve):
        with self.guard():
            info,record=self._read(key)
            if base!=record["head"]:
                raise _stale()
            item=record["versions"][-1]
            flow=Flow.model_validate(item["flow"])
            if not validate(flow)["ok"]:
                raise PlanError("INVALID_PLAN","请先解决流程校验问题。","Resolve validation issues before publishing.",422)
            if not item["skill_version"] or resolve(flow)!=item["skill_version"]:
                raise PlanError("TARGET_CHANGED","目标未绑定或已改变，请重新绑定并保存。","Bind the current target and save again.")
            if record["published"]==base:
                return record
            info["releases"].append(base)
            return self._commit(info)

    def current(self,key,revision,resolve):
        """Caller holds the library guard across selection and preview consumption."""
        info,record=self._read(key)
        if not revision or record["published"]!=revision:
            raise _stale()
        item=record["versions"][revision-1]
        flow=Flow.model_validate(item["flow"])
        if not validate(flow)["ok"] or not item["skill_version"] or resolve(flow)!=item["skill_version"]:
            raise PlanError("TARGET_CHANGED","目标、模板或策略已改变，请重新核对。","Target, template or policy changed. Review again.")
        return Published(key,revision,info["epoch"],item["plan_version"],item["skill_version"],flow)


@contextmanager
def fence(runtime, ref):
    """Serialize admission/permit consumption with semantic edits (including undo).

    Do not acquire this lock around target IO. Ordinary, non-plan executions
    do not require a workflow store. A display-only rename retains the scope.
    """
    if ref is None:
        yield
        return
    library = Library(runtime)
    with library.guard():
        manifest, record = library._read(ref["id"])
        revision = ref["revision"]
        if revision not in manifest["releases"] or ref["epoch"] != manifest["epoch"]:
            raise _stale()
        item = record["versions"][revision-1]
        active = record["versions"][record["published"]-1]
        if (item["plan_version"] != ref["plan_version"]
                or active["plan_version"] != ref["plan_version"]
                or item["skill_version"] != ref["skill_version"]
                or not validate(Flow.model_validate(item["flow"]))["ok"]):
            raise _stale()
        yield


class Previews:
    """One admission per confirmation. Runtime path prevents cross-installation reuse."""
    def __init__(self):
        self.lock=Lock()
        self.items={}

    def put(self,root,plan,payload):
        now=time.monotonic()
        with self.lock:
            self.items={k:v for k,v in self.items.items() if v[0]>now}
            if len(self.items)>=64:
                raise PlanError("BUSY","预览较多，请稍后重试。","Too many open previews. Try again later.",429)
            token=uuid4().hex+uuid4().hex
            self.items[token]=(now+120,root.resolve(),plan,deepcopy(payload))
            return token

    def take(self,root,plan,token):
        with self.lock:
            entry=self.items.pop(token,None)
        if not entry or entry[0]<=time.monotonic() or entry[1]!=root.resolve() or entry[2]!=plan:
            raise PlanError("STALE_PREVIEW","预览已使用、失效或范围已改变，请重新预览。",
                            "Preview used, expired or changed. Preview again.")
        return entry[3]


previews=Previews()
