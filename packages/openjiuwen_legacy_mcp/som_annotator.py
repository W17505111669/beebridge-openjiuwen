"""Module 2：真实 Set-of-Mark (SoM) 视觉标注器与脱敏 DOM 可访问性树采集。"""
from __future__ import annotations

import logging

from typing import Any, Dict, Iterable, List, Tuple

from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_text

logger = logging.getLogger(__name__)

_COLLECT_SOM_JS = """
([offsetX, offsetY]) => {
  const results = [];
  const els = document.querySelectorAll(
    'button, input, select, textarea, a[href], canvas, [role="button"], [role="dialog"]'
  );
  for (const el of els) {
    if (el.id === '__beebridge_som_layer__' || el.closest('#__beebridge_som_layer__')) continue;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {
      continue;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) continue;

    const tag = el.tagName.toLowerCase();
    const rawType = (el.getAttribute('type') || '').toLowerCase();
    const isInputBtn = tag === 'input' && ['submit', 'button', 'reset'].includes(rawType);
    const role = (el.getAttribute('role') || (isInputBtn ? 'button' : tag)).toLowerCase();
    const isPassword = tag === 'input' && rawType === 'password';
    const rawText = isPassword
      ? '***PASSWORD_MASKED***'
      : (el.innerText || el.getAttribute('aria-label') || (isInputBtn ? (el.value || '') : (tag === 'input' ? (el.getAttribute('placeholder') || '') : el.value)) || '').trim();

    let selector = '';
    if (el.id) {
      selector = '#' + CSS.escape(el.id);
    } else if (el.getAttribute('name')) {
      selector = tag + "[name='" + el.getAttribute('name') + "']";
    } else {
      const idx = Array.from(el.parentElement ? el.parentElement.children : [el]).filter(c => c.tagName === el.tagName).indexOf(el) + 1;
      selector = tag + ':nth-of-type(' + idx + ')';
    }

    const attrs = {};
    for (const k of ['id', 'name', 'type', 'aria-label', 'data-testid', 'data-chaos-fault']) {
      const v = el.getAttribute(k);
      if (v) attrs[k] = v;
    }

    results.push({
      tag,
      role,
      text: rawText.slice(0, 80),
      attrs,
      selector,
      bbox: [
        Math.round((rect.x + offsetX) * 10) / 10,
        Math.round((rect.y + offsetY) * 10) / 10,
        Math.round(rect.width * 10) / 10,
        Math.round(rect.height * 10) / 10,
      ],
      is_canvas: tag === 'canvas',
    });
  }
  return results;
}
"""

_INJECT_OVERLAY_JS = """
(marks) => {
  const old = document.getElementById('__beebridge_som_layer__');
  if (old) old.remove();

  const layer = document.createElement('div');
  layer.id = '__beebridge_som_layer__';
  layer.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;overflow:hidden;';

  const palette = {
    canvas: '#9333ea',
    dialog: '#ea580c',
    button: '#ef4444',
    input: '#2563eb',
    default: '#059669',
  };

  for (const m of marks) {
    const [x, y, w, h] = m.bbox;
    const color = m.is_canvas
      ? palette.canvas
      : (m.role === 'dialog' ? palette.dialog : (palette[m.tag] || palette.default));

    const box = document.createElement('div');
    box.style.cssText = `position:fixed;left:${x}px;top:${y}px;width:${w}px;height:${h}px;border:2px solid ${color};border-radius:3px;box-sizing:border-box;`;

    const badge = document.createElement('span');
    badge.textContent = `[${m.mark_id}]`;
    badge.style.cssText = `position:absolute;left:-2px;top:-18px;background:${color};color:#ffffff;font:bold 11px monospace;padding:1px 4px;border-radius:2px;line-height:1.2;white-space:nowrap;`;
    box.appendChild(badge);
    layer.appendChild(box);
  }
  document.body.appendChild(layer);
}
"""

_REMOVE_OVERLAY_JS = """
() => {
  const layer = document.getElementById('__beebridge_som_layer__');
  if (layer) layer.remove();
}
"""

