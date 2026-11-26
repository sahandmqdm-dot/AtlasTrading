$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root "runtime\streamlit.pid"

if (!(Test-Path $PidFile)) {
    Write-Host "No AtlasTrading PID file found." -ForegroundColor Yellow
    exit 0
}

$SavedPid = [int](Get-Content $PidFile -Raw).Trim()
$Process = Get-CimInstance Win32_Process -Filter "ProcessId = $SavedPid" -ErrorAction SilentlyContinue

if ($Process -and $Process.CommandLine -match "streamlit" -and $Process.CommandLine -match "app.py") {
    Stop-Process -Id $SavedPid -Force
    Write-Host "AtlasTrading Streamlit stopped. PID: $SavedPid" -ForegroundColor Green
}
elseif ($Process) {
    Write-Host "PID belongs to another process. Refusing to stop it." -ForegroundColor Red
    exit 1
}
else {
    Write-Host "Streamlit process was already stopped."
}

Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
