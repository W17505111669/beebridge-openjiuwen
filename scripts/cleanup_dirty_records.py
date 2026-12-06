"""清理 MariaDB doli_erp / doli_treasury 中的历史测试脏数据，保证双库账目纯净一致。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)

DEFAULT_TEST_PREFIXES: tuple[str, ...] = (
    "M1-",
    "M2-",
    "M3-",
    "M4-",
    "M5-",
    "CB-",
    "SMOKE-",
    "SWARM-",
    "SAGA-",
    "RECON-",
    "TWIN-",
    "SCN-",
    "UI-",
    "ORC-",
    "DIAG-",
    "SOAK-",
    "EXP-",
    "DEMO-",
    "BENCH-",
)


def cleanup_expense_portal_records(
    prefixes: Sequence[str] = DEFAULT_TEST_PREFIXES,
    *,
    dry_run: bool = False,
) -> dict:
    """清理第二异构老系统 Legacy Expense Portal SQLite 中的测试与压测脏数据。"""
    import sqlite3
    from apps.legacy_expense_portal.server import get_db_path

    db_path = get_db_path()
    if not db_path.exists():
        return {"available": False, "before": 0, "matched": 0, "deleted": 0, "after": 0}
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT ticket_no FROM expense_tickets").fetchall()
        matched = [
            str(r["ticket_no"])
            for r in rows
            if any(str(r["ticket_no"]).startswith(p) for p in prefixes)
        ]
        deleted = 0
        if not dry_run and matched:
            placeholders = ",".join("?" for _ in matched)
            cur = conn.execute(f"DELETE FROM expense_tickets WHERE ticket_no IN ({placeholders})", tuple(matched))
            conn.commit()
            deleted = int(cur.rowcount or 0)
        after = conn.execute("SELECT COUNT(*) FROM expense_tickets").fetchone()[0]
        return {
            "available": True,
            "before": len(rows),
            "matched": len(matched),
            "deleted": deleted,
            "after": int(after),
        }
    finally:
        conn.close()


def cleanup_dirty_records(
    prefixes: Sequence[str] = DEFAULT_TEST_PREFIXES,
    *,
    dry_run: bool = False,
) -> dict:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    before_erp = query_dolibarr_records(ERP_DB_NAME, limit=None)
    before_fin = query_dolibarr_records(TREASURY_DB_NAME, limit=None)

    matched_erp = [
        str(r["idempotency_key"])
        for r in before_erp
        if any(str(r.get("idempotency_key", "")).startswith(p) for p in prefixes)
    ]
    matched_fin = [
        str(r["idempotency_key"])
        for r in before_fin
        if any(str(r.get("idempotency_key", "")).startswith(p) for p in prefixes)
    ]

    deleted_erp = 0
    deleted_fin = 0
    if not dry_run:
        if matched_erp:
            deleted_erp = delete_dolibarr_test_records(matched_erp, ERP_DB_NAME)
        if matched_fin:
            deleted_fin = delete_dolibarr_test_records(matched_fin, TREASURY_DB_NAME)

    after_erp = query_dolibarr_records(ERP_DB_NAME, limit=None)
    after_fin = query_dolibarr_records(TREASURY_DB_NAME, limit=None)

    erp_posted = {r["idempotency_key"]: r["amount"] for r in after_erp if r["status"] == "POSTED"}
    fin_posted = {r["idempotency_key"]: r["amount"] for r in after_fin if r["status"] == "POSTED"}

    return {
        "dry_run": dry_run,
        "prefixes": list(prefixes),
        "before_counts": {"erp": len(before_erp), "treasury": len(before_fin)},
        "matched_test_counts": {"erp": len(matched_erp), "treasury": len(matched_fin)},
        "deleted_counts": {"erp": deleted_erp, "treasury": deleted_fin},
        "after_counts": {"erp": len(after_erp), "treasury": len(after_fin)},
        "dual_db_posted_balanced": erp_posted == fin_posted,
    }


if __name__ == "__main__":
    import json

    parser = argparse.ArgumentParser(description="Clean leftover test/dirty records from Dolibarr ERP & Treasury.")
    parser.add_argument(
        "--prefixes",
        default=",".join(DEFAULT_TEST_PREFIXES),
        help="Comma-separated idempotency_key prefixes to remove",
    )
    parser.add_argument("--dry-run", action="store_true", help="Inspect matching test rows without deleting")
    args = parser.parse_args()
    pfx = [p.strip() for p in str(args.prefixes).split(",") if p.strip()]
    summary = cleanup_dirty_records(pfx, dry_run=args.dry_run)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
