@echo off
call "%~dp0pd-env.bat"
python -m pressdigest.cli set-cloudflare-token
pause
