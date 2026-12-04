param(
    [string]$Distro = "Ubuntu-22.04",
    [string]$ContainerName = "beebridge-redis",
    [int]$Port = 6379
)

$ErrorActionPreference = "Stop"

Write-Host "[BeeBridge] Checking WSL2 Docker Redis 7 ($ContainerName)..."

# Ensure WSL2 stays alive across Windows commands by keeping a single lightweight sleep process if needed
$hasKeepalive = wsl -d $Distro -- bash -lc "pgrep -f 'beebridge-wsl-keepalive' >/dev/null && echo YES || echo NO"
if (($hasKeepalive | Out-String).Trim() -ne "YES") {
    Start-Process -FilePath "wsl.exe" -ArgumentList "-d", $Distro, "--", "bash", "-c", "exec -a beebridge-wsl-keepalive sleep 86400" -WindowStyle Hidden
    Start-Sleep -Milliseconds 600
}

$state = wsl -d $Distro -- bash -lc "docker inspect -f '{{.State.Running}}' $ContainerName 2>/dev/null || echo MISSING"
$state = ($state | Out-String).Trim()

if ($state -eq "true") {
    Write-Host "[BeeBridge] Container '$ContainerName' is already running."
} elseif ($state -eq "false") {
    Write-Host "[BeeBridge] Starting existing container '$ContainerName'..."
    wsl -d $Distro -- bash -lc "docker update --restart unless-stopped $ContainerName >/dev/null 2>&1 || true; docker start $ContainerName" | Out-Null
} else {
    Write-Host "[BeeBridge] Creating and starting '$ContainerName' (redis:7-alpine with AOF)..."
    wsl -d $Distro -- bash -lc "docker run -d --name $ContainerName --restart unless-stopped -p ${Port}:6379 -v beebridge-redis-data:/data redis:7-alpine redis-server --appendonly yes" | Out-Null
}

$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
if (Test-Path $py) {
    $env:BEEBRIDGE_REDIS_PORT = "$Port"
    @'
import asyncio, os, redis.asyncio as redis

async def check():
    port = os.environ.get("BEEBRIDGE_REDIS_PORT", "6379")
    r = redis.from_url(f"redis://127.0.0.1:{port}/0", decode_responses=True)
    pong = await r.ping()
    info = await r.info("server")
    aof = await r.config_get("appendonly")
    await r.aclose()
    ver = info.get("redis_version")
    aof_val = aof.get("appendonly")
    print(f"[BeeBridge] Redis PING={pong}, version={ver}, appendonly={aof_val}")

asyncio.run(check())
'@ | & $py -
} else {
    Write-Host "[BeeBridge] .venv python not found yet; Redis container started on 127.0.0.1:${Port}."
}
