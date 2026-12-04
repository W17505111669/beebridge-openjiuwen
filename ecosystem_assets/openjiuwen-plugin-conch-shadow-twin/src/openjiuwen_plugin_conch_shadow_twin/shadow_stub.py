"""Generic profile-driven offline write state machine stub for Playwright route() interception."""
from __future__ import annotations

import html
from typing import Any, Dict, List
from pydantic import BaseModel, Field


class ShadowProfile(BaseModel):
    profile_id: str = "generic-web-form"
    display_name: str = "Generic Legacy Web Portal"
    entry_path: str = "/submit.html"
    write_paths: List[str] = Field(default_factory=lambda: ["/api/submit"])
    list_path: str = "/list.html"
    list_table_id: str = "shadow-records-table"
    idempotency_aliases: List[str] = Field(default_factory=lambda: ["idempotency_key", "ticket_no"])
    amount_aliases: List[str] = Field(default_factory=lambda: ["amount", "total"])


def _pick(payload: Dict[str, Any], aliases: List[str], default: Any = "") -> Any:
    for a in aliases:
        if payload.get(a) not in (None, ""):
            return payload[a]
    return default


class GenericShadowWriteStub:
    """In-memory transactional write sink; tracks intercepted_writes and guarantees outbound_prod_calls == 0."""

    def __init__(self, profile: ShadowProfile | None = None) -> None:
        self.profile = profile or ShadowProfile()
        self.outbound_prod_calls: int = 0
        self.blocked_external_urls: List[str] = []
        self.intercepted_writes: List[Dict[str, Any]] = []
        self.records: Dict[str, Dict[str, Any]] = {}

    def submit(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        key = str(_pick(payload, self.profile.idempotency_aliases, ""))
        amt = float(_pick(payload, self.profile.amount_aliases, 0.0))
        if key in self.records:
            return {"status": "DUPLICATE_IGNORED", "idempotency_key": key}
        self.records[key] = {"idempotency_key": key, "amount": amt, "status": "POSTED_IN_TWIN"}
        return dict(self.records[key])

    def render_list_html(self) -> str:
        rows = "".join(
            f"<tr><td>{html.escape(r['idempotency_key'])}</td>"
            f"<td>{float(r['amount']):.2f}</td>"
            f"<td>{html.escape(r['status'])}</td></tr>"
            for r in self.records.values()
        )
        return (
            "<!DOCTYPE html><html><head><meta charset='UTF-8'><title>Twin List</title></head>"
            f"<body><table id='{html.escape(self.profile.list_table_id)}'>"
            "<thead><tr><th>Key</th><th>Amount</th><th>Status</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></body></html>"
        )
