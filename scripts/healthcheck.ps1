param(
    [string]$RedisUrl = "redis://127.0.0.1:6379/0",
    [string]$ErpUrl = "http://127.0.0.1:8101/index.php",
    [string]$FinanceUrl = "http://127.0.0.1:8102/index.php",
    [string]$ChaosUrl = "http://127.0.0.1:8103/chaos/status",
    [string]$ConsoleUrl = "http://127.0.0.1:8100/api/overview"
)

$ErrorActionPreference = "Continue"

$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
if (Test-Path $py) {
    $env:BB_HC_REDIS = $RedisUrl
    $env:BB_HC_ERP = $ErpUrl
    $env:BB_HC_FIN = $FinanceUrl
    $env:BB_HC_CHAOS = $ChaosUrl
    $env:BB_HC_CONSOLE = $ConsoleUrl
    @'
import asyncio, os, httpx, redis.asyncio as redis

async def main():
    r = redis.from_url(os.environ["BB_HC_REDIS"], decode_responses=True)
    try:
        pong = await r.ping()
        print("redis:", "OK" if pong else "FAIL")
    except Exception as exc:
        print("redis: ERR", exc)
    finally:
        await r.aclose()

    async with httpx.AsyncClient(timeout=3.0) as client:
        for name, env_k in [
            ("target-erp", "BB_HC_ERP"),
            ("target-finance", "BB_HC_FIN"),
            ("chaos-proxy", "BB_HC_CHAOS"),
            ("ops-console", "BB_HC_CONSOLE"),
        ]:
            try:
                resp = await client.get(os.environ[env_k])
                print(f"{name}: HTTP {resp.status_code}")
            except Exception as exc:
                print(f"{name}: DOWN ({exc})")

asyncio.run(main())
'@ | & $py -
}
