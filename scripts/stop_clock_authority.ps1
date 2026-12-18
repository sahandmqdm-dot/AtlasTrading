$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root "runtime\state\clock_authority_runner.pid"
$Database = Join-Path $Root "runtime\clock_authority.sqlite3"
if (-not (Test-Path -LiteralPath $PidFile)) {
    [pscustomobject]@{ status = "NOT_RUNNING" }
    exit 0
}
$pidValue = 0
[void][int]::TryParse((Get-Content -LiteralPath $PidFile -Raw).Trim(), [ref]$pidValue)
if ($pidValue -le 0) {
    Remove-Item -LiteralPath $PidFile -Force
    throw "Clock Authority PID file is invalid."
}
$process = Get-CimInstance Win32_Process -Filter "ProcessId = $pidValue" -ErrorAction SilentlyContinue
if (-not $process) {
    Remove-Item -LiteralPath $PidFile -Force
    [pscustomobject]@{ status = "ALREADY_STOPPED"; pid = $pidValue }
    exit 0
}
if ($process.Name -notin @("python.exe", "pythonw.exe") -or
    $process.CommandLine -notmatch "run_clock_authority.py" -or
    $process.CommandLine -notmatch [regex]::Escape($Root) -or
    $process.CommandLine -notmatch [regex]::Escape($Database)) {
    throw "PID does not identify the Atlas Clock Authority runner and database; refusing to stop it."
}
# The Windows venv launcher can spawn a child Python process. Stop the full
# process tree so no orphan runner continues writing to the shared SQLite DB.
$kill = Start-Process -FilePath "$env:SystemRoot\System32\taskkill.exe" `
    -ArgumentList @("/PID", "$pidValue", "/T", "/F") -Wait -PassThru -NoNewWindow
Start-Sleep -Seconds 1
$remaining = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @("python.exe", "pythonw.exe") -and
    $_.CommandLine -match "run_clock_authority.py" -and
    $_.CommandLine -match [regex]::Escape($Root) -and
    $_.CommandLine -match [regex]::Escape($Database)
}
if ($remaining) {
    throw "Clock Authority process tree termination incomplete; PID file retained for investigation."
}
Remove-Item -LiteralPath $PidFile -Force
[pscustomobject]@{ status = "STOPPED"; pid = $pidValue; process_tree = $true }
