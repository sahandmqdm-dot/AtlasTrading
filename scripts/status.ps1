$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidFile = Join-Path $Root "runtime\streamlit.pid"
Write-Host "`n========== ATLAS STATUS ==========" -ForegroundColor Cyan
$SavedPid = $null
if (Test-Path $PidFile) {
    $Raw = (Get-Content $PidFile -Raw).Trim()
    if ($Raw -match '^\d+$') { $SavedPid=[int]$Raw }
}
$Processes = @(Get-CimInstance Win32_Process)
$Listener = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($SavedPid) {
    $Saved = $Processes | Where-Object ProcessId -eq $SavedPid | Select-Object -First 1
    if ($Saved -and $Saved.CommandLine -and $Saved.CommandLine.ToLowerInvariant().Contains((Join-Path $Root ".venv\Scripts\python.exe").ToLowerInvariant())) {
        Write-Host "Saved launcher PID verified: $SavedPid" -ForegroundColor Green
    } else { Write-Host "PID file stale or not an Atlas launcher: $SavedPid" -ForegroundColor Yellow }
} else { Write-Host "PID file missing/invalid." -ForegroundColor Yellow }
if ($Listener) {
    $Chain=@();$p=$Processes|Where-Object ProcessId -eq $Listener.OwningProcess|Select-Object -First 1
    for($depth=0;$p -and $depth -lt 12;$depth++){$Chain+=$p;$p=$Processes|Where-Object ProcessId -eq $p.ParentProcessId|Select-Object -First 1}
    $PythonMarker=(Join-Path $Root ".venv\Scripts\python.exe").ToLowerInvariant()
    $Owned=$Chain|Where-Object{$_.CommandLine -and $_.CommandLine.ToLowerInvariant().Contains($PythonMarker)}
    if($Owned){Write-Host "Port 8501: VERIFIED ATLAS LISTENER (PID $($Listener.OwningProcess))" -ForegroundColor Green}
    else{Write-Host "Port 8501: occupied; Atlas ownership NOT proven" -ForegroundColor Red}
} else { Write-Host "Port 8501: CLOSED" -ForegroundColor Red }
try {
    $Health=Invoke-WebRequest -Uri "http://127.0.0.1:8501/_stcore/health" -TimeoutSec 5 -UseBasicParsing
    if($Health.StatusCode -eq 200 -and $Health.Content.Trim() -eq "ok"){Write-Host "Streamlit health: OK (200/ok)" -ForegroundColor Green}
    else{Write-Host "Streamlit health: unexpected response" -ForegroundColor Red}
} catch {Write-Host "Streamlit health: UNAVAILABLE" -ForegroundColor Red}
try {
    $Response=Invoke-WebRequest -Uri "http://127.0.0.1:8010/api/v1/health" -TimeoutSec 3 -UseBasicParsing
    Write-Host "ChartAnalyzer health: $($Response.StatusCode)"
} catch {Write-Host "ChartAnalyzer API health: unavailable/route unknown" -ForegroundColor Yellow}
try {
    $ApiHealth = Invoke-RestMethod -Uri "http://127.0.0.1:8766/api/v1/health" -TimeoutSec 3
    if ($ApiHealth.service -eq "atlas-shared-api" -and $ApiHealth.dry_run -eq $true -and $ApiHealth.live_trading_enabled -eq $false) {
        Write-Host "Atlas shared API: OK (loopback / read-only / DRY_RUN)" -ForegroundColor Green
    } else {
        Write-Host "Atlas shared API: unexpected safety response" -ForegroundColor Red
    }
} catch {
    Write-Host "Atlas shared API: unavailable" -ForegroundColor Yellow
}
