# Changelog

All notable changes to **BeeBridge 4.0 (`beebridge-openjiuwen`)** are documented in this file.

## [4.0.3] - 2026-12-09
### Added
- **Upstream PR Patch Bundles & Agentic Hub Readiness**: Added ready-to-submit upstream patches/tests (`docs/upstream_prs/agent-core-3358`, `agent-core-3359`, `jiuwenswarm-14405`), `docs/agentichub_publish_guide.md`, and `scripts/verify_ecosystem_links.py`.
- **Distributed State & Prometheus `/metrics`**: Added `packages/openjiuwen_legacy_mcp/distributed_state.py` (Redis Lua sliding-window rate limiter, `SET NX PX` idempotency lock with `409 IDEMPOTENCY_CONFLICT`, Redis Pub/Sub event bus, and structured-warning in-memory fallback) and `packages/openjiuwen_legacy_mcp/metrics.py` (`GET /metrics` exporting `beebridge_requests_total`, `beebridge_request_duration_seconds`, `beebridge_browser_pool_active`, `beebridge_self_heal_total`, `beebridge_hitl_approvals_total`).
- **SQLite Schema Versioning & DOM Profile Auto-Discovery**: Extracted Expense Portal DDL into `apps/legacy_expense_portal/migrations/001_init.sql` + `schema_migrations`, and delivered `beebridge profile-init` CLI (`packages/openjiuwen_legacy_mcp/profile_generator.py`, `scripts/generate_profile.py`).
- **Expanded External SOTA (60 Orders, F01–F12)**: Extended `apps/chaos_proxy/http_reverse_proxy.py` and `benchmarks/legacyui_chaosbench/run_external_sota.py` to all 12 faults (30/group = 60 total with P50/P95): `BeeBridge-4.0` achieved `100.0%` safe closure (`70.0%` posted, `0` dirty ledgers, `1,424.4` avg tokens `-95.2%`, `7,938.8 ms` `9.7x` speedup, P95 `19,443.4 ms`) vs `browser-use==1.0.9` (`26.7%` safe closure, `0.0%` posted, `1` dirty ledger, `29,972.7` avg tokens, `76,932.3 ms`, P95 `90,772.4 ms`).

## [4.0.2] - 2026-12-09
### Added
- **Reproducible Build & Supply Chain**: Added pinned `requirements.lock`, pinned `dolibarr/dolibarr:24.0.3` in `docker-compose.yml` (matching verified running containers), full Apache-2.0 `LICENSE` checks, non-root `appuser` in `Dockerfile`, and `install-locked` target in `Makefile`.
- **CI Quality Gate**: Added `.github/workflows/ci.yml` with `ruff`, `mypy`, `pytest`, `pack_submission.py`, and `pip-audit`, plus `[tool.ruff]` / `[tool.mypy]` in `pyproject.toml`.
- **Observability**: Added `packages/openjiuwen_legacy_mcp/logging_config.py` with single-line JSON structured logging and `X-Trace-Id` HTTP middleware propagation.
- **Architecture & Docs**: Split `apps/ops_console/backend/api.py` into domain routers (`routers/approvals.py`, `routers/profiles.py`, `routers/scenarios.py`, `routers/telemetry.py`), eliminated all `packages/ -> apps/` reverse imports, and added root `DESIGN.md` and `CHANGELOG.md`.
- **Verification**: Re-ran 240-order ChaosBench ablation (`100.0%` closure, `712.6` avg tokens `-96.6%`, `0` dirty ledgers) and 30-min soak test (`1821.84s`, `1,082` reqs, `0` errors, full-table `466/466` symmetry `True`, `0` residual Chromium) on the L4 codebase.

### Changed
- Upgraded `Tier2MultimodalHealer` retry loop to exponential backoff with Full Jitter.
- Extended `BEEBRIDGE_ENV=production` fail-fast validation to reject default `DOLIBARR_ADMIN_PASSWORD`, `MARIADB_PASSWORD`, and `EXPENSE_PORTAL_PASSWORD`.
- Replaced all 26 remaining silent `except ...: pass` blocks and `swarmflow_entry.py` `print()` calls with structured logger calls.

## [4.0.1] - 2026-12-08
### Added
- Strict business input validation (`HTTP 422`) on `POST /api/mcp/trigger` and `POST /expense/submit`.
- SSRF & URL scheme allowlist validation on `TargetSystemProfile`.
- Maker-Checker RBAC (`OPS_APPROVER_API_KEY`, `403 MAKER_CHECKER_FORBIDDEN`) and HITL TTL expiration (`HITL_APPROVAL_TTL_SEC`, `410 INTERRUPT_EXPIRED`).
- Offline graceful fallback (`HTTP 200`) for `/api/overview`, `/api/approvals`, and `/api/demo/reset`, plus `?summary_only=true` on `/api/benchmarks`.

## [4.0.0] - 2026-12-04
### Added
- Initial BeeBridge 4.0 release with 6-role WorkSwarm orchestration, Conch offline ShadowTwinSandbox, JIT 0-Token skill compiler, Redis 7 AOF Checkpointer, 12-fault ChaosBench, and dual heterogeneous targets (Dolibarr + Legacy Expense Portal).
