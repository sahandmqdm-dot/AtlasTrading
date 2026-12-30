$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$BindIp = if ($env:ATLAS_RECEIVER_BIND) { $env:ATLAS_RECEIVER_BIND } else { '127.0.0.1' }
$AllowedPeer = if ($env:ATLAS_ALLOWED_PEER) { $env:ATLAS_ALLOWED_PEER } else { '127.0.0.1' }
$env:ATLAS_RECEIVER_BIND = $BindIp
$env:ATLAS_ALLOWED_PEER = $AllowedPeer
$Port = 8790
$LogDir = Join-Path $Root 'runtime\logs'
$Log = Join-Path $LogDir 'vps_receiver_startup.log'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
function Write-Log([string]$Message) {
    Add-Content -Path $Log -Value ("{0:o} {1}" -f (Get-Date).ToUniversalTime(), $Message)
}
if (-not (Test-Path $Python)) { Write-Log "FAIL python_missing=$Python"; exit 2 }
$Deadline = (Get-Date).AddMinutes(15)
while ($BindIp -ne '127.0.0.1' -and -not (Get-NetIPAddress -IPAddress $BindIp -ErrorAction SilentlyContinue)) {
    if ((Get-Date) -gt $Deadline) { Write-Log "FAIL tailscale_ip_unavailable=$BindIp"; exit 3 }
    Start-Sleep -Seconds 5
}
$Listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($Listener) {
    $Process = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $Listener.OwningProcess)
    if ($Process.CommandLine -match 'scripts[\\/]+vps_receiver_v2\.py') {
        Write-Log ("OK receiver_already_running pid={0}" -f $Listener.OwningProcess)
        exit 0
    }
    Write-Log ("FAIL port_conflict pid={0} command={1}" -f $Listener.OwningProcess, $Process.CommandLine)
    exit 4
}
Set-Location $Root
Write-Log "START receiver_v2"
& $Python -u (Join-Path $Root 'scripts\vps_receiver_v2.py') *>> $Log
$ExitCode = $LASTEXITCODE
Write-Log "STOP receiver_v2 exit=$ExitCode"
exit $ExitCode
