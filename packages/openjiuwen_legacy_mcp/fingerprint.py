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
    {"Create third party", "Save and Submit", "Confirm & Save", "提交财务凭证", "保存并提交", "确认入账", "提交凭证"},
    {"Save as Draft", "Create & New", "保存并新增", "暂存草稿", "保存草稿"},
    {"Confirm & Continue", "确认并返回", "我知道了", "同意并继续"},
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
    tags = soup.find_all(["button", "input", "a", "select", "textarea"])
    for idx, tag in enumerate(tags):
        tag_id = tag.get("id") or ""
        name = tag.get("name") or ""
        raw_type = str(tag.get("type") or "").lower()
        is_input_btn = tag.name == "input" and raw_type in {"submit", "button", "reset"}
        role = tag.get("role") or ("button" if is_input_btn else tag.name)
        if tag.name == "input" and not is_input_btn:
            text = tag.get("aria-label") or tag.get("placeholder") or ""
        else:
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
        c_text_lower = c.get("text_label", "").lower()
        c_name_lower = c_attrs.get("name", "").lower()
        is_submit_candidate = (
            ("submit" in c_name_lower and "draft" not in c_name_lower)
            or c_name_lower == "save"
            or "create third party" in c_text_lower
            or "save and submit" in c_text_lower
            or "提交" in c.get("text_label", "")
        ) and "draft" not in c_text_lower and "cancel" not in c_text_lower
        s_intent = 1.0 if (target_fp.business_intent and "submit" in target_fp.business_intent and is_submit_candidate) else 0.5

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
                frame_index=int(c.get("frame_index", 0)),
                frame_selector=str(c.get("frame_selector", "")),
                bounding_box=tuple(c["bounding_box"]) if c.get("bounding_box") else None,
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
            raise LocatorNotFoundError("Target element not found above confidence threshold", res.model_dump())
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
            raise AmbiguityHaltError(res.reason, res.model_dump())
        return res

    return DisambiguationResult(
        decision=DisambiguationDecision.PROCEED,
        top1=top1,
        top2=top2,
        uniqueness_margin=margin,
        candidates=scored[:3],
        reason="Unique match verified",
    )


_EXTRACT_PAGE_CANDIDATES_JS = """
([offsetX, offsetY, frameIndex, frameSelector]) => {
  const out = [];
  const tags = document.querySelectorAll('button, input, a, select, textarea, canvas, [role="button"]');
  const perTagCount = {};
  for (const el of tags) {
    if (el.id === '__beebridge_som_layer__' || el.closest('#__beebridge_som_layer__')) continue;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;

    const tagName = el.tagName.toLowerCase();
    perTagCount[tagName] = (perTagCount[tagName] || 0) + 1;
    const tagId = el.id || '';
    const name = el.getAttribute('name') || '';
    const rawType = (el.getAttribute('type') || '').toLowerCase();
    const isInputBtn = tagName === 'input' && ['submit', 'button', 'reset'].includes(rawType);
    const role = el.getAttribute('role') || (isInputBtn ? 'button' : tagName);
    const isPassword = tagName === 'input' && rawType === 'password';
    const text = isPassword
      ? ''
      : ((el.innerText || '').trim() || el.getAttribute('aria-label') || (isInputBtn ? (el.value || '').trim() : (tagName === 'input' ? (el.getAttribute('placeholder') || '').trim() : (el.value || '').trim())) || '');

    let selector = '';
    if (tagId) {
      selector = '#' + tagId;
    } else if (name) {
      selector = tagName + "[name='" + name + "']";
    } else {
      selector = tagName + ':nth-of-type(' + perTagCount[tagName] + ')';
    }

    const parents = [];
    let cur = el.parentElement;
    while (cur && parents.length < 3) {
      parents.push(cur.tagName.toLowerCase());
      cur = cur.parentElement;
    }

    const neighbors = [];
    if (tagId) {
      const lbl = document.querySelector('label[for="' + CSS.escape(tagId) + '"]');
      if (lbl && lbl.innerText) neighbors.push(lbl.innerText.trim());
    }
    let prev = el.previousElementSibling;
    if (prev && ['LABEL', 'SPAN', 'BUTTON'].includes(prev.tagName) && prev.innerText) {
      neighbors.push(prev.innerText.trim());
    }

    const stableAttrs = {};
    for (const k of ['name', 'type', 'aria-label', 'data-testid']) {
      const v = el.getAttribute(k);
      if (v) stableAttrs[k] = v;
    }

    out.push({
      selector,
      tag_name: tagName,
      stable_attrs: stableAttrs,
      text_label: text,
      aria_role: role,
      dom_path: parents.reverse().join('/'),
      neighbor_anchors: neighbors,
      frame_index: frameIndex,
      frame_selector: frameSelector,
      bounding_box: [
        Math.round((rect.x + offsetX) * 10) / 10,
        Math.round((rect.y + offsetY) * 10) / 10,
        Math.round(rect.width * 10) / 10,
        Math.round(rect.height * 10) / 10,
      ],
    });
  }
  return out;
}
"""


async def extract_candidates_from_page(page: Any) -> List[Dict[str, Any]]:
    """从真实 Playwright 页面及其所有嵌套 Frame 中提取可见可交互节点的六维指纹与 bounding_box。"""
    candidates: List[Dict[str, Any]] = []
    main_frame = page.main_frame

    for frame_idx, frame in enumerate(page.frames):
        off_x, off_y, f_sel = 0.0, 0.0, ""
        if frame != main_frame:
            try:
                frame_el = await frame.frame_element()
                box = await frame_el.bounding_box()
                f_id = await frame_el.get_attribute("id")
                f_name = await frame_el.get_attribute("name")
                f_sel = f"#{f_id}" if f_id else (f"iframe[name='{f_name}']" if f_name else "iframe")
                if box:
                    off_x, off_y = float(box["x"]), float(box["y"])
            except Exception:
                f_sel = "iframe"
        try:
            items = await frame.evaluate(_EXTRACT_PAGE_CANDIDATES_JS, [off_x, off_y, frame_idx, f_sel])
            candidates.extend(items)
        except Exception:
            continue

    return candidates
