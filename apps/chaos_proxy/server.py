"""Step 3：混沌改版代理 FastAPI 控制接口。"""
from __future__ import annotations

from typing import List

from fastapi import FastAPI
from pydantic import BaseModel

from apps.chaos_proxy.fault_catalog import FAULT_CATALOG, WEEKEND_UPGRADE_PRESET, ChaosState, FaultId
from apps.chaos_proxy.mutator import ChaosMutator

app = FastAPI(title="BeeBridge Chaos Proxy Control API", version="4.0.0")
_STATE = ChaosState()


class FaultToggleRequest(BaseModel):
    faults: List[FaultId]


@app.get("/chaos/status")
def get_chaos_status() -> dict:
    return {
        "active_faults": [f.value for f in _STATE.active_faults],
        "catalog_count": len(FAULT_CATALOG),
        "init_script": ChaosMutator(_STATE.active_faults).build_playwright_init_script(),
    }


@app.post("/chaos/preset/weekend_upgrade")
def enable_weekend_upgrade() -> dict:
    _STATE.active_faults = list(WEEKEND_UPGRADE_PRESET)
    return {"status": "ENABLED", "preset": "weekend_upgrade", "active_faults": [f.value for f in _STATE.active_faults]}


@app.post("/chaos/enable")
def enable_faults(req: FaultToggleRequest) -> dict:
    merged = sorted({*_STATE.active_faults, *req.faults}, key=lambda x: x.value)
    _STATE.active_faults = merged
    return {"status": "UPDATED", "active_faults": [f.value for f in _STATE.active_faults]}


@app.post("/chaos/reset")
def reset_chaos() -> dict:
    _STATE.active_faults = []
    return {"status": "RESET", "active_faults": []}


def get_active_mutator() -> ChaosMutator:
    return ChaosMutator(_STATE.active_faults)
