$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidFile = Join-Path $Root "runtime\streamlit.pid"

# Stop the separately verified read-only API as part of the Atlas shutdown.
& (Join-Path $PSScriptRoot "api-stop.ps1")
$Processes = @(Get-CimInstance Win32_Process)
$Listener = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if (!$Listener) {
    Write-Host "Atlas dashboard port is already closed." -ForegroundColor Yellow
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    exit 0
}
# Walk from the actual listener to its parent chain. Ownership is proven only when
# an ancestor command line contains this project's venv Python path.
$Chain = @()
$p = $Processes | Where-Object ProcessId -eq $Listener.OwningProcess | Select-Object -First 1
for ($depth=0; $p -and $depth -lt 12; $depth++) {
    $Chain += $p
    $p = $Processes | Where-Object ProcessId -eq $p.ParentProcessId | Select-Object -First 1
}
$PythonMarker = (Join-Path $Root ".venv\Scripts\python.exe").ToLowerInvariant()
$OwnershipProven = $Chain | Where-Object { $_.CommandLine -and $_.CommandLine.ToLowerInvariant().Contains($PythonMarker) }
if (!$OwnershipProven) {
    Write-Host "Port 8501 listener is not proven to belong to Atlas. Refusing to terminate it." -ForegroundColor Red
    exit 1
}
$Targets = @($Chain | Where-Object { $_.CommandLine -and $_.CommandLine -match 'streamlit' -and $_.CommandLine -match 'app.py' })
if ($Targets.Count -eq 0) {
    Write-Host "Atlas ownership is proven but no Streamlit command in chain was identified. Refusing." -ForegroundColor Red
    exit 1
}
# Terminate listener first, then its verified launcher; do not touch unrelated children.
foreach ($target in ($Targets | Sort-Object ProcessId -Descending)) {
    Stop-Process -Id $target.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 700
$StillListening = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue
if ($StillListening) {
    Write-Host "Port 8501 remains occupied. PID file retained." -ForegroundColor Red
    exit 1
}
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
Write-Host "Verified Atlas Streamlit process chain stopped." -ForegroundColor Green