_COLLECT_A11Y_JS = """
() => {
  const nodes = [];
  const targets = document.querySelectorAll(
    'h1, h2, h3, form, input, select, textarea, button, canvas, [role="dialog"], [role="button"], .receipt-box'
  );
  for (const el of targets) {
    if (el.id === '__beebridge_som_layer__' || el.closest('#__beebridge_som_layer__')) continue;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    const tag = el.tagName.toLowerCase();
    const rawType = (el.getAttribute('type') || '').toLowerCase();
    const isInputBtn = tag === 'input' && ['submit', 'button', 'reset'].includes(rawType);
    const role = (el.getAttribute('role') || (isInputBtn ? 'button' : tag)).toLowerCase();
    const isPassword = tag === 'input' && rawType === 'password';
    const labelText = isPassword
      ? '***PASSWORD_MASKED***'
      : (el.getAttribute('aria-label') || el.innerText || (isInputBtn ? (el.value || '') : el.getAttribute('placeholder')) || '').trim().slice(0, 80);
    nodes.push({
      role,
      tag,
      id: el.id || '',
      name: el.getAttribute('name') || '',
      type: el.getAttribute('type') || '',
      label: labelText,
    });
  }
  return nodes;
}
"""


async def _frame_offset_and_selector(frame: Any, main_frame: Any) -> Tuple[float, float, str]:
    if frame == main_frame:
        return 0.0, 0.0, ""
    try:
        frame_el = await frame.frame_element()
        box = await frame_el.bounding_box()
        f_id = await frame_el.get_attribute("id")
        f_name = await frame_el.get_attribute("name")
        f_sel = f"#{f_id}" if f_id else (f"iframe[name='{f_name}']" if f_name else "iframe")
        if box:
            return float(box["x"]), float(box["y"]), f_sel
        return 0.0, 0.0, f_sel
    except Exception:
        return 0.0, 0.0, "iframe"


async def annotate_page_with_som(
    page: Any,
    *,
    registered_secrets: Iterable[str] = (),
) -> Tuple[bytes, List[Dict[str, Any]]]:
    """在真实 Chromium 页面注入 Set-of-Mark (SoM) 彩色边框编号并截图，截完立即清理。"""
    secrets_list = list(registered_secrets)
    all_marks: List[Dict[str, Any]] = []
    main_frame = page.main_frame

    for f_idx, frame in enumerate(page.frames):
        off_x, off_y, f_sel = await _frame_offset_and_selector(frame, main_frame)
        try:
            items = await frame.evaluate(_COLLECT_SOM_JS, [off_x, off_y])
        except Exception:
            continue
        for item in items:
            item["mark_id"] = len(all_marks) + 1
            item["frame_index"] = f_idx
            item["frame_selector"] = f_sel
            item["text"] = sanitize_text(str(item.get("text", "")), registered_secrets=secrets_list)
            all_marks.append(item)

    await page.evaluate(_INJECT_OVERLAY_JS, all_marks)
    try:
        som_png = await page.screenshot(type="png")
    finally:
        try:
            await page.evaluate(_REMOVE_OVERLAY_JS)
        except Exception as _exc:
            logger.debug("Ignored non-fatal exception: %s", _exc)
    return som_png, all_marks


async def extract_sanitized_a11y_tree(
    page: Any,
    registered_secrets: Iterable[str] = (),
) -> List[Dict[str, Any]]:
    """从真实 Chromium 所有 Frame 采集经脱敏的可访问性/DOM 结构树（绝不读取口令明文）。"""
    secrets_list = list(registered_secrets)
    main_frame = page.main_frame
    tree: List[Dict[str, Any]] = []
    for f_idx, frame in enumerate(page.frames):
        _, _, f_sel = await _frame_offset_and_selector(frame, main_frame)
        try:
            nodes = await frame.evaluate(_COLLECT_A11Y_JS)
        except Exception:
            continue
        for n in nodes:
            n["frame_index"] = f_idx
            n["frame_selector"] = f_sel
            n["label"] = sanitize_text(str(n.get("label", "")), registered_secrets=secrets_list)
            tree.append(n)
    return tree
