.PHONY: install up-target test bench e2e pack-submission

install:
	pip install -e ".[full,dev]"
	playwright install chromium

up-target:
	docker compose up -d
	bash scripts/healthcheck.sh

test:
	python3 -m unittest discover -s tests -v

bench:
	python3 benchmarks/legacyui_chaosbench/run_bench.py

e2e:
	python3 scripts/verify_e2e_demo.py

pack-submission:
	python3 scripts/pack_submission.py
