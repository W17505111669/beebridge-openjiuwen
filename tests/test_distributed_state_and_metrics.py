"""Stage 2 tests: Redis Lua rate limiter, SET NX PX lock, Pub/Sub event bus, Prometheus /metrics & SQLite migrations."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import redis.exceptions
from fastapi.testclient import TestClient

from apps.legacy_expense_portal import server as exp_server
from apps.ops_console.backend import api as ops_api
from apps.ops_console.backend.event_bus import ConsoleEventBus
from packages.openjiuwen_legacy_mcp.distributed_state import (
    DistributedIdempotencyLock,
    DistributedRateLimiter,
    IdempotencyConflictError,
)
from packages.openjiuwen_legacy_mcp.metrics import (
    record_hitl_outcome,
    record_self_heal_outcome,
    set_browser_pool_active,
)


class _FakeSyncRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str]] = []
        self._counts: dict[str, int] = {}

    def eval(self, script: str, numkeys: int, key: str, now_ms: str, window_ms: str, limit: str, member: str):
        if self.fail:
            raise redis.exceptions.ConnectionError("Simulated Redis outage")
        self.calls.append((key, member))
        cnt = self._counts.get(key, 0) + 1
        if cnt > int(limit):
            return [0, 12]
        self._counts[key] = cnt
        return [1, 0]

    def scan_iter(self, match: str = ""):
        return list(self._counts.keys())

    def delete(self, *keys: str) -> int:
        for k in keys:
            self._counts.pop(k, None)
        return len(keys)


class _FakeAsyncRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self._locks: dict[str, str] = {}
        self.published: list[tuple[str, str]] = []

    async def set(self, key: str, value: str, *, nx: bool = False, px: int = 1000) -> bool:
        if self.fail:
            raise redis.exceptions.ConnectionError("Simulated async Redis outage")
        if nx and key in self._locks:
            return False
        self._locks[key] = value
        return True

    async def eval(self, script: str, numkeys: int, key: str, token: str) -> int:
        if self.fail:
            raise redis.exceptions.ConnectionError("Simulated async Redis outage")
        if self._locks.get(key) == token:
            self._locks.pop(key, None)
            return 1
        return 0

    async def publish(self, channel: str, payload: str) -> int:
        if self.fail:
            raise redis.exceptions.ConnectionError("Simulated pubsub outage")
        self.published.append((channel, payload))
        return 1

    async def aclose(self) -> None:
        return None


def test_distributed_rate_limiter_redis_lua_and_graceful_fallback(caplog: pytest.LogCaptureFixture) -> None:
    fake_cli = _FakeSyncRedis(fail=False)
    limiter = DistributedRateLimiter(redis_url="redis://127.0.0.1:6379/0", window_seconds=60.0, redis_client=fake_cli)
    assert limiter.check("10.0.0.1", limit=2, now=1000.0) == (True, 0)
    assert limiter.last_backend_mode == "redis"
    assert limiter.check("10.0.0.1", limit=2, now=1001.0) == (True, 0)
    assert limiter.check("10.0.0.1", limit=2, now=1002.0) == (False, 12)
    limiter.reset()
    assert limiter.check("10.0.0.1", limit=2, now=1003.0) == (True, 0)

    # Simulate Redis outage -> graceful fallback with warning log
    fake_bad = _FakeSyncRedis(fail=True)
    fb_limiter = DistributedRateLimiter(redis_url="redis://127.0.0.1:6379/0", window_seconds=60.0, redis_client=fake_bad)
    with caplog.at_level(logging.WARNING):
        assert fb_limiter.check("10.0.0.2", limit=1, now=2000.0) == (True, 0)
        assert fb_limiter.last_backend_mode == "memory_fallback"
        assert fb_limiter.check("10.0.0.2", limit=1, now=2001.0)[0] is False
    assert "falling back to in-memory limiter" in caplog.text


def test_distributed_idempotency_lock_conflict_and_offline_fallback(caplog: pytest.LogCaptureFixture) -> None:
    async def _run() -> None:
        fake_async = _FakeAsyncRedis(fail=False)
        lock_provider = DistributedIdempotencyLock(redis_url="redis://fake", async_client=fake_async)
        # Pre-hold lock externally as if held by a peer replica
        await fake_async.set("beebridge:lock:K-DUP-1", "other-replica", nx=True, px=30_000)

        with pytest.raises(IdempotencyConflictError):
            async with lock_provider.acquire("K-DUP-1", ttl_ms=30_000, wait_timeout=0.05):
                pass

        # Releasing peer key allows clean acquisition & Lua unlock
        await fake_async.eval("", 1, "beebridge:lock:K-DUP-1", "other-replica")
        async with lock_provider.acquire("K-DUP-1", ttl_ms=30_000, wait_timeout=0.5):
            assert "beebridge:lock:K-DUP-1" in fake_async._locks
            assert lock_provider.last_backend_mode == "redis"
        assert "beebridge:lock:K-DUP-1" not in fake_async._locks

        # Redis offline gracefully degrades to in-memory lock without crashing
        bad_provider = DistributedIdempotencyLock(redis_url="redis://down", async_client=_FakeAsyncRedis(fail=True))
        with caplog.at_level(logging.WARNING):
            async with bad_provider.acquire("K-FALLBACK-1", wait_timeout=1.0):
                assert bad_provider.last_backend_mode == "memory_fallback"

    asyncio.run(_run())
    assert "falling back to in-process lock" in caplog.text


def test_mcp_trigger_returns_409_on_idempotency_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "test_key_409_check")
    from apps.ops_console.backend import execution_service as svc

    async def _raise_conflict(req: Any):
        raise IdempotencyConflictError("Idempotency key 'K-409' is already locked in Redis")

    monkeypatch.setattr(svc, "_run_trigger_via_engine", _raise_conflict)
    client = TestClient(ops_api.app)
    resp = client.post(
        "/api/mcp/trigger",
        json={"idempotency_key": "K-409", "vendor": "ConflictVendor", "amount": 1200.0},
        headers={"X-API-Key": "test_key_409_check"},
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["error_code"] == "IDEMPOTENCY_CONFLICT"


def test_event_bus_redis_pubsub_and_offline_degradation(caplog: pytest.LogCaptureFixture) -> None:
    async def _run() -> None:
        fake_pub = _FakeAsyncRedis(fail=False)
        bus = ConsoleEventBus(max_history=20, redis_url="redis://fake")
        bus._redis_pub_client = fake_pub
        await bus.publish("run_completed", {"run_id": "r-ps-1", "prompt_tokens": 10})
        assert len(fake_pub.published) == 1
        assert bus.last_pubsub_mode == "redis_pubsub"

        bad_bus = ConsoleEventBus(max_history=20, redis_url="redis://down")
        bad_bus._redis_pub_client = _FakeAsyncRedis(fail=True)
        with caplog.at_level(logging.WARNING):
            await bad_bus.publish("run_started", {"run_id": "r-ps-2"})
        assert bad_bus.last_pubsub_mode == "memory_fallback"
        assert len(bad_bus.history) == 1

    asyncio.run(_run())
    assert "degraded to local in-memory WebSocket bus" in caplog.text


def test_prometheus_metrics_endpoint_exposes_all_five_series() -> None:
    set_browser_pool_active("live", 1)
    record_self_heal_outcome("compiled")
    record_hitl_outcome("approved")
    set_browser_pool_active("live", 0)

    client = TestClient(ops_api.app)
    client.get("/api/health")
    resp = client.get("/metrics")
    assert resp.status_code == 200
    body = resp.text
    for metric_name in (
        "beebridge_requests_total",
        "beebridge_request_duration_seconds",
        "beebridge_browser_pool_active",
        "beebridge_self_heal_total",
        "beebridge_hitl_approvals_total",
    ):
        assert metric_name in body, f"Missing Prometheus metric: {metric_name}"


def test_expense_portal_sqlite_migrations_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "exp_migrated.db"
    monkeypatch.setenv("EXPENSE_DB_PATH", str(db_file))
    conn = exp_server._connect(db_file)
    try:
        rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
        assert [r[0] for r in rows] == ["001_init.sql"]
        # Re-running migrations manually must be strictly idempotent
        second_pass = exp_server.run_migrations(conn)
        assert second_pass == []
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"schema_migrations", "expense_tickets", "expense_sessions"}.issubset(tables)
    finally:
        conn.close()
        assert isinstance(sqlite3.sqlite_version, str)
