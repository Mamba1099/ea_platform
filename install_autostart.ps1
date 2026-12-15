# Makes GoldSync start by itself when you sign in to Windows, hidden in the background:
#   1. "GoldSync backend": the API + website (start_server.ps1)
#   2. "GoldSync MT5": MetaTrader 5, minimized, 40 s later (skipped if it is already running)
# Run once:   powershell -ExecutionPolicy Bypass -File install_autostart.ps1
# Remove:     powershell -ExecutionPolicy Bypass -File install_autostart.ps1 -Remove
# They run while you are signed in (MT5 is a desktop program). The bot still starts STOPPED after every restart.
param([switch]$Remove)
$names = "GoldSync backend", "GoldSync MT5"
if ($Remove) {
    foreach ($n in $names) { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }
    Write-Host "Removed the GoldSync start-up tasks."; exit
}
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

$a1 = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $PSScriptRoot `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSScriptRoot\start_server.ps1`""
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $user
Register-ScheduledTask -TaskName $names[0] -Action $a1 -Trigger $t1 -Settings $settings -Principal $principal `
    -Description "GoldSync API and website (hidden)" -Force | Out-Null

$mt5 = "C:\Program Files\MetaTrader 5\terminal64.exe"
if (Test-Path $mt5) {
    $cmd = "if (-not (Get-Process terminal64 -ErrorAction SilentlyContinue)) { Start-Process '$mt5' -WindowStyle Minimized }"
    $a2 = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -Command `"$cmd`""
    $t2 = New-ScheduledTaskTrigger -AtLogOn -User $user; $t2.Delay = "PT40S"
    Register-ScheduledTask -TaskName $names[1] -Action $a2 -Trigger $t2 -Settings $settings -Principal $principal `
        -Description "Start MetaTrader 5 minimized" -Force | Out-Null
} else { Write-Host "MetaTrader 5 not found at $mt5, skipped that task." -ForegroundColor Yellow }
Write-Host "Done. Both start when you sign in. Check:  Get-ScheduledTask -TaskName 'GoldSync*'"
