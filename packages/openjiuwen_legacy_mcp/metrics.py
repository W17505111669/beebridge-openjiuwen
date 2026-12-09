"""Prometheus /metrics 指标注册表与观测辅助工具（BeeBridge 4.0 核心可观测性）。"""
from __future__ import annotations

import re

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

REQUESTS_TOTAL = Counter(
    "beebridge_requests_total",
    "Total HTTP requests handled by BeeBridge Ops Console.",
    ["route", "method", "status"],
)

REQUEST_DURATION_SECONDS = Histogram(
    "beebridge_request_duration_seconds",
    "HTTP request latency distribution in seconds.",
    ["route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)

BROWSER_POOL_ACTIVE = Gauge(
    "beebridge_browser_pool_active",
    "Current active Playwright browser sessions per concurrency pool.",
    ["pool"],
)

SELF_HEAL_TOTAL = Counter(
    "beebridge_self_heal_total",
    "Total Conch shadow-twin self-healing attempts by outcome.",
    ["result"],
)

HITL_APPROVALS_TOTAL = Counter(
    "beebridge_hitl_approvals_total",
    "Total HITL GraphInterrupt approval lifecycle outcomes.",
    ["outcome"],
)

# Pre-initialize core series so fresh /metrics scrapes always export all 5 families cleanly.
for _pool in ("live", "twin"):
    BROWSER_POOL_ACTIVE.labels(pool=_pool).set(0)
for _heal_res in ("compiled", "fallback", "failed"):
    SELF_HEAL_TOTAL.labels(result=_heal_res)
for _hitl_res in ("approved", "rejected", "expired"):
    HITL_APPROVALS_TOTAL.labels(outcome=_hitl_res)
REQUESTS_TOTAL.labels(route="/api/health", method="GET", status="200")
REQUEST_DURATION_SECONDS.labels(route="/api/health")

_INT_ID_RE = re.compile(r"/api/approvals/[^/]+/resume")


def normalize_route_label(path: str) -> str:
    """折叠高基数动态路径参数，防止 Prometheus 时间序列基数爆炸。"""
    if _INT_ID_RE.match(path):
        return "/api/approvals/{interrupt_id}/resume"
    return path or "/"


def record_http_request(route: str, method: str, status_code: int, duration_seconds: float) -> None:
    norm_route = normalize_route_label(route)
    REQUESTS_TOTAL.labels(route=norm_route, method=method.upper(), status=str(status_code)).inc()
    REQUEST_DURATION_SECONDS.labels(route=norm_route).observe(max(0.0, float(duration_seconds)))


def set_browser_pool_active(pool: str, count: int) -> None:
    BROWSER_POOL_ACTIVE.labels(pool=pool).set(max(0, int(count)))


def record_self_heal_outcome(result: str) -> None:
    eff = result if result in {"compiled", "fallback", "failed"} else "failed"
    SELF_HEAL_TOTAL.labels(result=eff).inc()


def record_hitl_outcome(outcome: str) -> None:
    eff = outcome.lower().strip()
    if eff in {"approved", "rejected", "expired"}:
        HITL_APPROVALS_TOTAL.labels(outcome=eff).inc()


def render_prometheus_metrics() -> tuple[bytes, str]:
    """序列化当前全局 Prometheus 文本指标与标准 Content-Type。"""
    return generate_latest(), CONTENT_TYPE_LATEST
