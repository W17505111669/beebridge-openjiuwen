"""Playwright Set-of-Marks (SoM) interactive bounding-box annotator for multimodal agents."""
from __future__ import annotations

from typing import List, Tuple
from pydantic import BaseModel

from playwright.async_api import Page


class SoMMark(BaseModel):
    mark_id: int
    tag: str
    selector: str
    text: str = ""
    bbox: Tuple[float, float, float, float]


async def annotate_som(page: Page) -> Tuple[bytes, List[SoMMark]]:
    """Overlays numbered Set-of-Marks bounding boxes onto interactive DOM elements and returns screenshot bytes."""
    raw_marks = await page.evaluate(
        """() => {
            document.querySelectorAll('[data-conch-som]').forEach(n => n.remove());
            const items = [];
            let idx = 0;
            const els = document.querySelectorAll('a, button, input:not([type="hidden"]), select, textarea, canvas');
            for (const el of els) {
                const r = el.getBoundingClientRect();
                if (r.width < 6 || r.height < 6) continue;
                idx += 1;
                const box = document.createElement('div');
                box.setAttribute('data-conch-som', String(idx));
                box.style.cssText = `position:fixed;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px;border:2px solid #2563eb;pointer-events:none;z-index:999999;box-sizing:border-box;`;
                const tag = document.createElement('span');
                tag.textContent = `[${idx}]`;
                tag.style.cssText = 'position:absolute;top:-14px;left:0;background:#1d4ed8;color:#fff;font:bold 10px monospace;padding:0 3px;border-radius:2px;';
                box.appendChild(tag);
                document.body.appendChild(box);
                const sel = el.id ? '#' + el.id : el.tagName.toLowerCase();
                items.push({
                    mark_id: idx,
                    tag: el.tagName.toLowerCase(),
                    selector: sel,
                    text: (el.innerText || el.value || '').trim().slice(0, 40),
                    bbox: [r.left, r.top, r.width, r.height]
                });
            }
            return items;
        }"""
    )
    png_bytes = await page.screenshot(type="png")
    return png_bytes, [SoMMark.model_validate(m) for m in (raw_marks or [])]
