"""Step 10：Record-to-Twin 改版熔断快照采集器（全量脱敏 DOM + HAR + 内容哈希）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from bs4 import BeautifulSoup

from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_headers, sanitize_html, sanitize_text, verify_no_secret_leak
from packages.openjiuwen_legacy_mcp.schemas import HAREntry, TwinSnapshot


def build_accessibility_tree(html: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    nodes: List[Dict[str, Any]] = []
    for el in soup.find_all(["h1", "form", "input", "button", "div", "canvas"]):
        role = el.get("role") or el.name
        label = el.get("aria-label") or el.get_text(strip=True)[:60]
        if role in {"h1", "form", "input", "button", "dialog", "canvas"} or el.get("id"):
            nodes.append({"role": role, "id": el.get("id", ""), "name": el.get("name", ""), "label": label})
    return nodes


def capture_twin_snapshot(
    snapshot_id: str,
    target_url: str,
    raw_html: str,
    failed_step_id: int,
    error_code: str,
    har_entries: Optional[List[HAREntry]] = None,
    registered_secrets: Iterable[str] = (),
    output_dir: Optional[Path] = None,
) -> TwinSnapshot:
    secrets_list = list(registered_secrets)
    clean_html = sanitize_html(raw_html, registered_secrets=secrets_list)
    clean_har: List[HAREntry] = []
    for entry in har_entries or []:
        clean_req_body = {
            k: sanitize_text(str(v), registered_secrets=secrets_list) for k, v in entry.request_body.items()
        }
        clean_har.append(
            HAREntry(
                method=entry.method,
                url=entry.url,
                status=entry.status,
                request_headers=sanitize_headers(entry.request_headers, registered_secrets=secrets_list),
                request_body=clean_req_body,
                response_body=sanitize_text(str(entry.response_body), registered_secrets=secrets_list)
                if entry.response_body is not None
                else None,
            )
        )

    a11y = build_accessibility_tree(clean_html)
    digest = hashlib.sha256(
        json.dumps({"html": clean_html, "url": target_url, "step": failed_step_id}, sort_keys=True).encode("utf-8")
    ).hexdigest()

    snap = TwinSnapshot(
        snapshot_id=snapshot_id,
        target_url=target_url,
        failed_step_id=failed_step_id,
        error_code=error_code,
        sanitized_html=clean_html,
        accessibility_tree=a11y,
        har_entries=clean_har,
        content_sha256=digest,
    )

    serialized = snap.json()
    verify_no_secret_leak(serialized, secrets_list)

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / f"{snapshot_id}.json").write_text(serialized, encoding="utf-8")
    return snap
