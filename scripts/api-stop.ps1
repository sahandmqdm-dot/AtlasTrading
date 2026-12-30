param([ValidateSet(8766,8767)][int]$Port = 8766)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$Python = (& $VenvPython -c "import sys; print(sys.base_prefix + r'\python.exe')").Trim().ToLowerInvariant()
$PidFileName = if ($Port -eq 8766) { "shared_api.pid" } else { "shared_api_$Port.pid" }
$PidFile = Join-Path $Root "runtime\$PidFileName"
$Listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if (!$Listener) {
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "Shared API is already stopped." -ForegroundColor Yellow
    return
}
if (!(Test-Path $PidFile)) { throw "Shared API PID file missing; refusing to terminate an untracked listener." }
$Raw = (Get-Content $PidFile -Raw).Trim()
if ($Raw -notmatch '^\d+$' -or [int]$Raw -ne $Listener.OwningProcess) {
    throw "PID file does not match port $Port listener; refusing to terminate."
}
$Owner = Get-CimInstance Win32_Process | Where-Object ProcessId -eq $Listener.OwningProcess | Select-Object -First 1
if (!$Owner -or !$Owner.ExecutablePath -or $Owner.ExecutablePath.ToLowerInvariant() -ne $Python -or $Owner.CommandLine -notmatch "atlas\.api\.app") {
    throw "Port $Port listener ownership is not proven; refusing to terminate."
}
Stop-Process -Id $Listener.OwningProcess -ErrorAction Stop
Start-Sleep -Milliseconds 700
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    throw "Shared API port $Port remains open after stop request."
}
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
Write-Host "Verified Atlas shared API stopped." -ForegroundColor Green
