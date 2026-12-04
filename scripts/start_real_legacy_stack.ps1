param(
    [string]$Distro = "Ubuntu-22.04"
)

$ErrorActionPreference = "Stop"
Write-Host "[BeeBridge] Starting real open-source legacy stack (Redis 7 + MariaDB 10.11 + Dual Dolibarr ERP/Treasury)..."

$shWin = (Resolve-Path (Join-Path $PSScriptRoot "start_real_legacy_stack.sh")).Path
# Ensure LF line endings for bash
$content = [IO.File]::ReadAllText($shWin) -replace "`r`n", "`n"
[IO.File]::WriteAllText($shWin, $content, [System.Text.UTF8Encoding]::new($false))

$shWsl = wsl -d $Distro -- wslpath -a ($shWin -replace "\\", "/")
$shWsl = ($shWsl | Out-String).Trim()
wsl -d $Distro -- bash $shWsl

$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
if (Test-Path $py) {
    @'
import time, httpx

for name, url in [("Dolibarr ERP", "http://127.0.0.1:8101/index.php"), ("Dolibarr Treasury", "http://127.0.0.1:8102/index.php")]:
    deadline = time.time() + 240.0
    ready = False
    while time.time() < deadline:
        try:
            r = httpx.get(url, timeout=5.0, follow_redirects=True)
            if r.status_code == 200 and ('name="username"' in r.text or 'id="username"' in r.text) and "install.lock" not in r.text.lower():
                print(f"[BeeBridge] {name} READY at {url} (len={len(r.text)})")
                ready = True
                break
        except Exception:
            pass
        time.sleep(3.0)
    if not ready:
        raise RuntimeError(f"{name} did not become ready within 240s")
'@ | & $py -
}
