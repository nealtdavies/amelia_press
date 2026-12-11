@echo off
call "%~dp0pd-env.bat"
:loop
python -m pressdigest.cli serve
echo Server stopped, restarting in 15 seconds...
timeout /t 15 /nobreak >nul
goto loop
