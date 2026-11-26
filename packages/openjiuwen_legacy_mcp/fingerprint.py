"""Step 6：六维多信号指纹采集与消解引擎（唯一性余量不足即停不点击）。"""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any, Dict, List

from bs4 import BeautifulSoup

from packages.openjiuwen_legacy_mcp.errors import AmbiguityHaltError, LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.schemas import (
    CandidateMatch,
    DisambiguationDecision,
    DisambiguationResult,
    ElementFingerprint,
)

SYNONYM_GROUPS = [
    {"提交财务凭证", "保存并提交", "确认入账", "提交凭证"},
    {"保存并新增", "暂存草稿", "保存草稿"},
    {"确认并返回", "我知道了", "同意并继续"},
]


def _text_similarity(a: str, b: str) -> float:
    a_clean, b_clean = a.strip(), b.strip()
    if not a_clean or not b_clean:
        return 0.0
    if a_clean == b_clean:
        return 1.0
    for grp in SYNONYM_GROUPS:
        if a_clean in grp and b_clean in grp:
            return 0.90
    return SequenceMatcher(None, a_clean, b_clean).ratio()


def extract_candidates_from_html(html: str) -> List[Dict[str, Any]]:
    """从 HTML（含嵌套 iframe 内部元素）提取可交互候选节点的六维特征。"""
    soup = BeautifulSoup(html, "html.parser")
    candidates: List[Dict[str, Any]] = []
    tags = soup.find_all(["button", "input", "a", "select"])
    for idx, tag in enumerate(tags):
        tag_id = tag.get("id") or ""
        name = tag.get("name") or ""
        role = tag.get("role") or tag.name
        text = tag.get_text(strip=True) or tag.get("aria-label") or tag.get("value") or ""
        selector = f"#{tag_id}" if tag_id else (f"{tag.name}[name='{name}']" if name else f"{tag.name}:nth-of-type({idx + 1})")
        parent_names = [p.name for p in list(tag.parents)[:3] if p.name]
        neighbors: List[str] = []
        if tag_id:
            lbl = soup.find("label", attrs={"for": tag_id})
            if lbl:
                neighbors.append(lbl.get_text(strip=True))
        prev = tag.find_previous_sibling(["label", "span", "button"])
        if prev and prev.get_text(strip=True):
            neighbors.append(prev.get_text(strip=True))

        candidates.append(
            {
                "selector": selector,
                "stable_attrs": {
                    k: str(v)
                    for k, v in {
                        "name": name,
                        "type": tag.get("type", ""),
                        "aria-label": tag.get("aria-label", ""),
                        "data-testid": tag.get("data-testid", ""),
                    }.items()
                    if v
                },
                "text_label": text,
                "aria_role": role,
                "dom_path": "/".join(reversed(parent_names)),
                "neighbor_anchors": neighbors,
            }
        )
    return candidates


def score_and_disambiguate(
    target_fp: ElementFingerprint,
    candidates: List[Dict[str, Any]],
    min_score: float = 0.65,
    min_margin: float = 0.12,
    raise_on_halt: bool = True,
) -> DisambiguationResult:
    weights = target_fp.confidence_weights
    scored: List[CandidateMatch] = []

    for c in candidates:
        c_attrs: Dict[str, str] = c.get("stable_attrs", {})
        if target_fp.stable_attrs:
            matched_attrs = sum(1 for k, v in target_fp.stable_attrs.items() if c_attrs.get(k) == v)
            s_attrs = matched_attrs / len(target_fp.stable_attrs)
        else:
            s_attrs = 0.5

        s_text = _text_similarity(target_fp.text_label, c.get("text_label", ""))
        s_role = 1.0 if target_fp.aria_role and c.get("aria_role") == target_fp.aria_role else 0.0
        s_path = SequenceMatcher(None, target_fp.dom_path, c.get("dom_path", "")).ratio() if target_fp.dom_path else 0.5
        if target_fp.neighbor_anchors:
            c_neigh = set(c.get("neighbor_anchors", []))
            s_neigh = sum(1 for n in target_fp.neighbor_anchors if n in c_neigh) / len(target_fp.neighbor_anchors)
        else:
            s_neigh = 0.5
        s_intent = 1.0 if (target_fp.business_intent and ("submit" in target_fp.business_intent and ("提交" in c.get("text_label", "") or "save" in c_attrs.get("name", "").lower()))) else 0.5

        breakdown = {
            "stable_attrs": round(s_attrs, 3),
            "text_label": round(s_text, 3),
            "aria_role": round(s_role, 3),
            "dom_path": round(s_path, 3),
            "neighbor_anchors": round(s_neigh, 3),
            "business_intent": round(s_intent, 3),
        }
        total = round(sum(breakdown[k] * weights.get(k, 0.0) for k in breakdown), 4)
        scored.append(
            CandidateMatch(
                selector=c["selector"],
                text=c.get("text_label", ""),
                attrs=c_attrs,
                total_score=total,
                breakdown=breakdown,
            )
        )

    scored.sort(key=lambda m: m.total_score, reverse=True)
    if not scored or scored[0].total_score < min_score:
        res = DisambiguationResult(
            decision=DisambiguationDecision.NOT_FOUND,
            top1=scored[0] if scored else None,
            candidates=scored[:3],
            reason="Top candidate score below threshold",
        )
        if raise_on_halt:
            raise LocatorNotFoundError("Target element not found above confidence threshold", res.dict())
        return res

    top1 = scored[0]
    top2 = scored[1] if len(scored) > 1 else None
    margin = round(top1.total_score - (top2.total_score if top2 else 0.0), 4)

    if top2 and margin < min_margin:
        res = DisambiguationResult(
            decision=DisambiguationDecision.HALT_AMBIGUOUS,
            top1=top1,
            top2=top2,
            uniqueness_margin=margin,
            candidates=scored[:3],
            reason=f"Uniqueness margin {margin:.3f} < {min_margin:.3f}, halting to prevent misclick",
        )
        if raise_on_halt:
            raise AmbiguityHaltError(res.reason, res.dict())
        return res

    return DisambiguationResult(
        decision=DisambiguationDecision.PROCEED,
        top1=top1,
        top2=top2,
        uniqueness_margin=margin,
        candidates=scored[:3],
        reason="Unique match verified",
    )
