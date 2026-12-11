@echo off
rem Puts back the version that was installed before the last update, then restarts Press Digest.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1" -Undo
echo.
pause
