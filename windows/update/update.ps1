# Installs (or undoes) a Press Digest update. Run it through "Update.bat" or "Undo update.bat".
#
# Install: backs up the installed app, copies in the files from the "pressdigest" folder next
# to this script, checks every file arrived intact, restarts Press Digest and confirms the
# new build started. Undo: puts the most recent backup back and restarts.
#
# Only the app's code is touched. The data folder (sign-ins, keys, stories) is never changed.

param([switch]$Undo)

$ErrorActionPreference = 'Stop'
$updateDir = $PSScriptRoot
$root = Split-Path $updateDir -Parent
$target = Join-Path $root 'runtime\python\Lib\site-packages\pressdigest'
$backupRoot = Join-Path $root 'backup'
$lastBackupFile = Join-Path $backupRoot 'last-backup.txt'
$logFile = Join-Path $root 'data\pressdigest.log'
$taskName = 'Press Digest'

function Fail([string]$message) {
    Write-Host ''
    Write-Host "STOPPED: $message" -ForegroundColor Red
    exit 1
}

function Get-ServerProcesses {
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'pressdigest' }
}

function Restart-PressDigest {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $loop = Get-CimInstance Win32_Process -Filter "Name = 'cmd.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'Start Press Digest\.bat' }
    if ($task) {
        Write-Host 'Restarting the Press Digest task...'
        Stop-ScheduledTask -TaskName $taskName
        # End the task's restart loop as well, so only one copy runs afterwards.
        $loop | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
        Get-ServerProcesses | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
        Start-Sleep -Seconds 3
        Start-ScheduledTask -TaskName $taskName
    } elseif ($loop) {
        # Started by double-clicking "Start Press Digest.bat": its window restarts the
        # server by itself 15 seconds after the server stops.
        Write-Host 'Restarting Press Digest (its window brings it back in about 15 seconds)...'
        Get-ServerProcesses | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
    } else {
        Write-Host 'Press Digest was not running. Starting it...'
        Start-Process -FilePath (Join-Path $root 'Start Press Digest.bat') -WorkingDirectory $root
    }
}

function Wait-ForBuild([string]$build, [datetime]$since) {
    # The app writes "Press Digest build <build> starting" to its log when it starts.
    Write-Host 'Waiting for Press Digest to start (up to 2 minutes)...'
    $deadline = (Get-Date).AddMinutes(2)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 5
        if ((Test-Path $logFile) -and (Get-Item $logFile).LastWriteTime -ge $since) {
            $tail = Get-Content $logFile -Tail 200 -ErrorAction SilentlyContinue
            if ($build) {
                if ($tail -match [regex]::Escape("Press Digest build $build starting")) { return $true }
            } elseif (Get-ServerProcesses) {
                return $true
            }
        }
    }
    return $false
}

if (-not (Test-Path (Join-Path $target 'cli.py'))) {
    Fail 'Put this update folder inside the PressDigest folder first (next to "Check setup.bat"), then run it again.'
}

if ($Undo) {
    if (-not (Test-Path $lastBackupFile)) { Fail 'No backup found, so there is nothing to undo.' }
    $backup = (Get-Content $lastBackupFile -TotalCount 1).Trim()
    if (-not (Test-Path (Join-Path $backup 'cli.py'))) { Fail "The backup folder is missing or incomplete: $backup" }
    Write-Host "Putting back the version saved in $backup ..."
    Copy-Item -Path (Join-Path $backup '*') -Destination $target -Recurse -Force
    $started = Get-Date
    Restart-PressDigest
    if (Wait-ForBuild '' $started) {
        Write-Host ''
        Write-Host 'Done. The previous version is back and running.' -ForegroundColor Green
    } else {
        Fail 'The previous version is back, but Press Digest did not start. Double-click "Start Press Digest.bat".'
    }
    exit 0
}

$source = Join-Path $updateDir 'pressdigest'
$initFile = Join-Path $source '__init__.py'
if (-not (Test-Path $initFile)) { Fail 'The "pressdigest" folder is missing from this update.' }
$buildLine = Select-String -Path $initFile -Pattern '^BUILD = "([^"]+)"' | Select-Object -First 1
if (-not $buildLine) { Fail 'This update has no build label.' }
$build = $buildLine.Matches[0].Groups[1].Value

# 1. Back up the installed version.
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $backupRoot "pressdigest-$stamp"
Write-Host "Backing up the current version to $backup ..."
New-Item -ItemType Directory -Path $backup -Force | Out-Null
Copy-Item -Path (Join-Path $target '*') -Destination $backup -Recurse -Force
if (-not (Test-Path (Join-Path $backup 'cli.py'))) { Fail 'The backup did not complete, so nothing was changed.' }
Set-Content -Path $lastBackupFile -Value $backup -Encoding ASCII

# 2. Copy in the update and check every file arrived intact.
Write-Host "Installing build $build ..."
Copy-Item -Path (Join-Path $source '*') -Destination $target -Recurse -Force
$bad = @()
Get-ChildItem -Path $source -Recurse -File | ForEach-Object {
    $relative = $_.FullName.Substring($source.Length + 1)
    $installed = Join-Path $target $relative
    if (-not (Test-Path $installed) -or
        (Get-FileHash $_.FullName).Hash -ne (Get-FileHash $installed).Hash) { $bad += $relative }
}
if ($bad.Count -gt 0) {
    Fail ("These files did not copy correctly: " + ($bad -join ', ') +
          '. Run "Undo update.bat" to go back to the previous version.')
}
Write-Host 'All files installed and checked.'

# 3. Restart and confirm the new build is the one running.
$started = Get-Date
Restart-PressDigest
if (Wait-ForBuild $build $started) {
    Write-Host ''
    Write-Host "Done. Press Digest build $build is running." -ForegroundColor Green
    Write-Host 'It uploads the website by itself within a few minutes.'
} else {
    Fail ('The update is installed, but Press Digest did not report starting within 2 minutes. ' +
          'Check its window or data\pressdigest.log. To go back, run "Undo update.bat".')
}
