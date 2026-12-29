"""Load a single immutable set of desktop role instructions per task."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True)
class Role:
    name: str
    actions: tuple[str, ...]
    sources: tuple[str, ...]


# The same vocabulary is used by chat, planning, consultation and the operating roles.
CONTROLS_GUIDE=(
    "supplied 只表示工作台资料有对应项，不能推断目标框非空、为空或已写入。"
    "choice_count 是下拉字段数。complete 为真才表示该字段的候选已逐项核对，count 才是完整候选数。"
    "未传候选文字是保护资料，不能据此否认已确认的数量，也不能猜测具体选项。"
    "switches 是匹配到的选择类控件数量，不表示发生切换，也不能证明存在联动。"
    "separate_selectors 为环境选择器数，不能作为待填字段。"
    "规划中的 matched 表示匹配项数，结果中的 matched 只表示已回读一致的项数。"
    "预检未写入、没有回读均属正常。缺少回读不推翻绑定和候选检查。"
    "recognition 为识别阶段的结构证据。win32_count 是原生交互控件数，uia_added 是去重后新增数。"
    "vlm_status 为 ok 才取得视觉结论。matches 仅表示几何重合，conflicts 仅表示类型推测有分歧。"
    "unmatched 是没有绑定的视觉线索，不能当作必填项、实际选项、已写入证据或点击目标。"
    "region_details 逐项记录视觉编号、类别、归一化位置、复看和现场验证。role 是推测。"
    "probe 为 supported 只说明两次命中同一控件且存在交互能力，不表示已执行、可直接填写或已绑定。"
    "有分歧时按需复查真实控件，实时结构证据优先。"
    "有 cua_task 时是限定的 CUA 文本草稿。field_map 的 target 是已复查的候选编辑器。"
    "仅能计划原资料的聚焦、输入和回读。cua_receipts 中 requested 是请求，verified 才是已核实动作。"
    "CUA 的 click 只聚焦输入框，不能解释为已点击提交。仅预检时不执行输入。"
)


# Neither the document nor the target application can enlarge these grants.
ROLES = MappingProxyType({
    "leader": Role("蜂王", ("structure", "mapping", "investigate", "stop"),
                   ("requested", "controls", "choice_count", "read_only", "separate_selectors", "has_api",
                    "window", "dispatched_in_this_run")),
    "scout": Role("侦察蜂", ("rescan", "choices", "wait_stable", "enumerate"),
                  ("controls", "fields", "choice_count", "read_only", "separate_selectors", "has_api",
                   "scout", "catalog", "window")),
    "weaver": Role("织网蜂", ("bindings", "selections", "rebind", "defer", "hold"),
                   ("requested", "fields", "choice_count", "scout", "catalog", "window", "weaver",
                    "conditional", "change", "repair_options")),
    "runner": Role("执行蜂", ("dispatch", "recheck", "resume", "hold"),
                   ("window", "weaver", "catalog", "conditional", "recheck", "change", "dispatched_in_this_run", "field_map", "requested")),
    "guardian": Role("守卫蜂", ("policy", "verify", "pause"),
                     ("window", "weaver", "catalog", "conditional", "recheck", "extra_check",
                      "dispatched_in_this_run")),
    "auditor": Role("审计蜂", ("report", "ledger", "inspect"), ("result", "changes", "planning_evidence")),
})
# Vision only interprets a text-free diagram on request. It is not a seventh worker.
VISION = Role("视觉辅助", ("list", "row", "input", "unknown"), ("changes",))
VISION_DUTY = "根据无文字布局图判断变化。选项列表 list、表格新增行 row、输入框 input 或不确定 unknown。"
DIRECTORY = Path(__file__).resolve().parent / "agents"
ROLE_BOOKS = {"AGENT":"职责", "TOOLS":"工具", "MEMORY":"记忆", "RECOVERY":"异常恢复"}
SHARED_BOOKS = {"TASK":"当前任务", "SOFTWARE":"当前软件", "EVENTS":"运行事件", "KNOWLEDGE":"共享知识"}
_LIMIT = 8192
_HEADINGS = ("职责", "检查顺序", "决策与交接", "停止条件")
_PRIVATE = re.compile(r"(?i)sk-[a-z0-9_-]{12,}|bearer\s+\S+|-----BEGIN .*PRIVATE KEY|"
                      r"(?:password|api[_-]?key|token|secret|密钥|密码)\s*[:=：]\s*\S+|"
                      r"https?://|[a-z]:[\\/]|[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Brief:
    instructions: str
    version: str
    books: Mapping[str, str]
    shared: Mapping[str, str]


class BriefError(ValueError):
    """Invalid local instructions must stop a team before any desktop action."""


def _document(folder: str, key: str, title: str, spec: Role | None = None) -> str:
    # Called only by load_briefs, never with client or model supplied paths.
    path = DIRECTORY / folder / (key + ".md")
    try:
        if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1):
            raise ValueError
        with path.open("rb") as stream:
            raw = stream.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
        prompt, separator, index = text.partition("\n## 维护索引\n")
        prompt = prompt.strip()
        if not prompt.startswith("# "+title+"\n") or _PRIVATE.search(prompt):
            raise ValueError
        if key == "AGENT":
            if spec is None or not separator or not index.strip():
                raise ValueError
            pieces = re.split(r"^## ([^\n]+)\n", prompt, flags=re.M)
            if tuple(pieces[1::2]) != _HEADINGS or not all(part.strip() for part in pieces[2::2]):
                raise ValueError
            if set(re.findall(r"\x60([^\x60]+)\x60", prompt)) != set(spec.actions):
                raise ValueError
        return prompt
    except (ValueError, OSError, RuntimeError):
        raise BriefError(f"无法校验蜂群文档 {folder}/{key}.md，请核对文件、标题和权限。") from None


def load_briefs() -> Mapping[str, Brief]:
    """Snapshot all documents together, including recovery texts not yet consulted."""
    shared = MappingProxyType({k: _document("shared", k, title) for k,title in SHARED_BOOKS.items()})
    briefs = {}
    for role, spec in ROLES.items():
        books = MappingProxyType({
            k: _document(role, k, f"{spec.name} · {role if k=='AGENT' else title}", spec)
            for k,title in ROLE_BOOKS.items()
        })
        version = sha256("\0".join((*books.values(), *shared.values())).encode("utf8")).hexdigest()
        briefs[role] = Brief(books["AGENT"], version, books, shared)
    return MappingProxyType(briefs)


def observation_for(role: str, facts: dict) -> dict:
    spec = VISION if role == "vision" else ROLES[role]
    return {key: facts[key] for key in ("mode", "preflight", "progress", "mission", "editable_only", "gap", "recognition",
                                         "cua_task","cua_receipts",
                                         *spec.sources) if key in facts}


def source_summary(observation: dict) -> str:
    groups = (
        ("控件结构", ("controls", "read_only", "choice_count", "separate_selectors")),
        ("资料项数", ("requested",)), ("字段标签与类型", ("fields",)),
        ("接口登记", ("has_api",)), ("窗口复查", ("window",)),
        ("列表观察", ("scout", "catalog")), ("绑定结果", ("weaver",)),
        ("联动变化", ("conditional", "change")), ("复查结果", ("recheck", "extra_check")),
        ("派发状态", ("dispatched_in_this_run",)), ("结果与回读", ("result",)),
        ("变化记录", ("changes",)),
    )
    return "、".join(["任务模式"] + [title for title, keys in groups if any(k in observation for k in keys)])
