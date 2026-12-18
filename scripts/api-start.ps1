$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$BasePython = (& $Python -c "import sys; print(sys.base_prefix + r'\python.exe')").Trim()
$Runtime = Join-Path $Root "runtime"
$Logs = Join-Path $Root "logs"
$Port = 8766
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
    $SavedPidFile = Join-Path $Runtime "shared_api.pid"
    $SavedPid = if (Test-Path $SavedPidFile) { (Get-Content $SavedPidFile -Raw).Trim() } else { "" }
    if ($SavedPid -ne [string]$Listener.OwningProcess -or !$Owner -or !$Owner.ExecutablePath -or $Owner.ExecutablePath.ToLowerInvariant() -ne $ExpectedPython -or $Owner.CommandLine -notmatch "atlas\.api\.app") {
        throw "Port $Port is occupied by a process not verified as this Atlas shared API. Refusing to adopt it."
    }
    $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 3
    if ($Health.service -ne "atlas-shared-api") { throw "Port $Port returned an unexpected service identity." }
    Test-ApiBearerAuth -BaseUrl "http://127.0.0.1:$Port" -Token $ApiToken
    Set-Content -Path (Join-Path $Runtime "shared_api.pid") -Value $Listener.OwningProcess -Encoding ascii
    Write-Host "Shared API already healthy; verified PID $($Listener.OwningProcess)." -ForegroundColor Green
    return
}

$OutLog = Join-Path $Logs "shared_api.out.log"
$ErrLog = Join-Path $Logs "shared_api.err.log"
$Process = Start-Process -FilePath $Python -ArgumentList @("-m","atlas.api.app") -WorkingDirectory $Root -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -PassThru
Set-Content -Path (Join-Path $Runtime "shared_api.pid") -Value $Process.Id -Encoding ascii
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
    Remove-Item (Join-Path $Runtime "shared_api.pid") -Force -ErrorAction SilentlyContinue
    throw "Shared API did not pass its safety health check."
}

# The Windows venv launcher may spawn the actual base-Python listener as a child.
# Persist the verified listener PID because api-stop.ps1 validates the bound port owner.
$ActiveListener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$ListenerOwner = if ($ActiveListener) {
    Get-CimInstance Win32_Process | Where-Object ProcessId -eq $ActiveListener.OwningProcess | Select-Object -First 1
}
if (!$ActiveListener -or !$ListenerOwner -or !$ListenerOwner.ExecutablePath -or $ListenerOwner.ExecutablePath.ToLowerInvariant() -ne $BasePython.ToLowerInvariant() -or $ListenerOwner.CommandLine -notmatch "atlas\.api\.app") {
    Remove-Item (Join-Path $Runtime "shared_api.pid") -Force -ErrorAction SilentlyContinue
    throw "Shared API listener ownership could not be verified; refusing to record a PID."
}
Set-Content -Path (Join-Path $Runtime "shared_api.pid") -Value $ActiveListener.OwningProcess -Encoding ascii
Test-ApiBearerAuth -BaseUrl "http://127.0.0.1:$Port" -Token $ApiToken
Write-Host "Shared API ready: http://127.0.0.1:$Port (listener PID $($ActiveListener.OwningProcess)); loopback-only; bearer-authenticated." -ForegroundColor Green
