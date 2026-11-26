$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root "runtime\streamlit.pid"

Write-Host "`n========== ATLAS STATUS ==========" -ForegroundColor Cyan

if (Test-Path $PidFile) {
    $SavedPid = [int](Get-Content $PidFile -Raw).Trim()
    $Process = Get-Process -Id $SavedPid -ErrorAction SilentlyContinue
    if ($Process) {
        Write-Host "Saved process: RUNNING (PID $SavedPid)" -ForegroundColor Green
    }
    else {
        Write-Host "Saved process: NOT RUNNING" -ForegroundColor Yellow
    }
}
else {
    Write-Host "PID file: not found"
}

$Listener = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1

if ($Listener) {
    Write-Host "Port 8501: LISTENING (PID $($Listener.OwningProcess))" -ForegroundColor Green
}
else {
    Write-Host "Port 8501: CLOSED" -ForegroundColor Red
}

try {
    $Response = Invoke-WebRequest -Uri "http://127.0.0.1:8501" -TimeoutSec 5 -UseBasicParsing
    Write-Host "Dashboard HTTP: $($Response.StatusCode)" -ForegroundColor Green
}
catch {
    Write-Host "Dashboard HTTP: UNAVAILABLE" -ForegroundColor Red
}

try {
    $Response = Invoke-WebRequest -Uri "http://127.0.0.1:8000" -TimeoutSec 3 -UseBasicParsing
    Write-Host "ChartAnalyzer HTTP: $($Response.StatusCode)"
}
catch {
    Write-Host "ChartAnalyzer HTTP: UNAVAILABLE" -ForegroundColor Yellow
}
