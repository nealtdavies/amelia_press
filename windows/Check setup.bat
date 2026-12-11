@echo off
call "%~dp0pd-env.bat"
python -m pressdigest.cli doctor
pause
