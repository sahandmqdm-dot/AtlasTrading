param([ValidateSet(8766,8767)][int]$Port = 8766)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$BasePython = (& $Python -c "import sys; print(sys.base_prefix + r'\python.exe')").Trim()
$Runtime = Join-Path $Root "runtime"
$Logs = Join-Path $Root "logs"
$PidFileName = if ($Port -eq 8766) { "shared_api.pid" } else { "shared_api_$Port.pid" }
$PidFile = Join-Path $Runtime $PidFileName
$env:ATLAS_API_BIND_HOST = "127.0.0.1"
$env:ATLAS_API_PORT = [string]$Port
$SecretFile = Join-Path $Runtime "secrets\atlas_api_token.txt"
New-Item -ItemType Directory -Force $Runtime, $Logs | Out-Null
if (!(Test-Path $Python)) { throw "Virtual environment not found: $Python" }
if (!(Test-Path -LiteralPath $SecretFile -PathType Leaf)) {
    throw "Atlas API bearer token file is missing; refusing to start an unauthenticated shared API."
}
$ApiToken = (Get-Content -LiteralPath $SecretFile -Raw).Trim()
if ($ApiToken.Length -lt 48) {
    throw "Atlas API bearer token is missing or too weak."
}
$env:ATLAS_API_TOKEN = $ApiToken

# The OHLCV contract is protected by a dedicated read-only token, never the global API token.
$ChartEnvFile = Join-Path (Split-Path -Parent $Root) "ChartAnalyzer\.env"
if (!(Test-Path -LiteralPath $ChartEnvFile -PathType Leaf)) { throw "ChartAnalyzer .env is required to load the Atlas read-only token." }
$ReadOnlyLine = Get-Content -LiteralPath $ChartEnvFile | Where-Object { $_ -match '^\s*(export\s+)?ATLAS_READONLY_TOKEN\s*=' } | Select-Object -Last 1
if (!$ReadOnlyLine) { throw "ATLAS_READONLY_TOKEN is missing from ChartAnalyzer .env." }
$ReadOnlyToken = ($ReadOnlyLine -replace '^\s*(export\s+)?ATLAS_READONLY_TOKEN\s*=', '').Trim()
if (($ReadOnlyToken.StartsWith('"') -and $ReadOnlyToken.EndsWith('"')) -or ($ReadOnlyToken.StartsWith("'") -and $ReadOnlyToken.EndsWith("'"))) { $ReadOnlyToken = $ReadOnlyToken.Substring(1, $ReadOnlyToken.Length - 2) }
if ($ReadOnlyToken.Length -lt 32) { throw "Atlas read-only bearer token is missing or too weak." }
$env:ATLAS_READONLY_TOKEN = $ReadOnlyToken
$env:CHARTANALYZER_READONLY_TOKEN = $ReadOnlyToken

function Test-OhlcvReadAuth {
    param([string]$BaseUrl, [string]$ApiToken, [string]$ReadOnlyToken)

    $OhlcvUrl = "$BaseUrl/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m&limit=1"
    foreach ($Headers in @(@{}, @{ Authorization = "Bearer $ApiToken" })) {
        try {
            Invoke-WebRequest -Uri $OhlcvUrl -Headers $Headers -UseBasicParsing -TimeoutSec 5 | Out-Null
            throw "OHLCV endpoint accepted missing credentials or the general API token."
        }
        catch {
            $StatusCode = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 0 }
            if ($StatusCode -ne 401) { throw "OHLCV unauthorized probe returned unexpected HTTP $StatusCode." }
        }
    }

    $Authorized = Invoke-RestMethod -Uri $OhlcvUrl -Headers @{ Authorization = "Bearer $ReadOnlyToken" } -TimeoutSec 10
    if ($Authorized.schema -ne "atlas.ohlcv.read.v1" -or $Authorized.read_only -ne $true -or $Authorized.pit_certified -ne $false -or $Authorized.risk_authorized -ne $false -or $Authorized.execution_authorized -ne $false) {
        throw "OHLCV dedicated read-token contract probe failed."
    }
    Write-Host "OHLCV v1 auth passed: status=$($Authorized.status); rows=$($Authorized.count); lineage_ineligible=$($Authorized.lineage_ineligible_rows); legacy_ineligible=$($Authorized.legacy_pit_ineligible_rows)" -ForegroundColor Yellow
}

