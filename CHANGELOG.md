# Changelog

All notable changes to **BeeBridge 4.0 (`beebridge-openjiuwen`)** are documented in this file.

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
