# Runs GoldSync for everyday use: the API and the built website on ONE port, reachable only from this PC.
# Tailscale Serve (see SETUP_TAILSCALE.md) publishes it privately to your own devices over HTTPS.
# - Output goes to logs\server.log (and the console, when you run it by hand).
# - If the server ever crashes it is started again after 5 seconds.
# - No --reload: that is for development. After changing code, restart it (see RESTART below).
# RESTART:  Stop-ScheduledTask "GoldSync backend"; Start-ScheduledTask "GoldSync backend"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path logs | Out-Null
$log = Join-Path $PSScriptRoot "logs\server.log"
if ((Test-Path $log) -and ((Get-Item $log).Length -gt 5MB)) { Move-Item $log "$log.1" -Force }   # keep two files at most
if (-not (Test-Path "frontend\dist\index.html")) {
    Write-Host "The website is not built yet. Run:  cd frontend; pnpm build" -ForegroundColor Yellow
}
while ($true) {
    "[$(Get-Date -Format 's')] starting server" | Tee-Object -FilePath $log -Append
    & "$PSScriptRoot\venv\Scripts\python.exe" -u -m uvicorn main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1 2>&1 |
        ForEach-Object { $_.ToString() } | Tee-Object -FilePath $log -Append
    "[$(Get-Date -Format 's')] server stopped, restarting in 5 s" | Tee-Object -FilePath $log -Append
    Start-Sleep -Seconds 5
}
