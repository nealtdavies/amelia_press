<#
.SYNOPSIS
    Registers the two Windows scheduled tasks that keep Press Digest running.

.DESCRIPTION
    "Press Digest Server"   Starts run-server.ps1 when Windows starts, and checks
                            every 15 minutes that it is still running (a second
                            copy is never started while one is running).
    "Press Digest Watchdog" Runs "pressdigest watchdog" every hour, which emails
                            alerts if the site has stopped updating.

    Both run whether or not anyone is signed in to Windows, as the account that
    ran "pressdigest login" (the saved publication sign-ins belong to it).

    Run from an elevated (Run as administrator) Windows PowerShell window:
        powershell -ExecutionPolicy Bypass -File scripts\windows\install-tasks.ps1

    Safe to run again: existing tasks with these names are replaced.
#>
[CmdletBinding()]
param(
    [string]$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Stop'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from a PowerShell window opened with "Run as administrator".'
}

$exe = Join-Path $Root '.venv\Scripts\pressdigest.exe'
$config = Join-Path $Root 'config.yaml'
$runServer = Join-Path $Root 'scripts\windows\run-server.ps1'
foreach ($path in @($exe, $config, $runServer)) {
    if (-not (Test-Path $path)) { throw "Not found: $path. Finish the setup in README.md first." }
}

$account = "$env:USERDOMAIN\$env:USERNAME"
Write-Host "The tasks will run as $account, whether or not anyone is signed in."
$credential = Get-Credential -UserName $account -Message 'Windows password for this account (stored by Task Scheduler, not by Press Digest)'
$password = $credential.GetNetworkCredential().Password

# Ten years: effectively "forever" without using TimeSpan.MaxValue, which newer
# Windows versions reject for a repetition duration.
$longTime = New-TimeSpan -Days 3650

# --- Server task ---------------------------------------------------------------
$serverAction = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runServer`"" `
    -WorkingDirectory $Root
$atStartup = New-ScheduledTaskTrigger -AtStartup
$every15 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration $longTime
$serverSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
# Without this, Windows stops a task after 72 hours. PT0S means no time limit.
$serverSettings.ExecutionTimeLimit = 'PT0S'

Register-ScheduledTask -TaskName 'Press Digest Server' -Force `
    -Description 'Runs the Press Digest site and its daily schedule; restarts it if it stops.' `
    -Action $serverAction -Trigger @($atStartup, $every15) -Settings $serverSettings `
    -User $account -Password $password -RunLevel Limited | Out-Null

# --- Watchdog task -------------------------------------------------------------
$watchAction = New-ScheduledTaskAction -Execute $exe `
    -Argument "--config `"$config`" watchdog" -WorkingDirectory $Root
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) `
    -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration $longTime
$watchSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask -TaskName 'Press Digest Watchdog' -Force `
    -Description 'Checks Press Digest every hour and emails an alert if it has stopped updating.' `
    -Action $watchAction -Trigger $hourly -Settings $watchSettings `
    -User $account -Password $password -RunLevel Limited | Out-Null

# --- Verify what Windows actually saved -----------------------------------------
$xml = [xml](Export-ScheduledTask -TaskName 'Press Digest Server')
$limit = $xml.Task.Settings.ExecutionTimeLimit
if ($limit -ne 'PT0S') {
    throw "The server task was saved with a time limit of '$limit' instead of none (PT0S). Open Task Scheduler, edit 'Press Digest Server', Settings tab, and untick 'Stop the task if it runs longer than'."
}
$logon = $xml.Task.Principals.Principal.LogonType
if ($logon -ne 'Password') {
    Write-Warning "The server task logon type is '$logon'; expected 'Password' (runs whether or not anyone is signed in)."
}

Start-ScheduledTask -TaskName 'Press Digest Server'
Start-Sleep -Seconds 20
Get-ScheduledTask -TaskName 'Press Digest Server', 'Press Digest Watchdog' |
    Get-ScheduledTaskInfo | Format-Table TaskName, LastRunTime, LastTaskResult, NextRunTime -AutoSize
Write-Host 'Done. Check the site, then run: .venv\Scripts\pressdigest.exe watchdog'
