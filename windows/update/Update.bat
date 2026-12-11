@echo off
rem Installs this update. Put this folder inside the PressDigest folder (next to "Check setup.bat"), then double-click this file.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1"
echo.
pause
