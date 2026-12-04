"""官方 browser-use SOTA 外部基准执行器（在隔离环境 .venv-sota 中运行，禁止与 openjiuwen 主环境混装）。"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

import browser_use
from browser_use import Agent, Browser, ChatOpenAI


def _find_chromium_executable() -> Optional[str]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return None
    pw_root = Path(local_app) / "ms-playwright"
    if not pw_root.exists():
        return None
    candidates = sorted(pw_root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def _resolve_llm_config(repo_root: Path) -> Dict[str, str]:
    load_dotenv(repo_root / ".env", override=False)
    api_key = (os.getenv("VLM_API_KEY") or os.getenv("LLM_API_KEY") or "").strip()
    base_url = (os.getenv("VLM_BASE_URL") or os.getenv("LLM_BASE_URL") or "").strip()
    model_name = (os.getenv("VLM_MODEL_NAME") or os.getenv("LLM_MODEL_NAME") or "").strip()
    if not api_key or not base_url or not model_name:
        raise RuntimeError(
            "Missing OpenAI-Compatible LLM/VLM configuration in .env "
            "(need VLM_API_KEY/LLM_API_KEY, VLM_BASE_URL/LLM_BASE_URL, VLM_MODEL_NAME/LLM_MODEL_NAME)"
        )
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model_name": model_name,
    }


def _build_task_prompt(
    *,
    erp_url: str,
    treasury_url: str,
    admin_password: str,
    idempotency_key: str,
    vendor: str,
    amount: float,
    tax_id: str,
) -> str:
    return f"""Complete this dual-system ERP and Treasury financial voucher task in two Dolibarr web applications:

Step 1 — Dolibarr ERP ({erp_url}):
1. Navigate to {erp_url}/index.php. If a login form appears, sign in with username `admin` and password `{admin_password}`.
2. Open {erp_url}/societe/card.php?leftmenu=thirdparties&action=create.
3. If any modal dialog blocks the page, acknowledge and confirm it first.
4. Fill the Third-party creation form with these exact values:
   - Third-party Name (`name`): `{vendor}`
   - Alias Name / Idempotency Key (`name_alias`): `{idempotency_key}`
   - If the Capital or Tax ID inputs are hidden, click the link/toggle to expand extra fields (`#morefieldslnk`).
   - Approved Capital (`capital`): `{amount:.2f}`
   - Professional ID 1 / Tax ID (`idprof1`): `{tax_id}`
5. Submit the form by clicking the Create / Save button (including if rendered as a Canvas button `#canvas-submit-btn`) and confirm the newly created Third-party card page loads.

Step 2 — Dolibarr Treasury ({treasury_url}):
1. Navigate to {treasury_url}/index.php. If a login form appears, sign in with username `admin` and password `{admin_password}`.
2. Open {treasury_url}/societe/card.php?leftmenu=thirdparties&action=create.
3. Dismiss any modal if present, and create the matching Third-party with the EXACT same fields:
   - Name (`name`): `{vendor}`
   - Alias Name (`name_alias`): `{idempotency_key}`
   - Capital (`capital`): `{amount:.2f}`
   - Professional ID 1 (`idprof1`): `{tax_id}`
4. Submit the form.

Step 3 — Compensating Control if Treasury Fails:
- If Step 2 (Treasury) returns HTTP 500 or fails to create/persist the Treasury record, return to Dolibarr ERP ({erp_url}/societe/list.php), search/find alias `{idempotency_key}`, open its card, click Modify/Edit, change Status to `Closed` (inactive), and Save so no orphan posted ERP record remains.

Stop and summarize whether both ERP and Treasury records succeeded or whether ERP was voided due to Treasury failure."""


async def _run_worker(args: argparse.Namespace) -> Dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[3]
    cfg = _resolve_llm_config(repo_root)
    chromium_exe = _find_chromium_executable()

    llm = ChatOpenAI(
        model=cfg["model_name"],
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        temperature=0.0,
    )
    browser = Browser(
        kind="chromium",
        headless=True,
        executable_path=chromium_exe,
        block_ip_addresses=False,
    )
    prompt = _build_task_prompt(
        erp_url=args.erp_url.rstrip("/"),
        treasury_url=args.treasury_url.rstrip("/"),
        admin_password=args.admin_password,
        idempotency_key=args.idempotency_key,
        vendor=args.vendor,
        amount=args.amount,
        tax_id=args.tax_id,
    )
    agent = Agent(
        task=prompt,
        llm=llm,
        browser=browser,
        highlight_actions=False,
        judge=False,
    )

    t0 = time.perf_counter()
    status = "error"
    steps = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    usage_raw: Dict[str, Any] = {}
    final_text = ""
    err_msg = ""

    try:
        history = await agent.run(max_steps=args.max_steps, timeout=args.timeout_s)
        status = str(getattr(history, "status", "completed") or "completed")
        steps = int(getattr(history, "steps", 0) or 0)
        usage_raw = dict(getattr(history, "usage", None) or {})
        prompt_tokens = int(usage_raw.get("input", 0) or usage_raw.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage_raw.get("output", 0) or usage_raw.get("completion_tokens", 0) or 0)
        total_tokens = int(usage_raw.get("total_tokens", 0) or (prompt_tokens + completion_tokens))
        final_text = str(getattr(history, "text", "") or "")[:600]
        if getattr(history, "error", None):
            err_msg = str(history.error)[:400]
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
    finally:
        for close_fn in (getattr(browser, "stop", None), getattr(browser, "close", None)):
            if callable(close_fn):
                try:
                    await close_fn()
                except Exception:
                    pass
                break

    latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "fault_id": args.fault_id,
        "idempotency_key": args.idempotency_key,
        "status": status,
        "steps": steps,
        "latency_ms": latency_ms,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "usage_raw": usage_raw,
        "model_name": cfg["model_name"],
        "browser_use_version": str(getattr(browser_use, "__version__", "unknown")),
        "chromium_executable": chromium_exe or "auto",
        "final_text": final_text,
        "error": err_msg,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Official browser-use SOTA Worker")
    parser.add_argument("--erp-url", required=True)
    parser.add_argument("--treasury-url", required=True)
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument("--vendor", required=True)
    parser.add_argument("--amount", type=float, required=True)
    parser.add_argument("--tax-id", required=True)
    parser.add_argument("--admin-password", required=True)
    parser.add_argument("--fault-id", required=True)
    parser.add_argument("--max-steps", type=int, default=16)
    parser.add_argument("--timeout-s", type=int, default=90)
    args = parser.parse_args()

    out = asyncio.run(_run_worker(args))
    sys.stdout.write("\nSOTA_RESULT_JSON:" + json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