function Test-ApiBearerAuth {
    param([string]$BaseUrl, [string]$Token)

    $ProtectedUrl = "$BaseUrl/api/v1/system/safety"
    try {
        Invoke-WebRequest -Uri $ProtectedUrl -UseBasicParsing -TimeoutSec 3 | Out-Null
        throw "Shared API accepted a protected request without a bearer token."
    }
    catch {
        $StatusCode = if ($_.Exception.Response) {
            [int]$_.Exception.Response.StatusCode
        } else { 0 }
        if ($StatusCode -ne 401) {
            throw "Shared API unauthenticated probe returned unexpected HTTP $StatusCode."
        }
    }

    $Authorized = Invoke-RestMethod -Uri $ProtectedUrl -Headers @{
        Authorization = "Bearer $Token"
    } -TimeoutSec 3
    if (
        $Authorized.dry_run -ne $true -or
        $Authorized.live_trading_enabled -ne $false -or
        $Authorized.execution_authorized -ne $false -or
        $Authorized.order_routes_available -ne $false
    ) {
        throw "Shared API bearer-authenticated safety contract failed."
    }
}

$Listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($Listener) {
    $Owner = Get-CimInstance Win32_Process | Where-Object ProcessId -eq $Listener.OwningProcess | Select-Object -First 1
    $ExpectedPython = $BasePython.ToLowerInvariant()
    $SavedPid = if (Test-Path $PidFile) { (Get-Content $PidFile -Raw).Trim() } else { "" }
    if ($SavedPid -ne [string]$Listener.OwningProcess -or !$Owner -or !$Owner.ExecutablePath -or $Owner.ExecutablePath.ToLowerInvariant() -ne $ExpectedPython -or $Owner.CommandLine -notmatch "atlas\.api\.app") {
        throw "Port $Port is occupied by a process not verified as this Atlas shared API. Refusing to adopt it."
    }
    $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 3
    if ($Health.service -ne "atlas-shared-api") { throw "Port $Port returned an unexpected service identity." }
    Test-ApiBearerAuth -BaseUrl "http://127.0.0.1:$Port" -Token $ApiToken
    Test-OhlcvReadAuth -BaseUrl "http://127.0.0.1:$Port" -ApiToken $ApiToken -ReadOnlyToken $ReadOnlyToken
    Set-Content -Path $PidFile -Value $Listener.OwningProcess -Encoding ascii
    Write-Host "Shared API already healthy; verified PID $($Listener.OwningProcess)." -ForegroundColor Green
    return
}

$LogSuffix = if ($Port -eq 8766) { "" } else { "_$Port" }
$OutLog = Join-Path $Logs "shared_api$LogSuffix.out.log"
$ErrLog = Join-Path $Logs "shared_api$LogSuffix.err.log"
$Process = Start-Process -FilePath $Python -ArgumentList @("-m","atlas.api.app") -WorkingDirectory $Root -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -PassThru
Set-Content -Path $PidFile -Value $Process.Id -Encoding ascii
$Ready = $false
for ($i=0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    if ($Process.HasExited) { break }
    try {
        $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 2
        if ($Health.service -eq "atlas-shared-api" -and $Health.dry_run -eq $true -and $Health.live_trading_enabled -eq $false) {
            $Ready = $true
            break
        }
    } catch {}
}
if (!$Ready) {
    Write-Host "Shared API startup failed. Recent logs:" -ForegroundColor Red
    if (Test-Path $ErrLog) { Get-Content $ErrLog -Tail 30 }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    throw "Shared API did not pass its safety health check."
}

# The Windows venv launcher may spawn the actual base-Python listener as a child.
# Persist the verified listener PID because api-stop.ps1 validates the bound port owner.
$ActiveListener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$ListenerOwner = if ($ActiveListener) {
    Get-CimInstance Win32_Process | Where-Object ProcessId -eq $ActiveListener.OwningProcess | Select-Object -First 1
}
if (!$ActiveListener -or !$ListenerOwner -or !$ListenerOwner.ExecutablePath -or $ListenerOwner.ExecutablePath.ToLowerInvariant() -ne $BasePython.ToLowerInvariant() -or $ListenerOwner.CommandLine -notmatch "atlas\.api\.app") {
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    throw "Shared API listener ownership could not be verified; refusing to record a PID."
}
Set-Content -Path $PidFile -Value $ActiveListener.OwningProcess -Encoding ascii
Test-ApiBearerAuth -BaseUrl "http://127.0.0.1:$Port" -Token $ApiToken
Test-OhlcvReadAuth -BaseUrl "http://127.0.0.1:$Port" -ApiToken $ApiToken -ReadOnlyToken $ReadOnlyToken
Write-Host "Shared API ready: http://127.0.0.1:$Port (listener PID $($ActiveListener.OwningProcess)); loopback-only; bearer-authenticated." -ForegroundColor Green
