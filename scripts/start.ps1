$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Runtime = Join-Path $Root "runtime"
$Logs = Join-Path $Root "logs"
New-Item -ItemType Directory -Force $Runtime, $Logs | Out-Null
if (!(Test-Path $Python)) { throw "Virtual environment not found: $Python" }

# Start or adopt only the verified loopback shared API before the UI.
& (Join-Path $PSScriptRoot "api-start.ps1")

$Listener = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($Listener) {
    Write-Host "Port 8501 is already occupied (PID $($Listener.OwningProcess)). Run .\scripts\status.ps1" -ForegroundColor Yellow
    exit 1
}
$OutLog = Join-Path $Logs "streamlit.out.log"
$ErrLog = Join-Path $Logs "streamlit.err.log"
$PidFile = Join-Path $Runtime "streamlit.pid"
$Process = Start-Process -FilePath $Python -ArgumentList @("-m","streamlit","run","app.py","--server.address","127.0.0.1","--server.port","8501","--server.headless","true","--browser.gatherUsageStats","false") -WorkingDirectory $Root -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -PassThru
Set-Content -Path $PidFile -Value $Process.Id -Encoding ascii
Write-Host "Streamlit launcher started. PID: $($Process.Id)" -ForegroundColor Green

$Ready = $false
for ($i=0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    if ($Process.HasExited) { break }
    try {
        $Health = Invoke-WebRequest -Uri "http://127.0.0.1:8501/_stcore/health" -TimeoutSec 2 -UseBasicParsing
        if ($Health.StatusCode -eq 200 -and $Health.Content.Trim() -eq "ok") { $Ready=$true; break }
    } catch {}
}
if ($Ready) {
    Write-Host "Dashboard ready: http://127.0.0.1:8501" -ForegroundColor Green
    Start-Process "http://127.0.0.1:8501"
    exit 0
}

Write-Host "Dashboard startup failed. Recent logs:" -ForegroundColor Red
if (Test-Path $ErrLog) { Get-Content $ErrLog -Tail 40 }
if (Test-Path $OutLog) { Get-Content $OutLog -Tail 40 }
# Fail-safe cleanup only processes whose command line identifies this project.
$Owned = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($Root) -and $_.CommandLine -match "streamlit" -and $_.CommandLine -match "app.py" }
foreach ($p in $Owned) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
exit 1
