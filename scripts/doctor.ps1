$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"

Write-Host "`n========== ATLAS DOCTOR ==========" -ForegroundColor Cyan
Write-Host "Project: $Root"

if (!(Test-Path $Python)) {
    Write-Host "ERROR: Virtual environment Python not found." -ForegroundColor Red
    exit 1
}

Push-Location $Root
try {
    & $Python --version

    Write-Host "`n--- Dependency check ---" -ForegroundColor Cyan
    & $Python -m pip check

    Write-Host "`n--- Ruff ---" -ForegroundColor Cyan
    & $Python -m ruff check atlas tests app.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "`n--- Pytest ---" -ForegroundColor Cyan
    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "`n--- Configuration and safety ---" -ForegroundColor Cyan
    & $Python -c "from atlas.config import settings; from atlas.safety import live_execution_check; print('Environment:', settings.app_env); print('Market provider:', settings.market_data_provider); print('Futures provider:', settings.futures_market_data_provider); print('Dry run:', settings.dry_run); print('Live trading enabled:', settings.live_trading_enabled); print('Live execution allowed:', live_execution_check().allowed)"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "`nDOCTOR COMPLETED." -ForegroundColor Green
}
finally {
    Pop-Location
}
