#!/usr/bin/env bash
set -euo pipefail

echo "[BeeBridge] Healthcheck starting..."
redis-cli -h "${REDIS_HOST:-127.0.0.1}" -p "${REDIS_PORT:-6379}" ping >/dev/null && echo "redis: OK"

for svc in \
  "target-erp|http://127.0.0.1:8101/health" \
  "target-finance|http://127.0.0.1:8102/health" \
  "chaos-proxy|http://127.0.0.1:8103/chaos/status" \
  "expense-portal|http://127.0.0.1:8104/health" \
  "ops-console|http://127.0.0.1:8100/api/health"; do
  name="${svc%%|*}"
  url="${svc#*|}"
  code=$(curl -s -o /dev/null -w "%{http_code}" "$url" || echo "000")
  echo "$name: HTTP $code"
done
