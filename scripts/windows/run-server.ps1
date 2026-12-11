<#
.SYNOPSIS
    Keeps the Press Digest server running: starts it, and restarts it 30 seconds
    after it stops for any reason. Started by the "Press Digest Server" task.

.NOTES
    Restarts are recorded in data\restarts.log next to the application log.
#>
[CmdletBinding()]
param(
    [string]$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Continue'
$exe = Join-Path $Root '.venv\Scripts\pressdigest.exe'
$config = Join-Path $Root 'config.yaml'
$dataDir = Join-Path $Root 'data'
$restartLog = Join-Path $dataDir 'restarts.log'
$restartDelaySeconds = 30

if (-not (Test-Path $exe)) {
    throw "Press Digest is not installed: $exe was not found. Follow README.md first."
}
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
Set-Location $Root

while ($true) {
    $started = Get-Date
    Add-Content -Path $restartLog -Value ("{0:u}  starting server" -f $started)
    & $exe --config $config serve
    $code = $LASTEXITCODE
    $ranFor = [int]((Get-Date) - $started).TotalSeconds
    Add-Content -Path $restartLog -Value ("{0:u}  server stopped (exit code {1}, ran {2}s); restarting in {3}s" -f (Get-Date), $code, $ranFor, $restartDelaySeconds)
    Start-Sleep -Seconds $restartDelaySeconds
}
