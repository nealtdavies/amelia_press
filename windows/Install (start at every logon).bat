@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d='%~dp0'.TrimEnd('\'); $a=New-ScheduledTaskAction -Execute (Join-Path $d 'Start Press Digest.bat') -WorkingDirectory $d; $t=New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $s=New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew; Register-ScheduledTask -TaskName 'Press Digest' -Action $a -Trigger $t -Settings $s -Force | Out-Null; Start-ScheduledTask -TaskName 'Press Digest'"
echo.
echo Installed. Press Digest is running and will start at every logon.
echo For restarts with nobody at the PC: Win+R, type netplwiz, untick
echo "Users must enter a user name and password", OK.
echo Next: run "Check setup.bat", then open http://localhost:8081/publications to sign in.
pause
