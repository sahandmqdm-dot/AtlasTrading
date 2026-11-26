$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Runtime = Join-Path $Root "runtime"
$Logs = Join-Path $Root "logs"

New-Item -ItemType Directory -Force $Runtime, $Logs | Out-Null

if (!(Test-Path $Python)) {
    throw "Virtual environment not found: $Python"
}

$Existing = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue
if ($Existing) {
    Write-Host "Port 8501 is already occupied. Run .\scripts\status.ps1" -ForegroundColor Yellow
    exit 1
}

$OutLog = Join-Path $Logs "streamlit.out.log"
$ErrLog = Join-Path $Logs "streamlit.err.log"
$PidFile = Join-Path $Runtime "streamlit.pid"

$Process = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "streamlit", "run", "app.py", "--server.address", "127.0.0.1", "--server.port", "8501", "--server.headless", "true") `
    -WorkingDirectory $Root `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -PassThru

Set-Content -Path $PidFile -Value $Process.Id -Encoding ascii

Write-Host "Streamlit process started. PID: $($Process.Id)" -ForegroundColor Green
Write-Host "Waiting for HTTP readiness..."

$Ready = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 1
    try {
        $Response = Invoke-WebRequest -Uri "http://127.0.0.1:8501" -TimeoutSec 2 -UseBasicParsing
        if ($Response.StatusCode -eq 200) {
            $Ready = $true
            break
        }
    }
    catch {}
}

if ($Ready) {
    Write-Host "Dashboard is ready: http://127.0.0.1:8501" -ForegroundColor Green
    Start-Process "http://127.0.0.1:8501"
}
else {
    Write-Host "Dashboard did not become ready. Recent error log:" -ForegroundColor Red
    if (Test-Path $ErrLog) { Get-Content $ErrLog -Tail 40 }
    if (Test-Path $OutLog) { Get-Content $OutLog -Tail 40 }
    exit 1
}
