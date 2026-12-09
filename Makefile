.PHONY: install up-target test bench bench-4 e2e console chaos mcp pack-submission

install:
	pip install -e ".[full,dev]"
	playwright install chromium

up-target:
	docker compose up -d
	bash scripts/healthcheck.sh

test:
	pytest tests/ -v --timeout=120

bench:
	python benchmarks/legacyui_chaosbench/run_bench.py --orders 3

bench-4:
	python benchmarks/legacyui_chaosbench/run_4_baselines.py --orders 3

e2e:
	python scripts/verify_e2e_demo.py

console:
	uvicorn apps.ops_console.backend.api:app --host 127.0.0.1 --port 8100 --env-file .env

chaos:
	uvicorn apps.chaos_proxy.server:app --host 127.0.0.1 --port 8103

mcp:
	python -m packages.openjiuwen_legacy_mcp.mcp_server --transport streamable-http --host 127.0.0.1 --port 8120

pack-submission:
	python scripts/pack_submission.py

install-locked:
	pip install -r requirements.lock && pip install --no-deps -e .
