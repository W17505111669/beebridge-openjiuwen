"""Optional, explicitly enrolled business endpoints for a bound desktop window.

Only the local operator's manifest supplies addresses and field names. A probe
is a metadata GET. A create requires the ordinary desktop Runner's write gate.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import desktop_review, intent
from .config import is_local_only
from .desktop_adapter import control_kind, _pair_neighbor_label
from .desktop_fields import normalized, protected
from .desktop_target import WindowRefused
from .field_binding import sensitive_label


def _require(ok, detail="已登记的业务接口无法核实，请检查连接、账套和字段范围。"):
    if not ok:
        raise WindowRefused("REVIEW_REQUIRED", detail)


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


class Enrollment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    image_key: str = Field(pattern=r"^[a-f0-9]{64}$")
    account: str = Field(min_length=1, max_length=120)
    catalog: str
    records: str = ""
    fields: dict[str, str] = Field(min_length=1, max_length=64)
    allow_create: bool = False
    require_token: bool = True
    protocol: Literal["catalog","openapi"] = Field(default="catalog",exclude_if=lambda v:v=="catalog")


def _origin(address):
    url = urlsplit(address)
    _require(url.hostname and url.scheme in {"http", "https"} and not url.username and not url.password
             and not url.query and not url.fragment and "\\" not in address and "@" not in url.netloc
             and address.isascii() and not re.search(r"[\x00-\x20\x7f]", address))
    if url.hostname not in {"127.0.0.1", "::1"}:
        allowed = {h.strip().casefold() for h in os.getenv("ALLOWED_TARGET_HOSTS", "").split(",")}
        _require(not is_local_only() and url.scheme == "https" and url.hostname in allowed,
                 "此连接不在本机允许的接口范围内。")
        from .schemas import TargetSystemProfile
        TargetSystemProfile._validate_safe_url(address, "catalog")
    return url.scheme, url.hostname, url.port


def _transport():
    return httpx.HTTPTransport(retries=0, trust_env=False)


def _request(config, profile_id, *, catalog=False, body=None, key=""):
    url = config.catalog if catalog else config.records
    headers = {"Accept": "application/json", "Cache-Control": "no-store"}
    if config.require_token:
        name = "BEEBRIDGE_DESKTOP_TOKEN_" + profile_id.upper().replace("-", "_")
        token = os.getenv(name, "")
        _require(token and token.isascii() and token.isprintable() and not re.search(r"\s", token),
                 "业务接口缺少有效的本机凭据，已停止操作。")
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        _require(key and not catalog and config.allow_create)
        headers["Idempotency-Key"] = key
    try:
        with httpx.Client(transport=_transport(), timeout=4, trust_env=False, follow_redirects=False) as client:
            with client.stream("POST" if body is not None else "GET", url, headers=headers, json=body) as response:
                _require(response.status_code not in (401, 403), "业务接口拒绝授权，已停止操作。")
                if body is not None:
                    _require(200 <= response.status_code < 300)
                    return
                _require(response.status_code == 200)
                raw = bytearray()
                for block in response.iter_bytes(chunk_size=65536):
                    raw.extend(block)
                    _require(len(raw) <= 2_000_000)
                data = json.loads(raw, object_pairs_hook=_object)
                _require(type(data) is dict and ((catalog and config.protocol == "openapi")
                                                or data.get("account") == config.account))
                return data
    except (ValueError, httpx.HTTPError, OSError, RecursionError):
        raise WindowRefused("REVIEW_REQUIRED", "已登记的业务接口未返回可核实的数据。") from None


def _manifest(root, profile_id):
    if not root or not profile_id:
        return None
    folder = Path(root) / "desktop_api"
    if not folder.exists():
        return None
    _require(re.fullmatch(r"[A-Za-z0-9_-]{1,96}", profile_id))
    path = folder / (profile_id.casefold() + ".json")
    try:
        _require(folder.is_dir() and folder.resolve() == folder.absolute() and not path.is_symlink())
        if not path.exists():
            return None
        _require(path.resolve() == path.absolute() and path.stat().st_size <= 32768)
        config = Enrollment.model_validate(json.loads(path.read_bytes(), object_pairs_hook=_object))
        origin = _origin(config.catalog)
        _require(not config.records or origin == _origin(config.records))
        _require(config.protocol != "openapi" or (config.records and config.records != config.catalog))
        _require(config.records or not config.allow_create)
        for key, label in config.fields.items():
            _require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", key)
                     and label.isprintable() and label.strip() == label and 0 < len(label) <= 80
                     and not sensitive_label(label) and not sensitive_label(key))
        _require(len({normalized(label) for label in config.fields.values()}) == len(config.fields))
        return config
    except (OSError, ValueError, RecursionError):
        raise WindowRefused("REVIEW_REQUIRED", "本机业务接口登记信息无效。") from None


def _bound(lease, config):
    _require(lease and (getattr(lease.backend, "window_binding", "") or getattr(lease.backend, "window_pin", "")))
    lease.check()
    _require(lease.backend._image_key(lease.hwnd, lease.title) == config.image_key,
             "当前程序与业务接口登记的窗口身份不一致。")


@dataclass(frozen=True)
class Connection:
    root: Path
    profile_id: str
    config: Enrollment
    choices: dict
    can_read: bool
    can_create: bool

    @property
    def signature(self):
        return intent.digest([self.profile_id, self.config.model_dump(), self.choices, self.can_read, self.can_create])

    def options(self, label):
        return self.choices.get(normalized(label), ())

    def check(self, lease):
        _require(self.config == _manifest(self.root, self.profile_id))
        _bound(lease, self.config)

    def _rows(self):
        data = _request(self.config, self.profile_id)
        rows = data.get("rows")
        _require(data.get("complete") is True and type(rows) is list and len(rows) <= 1000)
        result = []
        for row in rows:
            _require(type(row) is dict and row.keys() == self.config.fields.keys()
                     and all(type(v) is str and len(v) <= 4096 and "\0" not in v for v in row.values()))
            values = tuple(row[k].replace("\r\n", "\n") for k in self.config.fields)
            _require(not desktop_review._blank(values))
            result.append(values)
        return tuple(result)

    def _editors(self, lease):
        from .desktop_combo import collapse_native_edits
        nodes = collapse_native_edits(lease.backend, lease.hwnd, lease.backend.inspect_controls(lease.hwnd))
        fields = {}
        for node in nodes:
            kind = control_kind(node.class_name)
            if kind not in ("edit", "combobox") or node.evidence_role == "tabular":
                continue
            key = normalized(_pair_neighbor_label(node, nodes) or "")
            if key in ("search", "query", "filter", "lookup", "find", "查找", "查询", "搜索", "筛选"):
                _require(not node.text)
                continue
            _require(key and key not in fields and node.visible and node.control_id.isdecimal()
                     and not (kind == "edit" and node.win_style & 0x20))
            fields[key] = node
        labels = [normalized(label) for label in self.config.fields.values()]
        _require(set(fields) == set(labels), "已登记的接口字段与当前窗口无法逐一对应。")
        return [fields[k] for k in labels]

    def observe(self, lease, profile):
        _require(self.can_read and profile and profile.profile_id == self.profile_id and profile.window_binding)
        self.check(lease)
        nodes = self._editors(lease)
        rows = self._rows()
        _require(rows == self._rows() and nodes == self._editors(lease))
        self.check(lease)
        states = {not protected(n) for n in nodes}
        _require(len(states) == 1)
        ids = tuple(int(n.control_id) for n in nodes)
        columns = tuple(self.config.fields.values())
        keys = tuple(intent.digest([k, label, control_kind(n.class_name)])
                     for (k, label), n in zip(self.config.fields.items(), nodes, strict=True))
        return desktop_review.Snapshot(
            intent.digest([self.signature, lease.hwnd, lease.pid, ids]), intent.digest([columns, keys]),
            columns, rows, tuple(n.text.replace("\r\n", "\n") for n in nodes), states.pop(),
            source=self.signature, schema=intent.digest(list(self.config.fields.items())),
            editor_keys=keys, selected=True)

    def baseline(self, lease, profile, bindings, inputs):
        _require(bindings.keys() == inputs.keys() and all(not b.kind for b in bindings.values()))
        labels = {normalized(b.label): key for key, b in bindings.items()}
        order = [normalized(k) for k in self.config.fields.values()]
        _require(len(bindings) == len(labels) == len(order) and set(order) == set(labels))
        keys = [labels[k] for k in order]
        values = [str(inputs[k]).replace("\r\n", "\n") for k in keys]
        _require(all(not self.options(k) or v in self.options(k) for k, v in zip(order, values, strict=True)),
                 "指定值与业务接口提供的选项不一致。")
        ids = [int(bindings[k].node.control_id) for k in keys]
        view = self.observe(lease, profile)
        _require(view.stamp == intent.digest([self.signature, lease.hwnd, lease.pid, ids]))
        try:
            plan = desktop_review.prepare(view, values, ids)
        except desktop_review.Refused as exc:
            _require(False, "独立台账已有相同记录，已阻止重复提交。" if str(exc) == "ALREADY_PRESENT"
                     else "原表单或台账状态不能确认，已停止操作。")
        return dict(plan, api_source=self.signature)

    def create(self, lease, plan, form, business_id, gate):
        _require(self.can_create and plan.get("api_create") and self.signature == plan["api_source"])
        values = [form.approved[str(i)] for i in plan["ids"]]
        _require(intent.digest(values) == plan["expected"])
        body = dict(zip(self.config.fields, values, strict=True))
        key = intent.digest([self.profile_id, self.config.account, business_id])
        self.check(lease)
        gate()
        _request(self.config, self.profile_id, body=body, key=key)


def describe(connection):
    return {
        "registered": bool(connection),
        "read": bool(connection and connection.can_read),
        "create": bool(connection and connection.can_create),
        "options": bool(connection and any(connection.choices.values())),
    }


def connect(directory, profile_id, lease):
    config = _manifest(directory, profile_id)
    if config is None:
        return None
    _bound(lease, config)
    catalog = _request(config, profile_id, catalog=True)
    if config.protocol == "openapi":
        from .desktop_openapi import contract
        try:
            schema, create = contract(catalog, urlsplit(config.records).path)
        except (KeyError, ValueError, TypeError, AttributeError):
            raise WindowRefused("REVIEW_REQUIRED", "登记的接口说明无法证明完整查询能力。") from None
        _require(schema.keys() == config.fields.keys() and all(
            normalized(label) in {normalized(k),normalized(schema[k][0])} for k,label in config.fields.items()))
        catalog = {"fields":{k:list(v[1]) for k,v in schema.items()},"read":True,"create":create}
    fields = catalog.get("fields")
    _require(type(fields) is dict and fields.keys() == config.fields.keys())
    choices = {}
    for key, label in config.fields.items():
        items = fields[key]
        _require(type(items) is list and len(items) <= 256
                 and all(type(x) is str and x.strip() and x.isprintable() and len(x) <= 256 for x in items)
                 and len({x.strip().casefold() for x in items}) == len(items))
        choices[normalized(label)] = tuple(items)
    read = bool(config.records and catalog.get("read") is True)
    create = read and config.allow_create and catalog.get("create") is True
    _require(not config.allow_create or create, "业务接口没有授权本次创建和独立查账，已停止操作。")
    _bound(lease, config)
    connection = Connection(directory, profile_id, config, choices, read, create)
    if config.protocol == "openapi":
        # A vendor specification alone says nothing about the current account.
        connection._rows()
        connection.check(lease)
    return connection
