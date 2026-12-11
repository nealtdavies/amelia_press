@echo off
powershell -NoProfile -Command "Stop-ScheduledTask -TaskName 'Press Digest' -ErrorAction SilentlyContinue; Unregister-ScheduledTask -TaskName 'Press Digest' -Confirm:$false"
echo Automatic start removed.
pause
