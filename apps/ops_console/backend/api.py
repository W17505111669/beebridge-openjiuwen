"""Step 18 & Step 19：蜂桥 4.0 控制面真实事件流后端 API（对接断点审批、审计账本与混沌开关）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from apps.chaos_proxy.server import enable_weekend_upgrade, get_chaos_status, reset_chaos
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.swarm_agents.swarmflow_entry import load_swarm_topology

RUNTIME_DIR = Path(__file__).resolve().parent / ".runtime"
CHECKPOINTER = PersistentInterruptCheckpointer(RUNTIME_DIR / "interrupts.json")
LEDGER = AuditLedger(RUNTIME_DIR / "audit_ledger.json")
FRONTEND_HTML = Path(__file__).resolve().parents[1] / "frontend" / "index.html"

app = FastAPI(title="BeeBridge 4.0 Ops Console API", version="4.0.0")


class ResumeRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    approver_id: str = "ops_duty_lead"
    comment: str = ""


@app.get("/", response_class=HTMLResponse)
def serve_studio_ui() -> str:
    if FRONTEND_HTML.exists():
        return FRONTEND_HTML.read_text(encoding="utf-8")
    return "<h1>BeeBridge 4.0 Ops Console API Running</h1>"


@app.get("/api/overview")
def get_overview() -> Dict[str, Any]:
    bundles = LEDGER.list_bundles()
    pending = CHECKPOINTER.list_pending()
    topo = load_swarm_topology()
    return {
        "total_runs": len(bundles),
        "pending_approvals": len(pending),
        "audit_chain_valid": LEDGER.verify_audit_chain(),
        "swarm_roles": list(topo["roles"].keys()),
        "token_budget": topo["token_budget"],
        "chaos": get_chaos_status(),
    }


@app.get("/api/approvals")
def list_approvals() -> Dict[str, List[Dict[str, Any]]]:
    return {"items": [p.dict() for p in CHECKPOINTER.list_pending()]}


@app.post("/api/approvals/{interrupt_id}/resume")
def resume_approval(interrupt_id: str, req: ResumeRequest) -> Dict[str, Any]:
    try:
        rec = CHECKPOINTER.resume_from_interrupt(interrupt_id, req.decision, req.approver_id, req.comment)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": rec.status, "interrupt": rec.dict()}


@app.get("/api/audit/verify")
def verify_audit() -> Dict[str, Any]:
    return {"valid": LEDGER.verify_audit_chain(), "count": len(LEDGER.list_bundles())}


@app.post("/api/chaos/preset/weekend")
def toggle_weekend_chaos() -> Dict[str, Any]:
    return enable_weekend_upgrade()


@app.post("/api/chaos/reset")
def clear_chaos() -> Dict[str, Any]:
    return reset_chaos()
