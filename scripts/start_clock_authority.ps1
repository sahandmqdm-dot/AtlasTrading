$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$PidFile = Join-Path $Root "runtime\state\clock_authority_runner.pid"
$Database = Join-Path $Root "runtime\clock_authority.sqlite3"
$LogDir = Join-Path $Root "runtime\logs"
$StdoutLog = Join-Path $LogDir "clock-authority.stdout.log"
$StderrLog = Join-Path $LogDir "clock-authority.stderr.log"

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Atlas virtual-environment Python was not found."
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $PidFile), $LogDir | Out-Null

if (Test-Path -LiteralPath $PidFile) {
    $existingPid = 0
    [void][int]::TryParse((Get-Content -LiteralPath $PidFile -Raw).Trim(), [ref]$existingPid)
    if ($existingPid -gt 0) {
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $existingPid" -ErrorAction SilentlyContinue
        if ($existing -and $existing.Name -in @("python.exe", "pythonw.exe") -and
            $existing.CommandLine -match "run_clock_authority.py" -and
            $existing.CommandLine -match [regex]::Escape($Root)) {
            [pscustomobject]@{ status = "ALREADY_RUNNING"; pid = $existingPid; interval_seconds = 60 }
            exit 0
        }
    }
    Remove-Item -LiteralPath $PidFile -Force
}

$running = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @("python.exe", "pythonw.exe") -and
    $_.CommandLine -match "run_clock_authority.py" -and
    $_.CommandLine -match [regex]::Escape($Root)
} | Select-Object -First 1
if ($running) {
    Set-Content -LiteralPath $PidFile -Value $running.ProcessId -NoNewline
    [pscustomobject]@{ status = "ALREADY_RUNNING"; pid = $running.ProcessId; interval_seconds = 60 }
    exit 0
}

$process = Start-Process -FilePath $Python -ArgumentList @(
    "scripts\run_clock_authority.py",
    "--database", $Database,
    "--cycles", "100000",
    "--interval-seconds", "60",
    "--quiet"
) -WorkingDirectory $Root -WindowStyle Hidden -PassThru -RedirectStandardOutput $StdoutLog -RedirectStandardError $StderrLog

Set-Content -LiteralPath $PidFile -Value $process.Id -NoNewline
Start-Sleep -Seconds 2
if (-not (Get-Process -Id $process.Id -ErrorAction SilentlyContinue)) {
    # A simultaneous launcher may have lost the Python journal singleton lock.
    # Adopt the surviving runner rather than leaving a stale PID file.
    $survivor = Get-CimInstance Win32_Process | Where-Object {
        $_.Name -in @("python.exe", "pythonw.exe") -and
        $_.CommandLine -match "run_clock_authority.py" -and
        $_.CommandLine -match [regex]::Escape($Root) -and
        $_.CommandLine -match [regex]::Escape($Database)
    } | Select-Object -First 1
    if ($survivor) {
        Set-Content -LiteralPath $PidFile -Value $survivor.ProcessId -NoNewline
        [pscustomobject]@{ status = "ALREADY_RUNNING_AFTER_LOCK_RACE"; pid = $survivor.ProcessId; interval_seconds = 60 }
        exit 0
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    throw "Clock Authority runner exited during startup and no singleton owner survived."
}
[pscustomobject]@{
    status = "STARTED"
    pid = $process.Id
    interval_seconds = 60
    database = $Database
    stdout_logging = "REDIRECTED_TO_FILE"
    journal = "APPEND_ONLY_SQLITE"
    live_trading_enabled = $false
}
