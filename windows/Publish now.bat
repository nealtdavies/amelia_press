@echo off
call "%~dp0pd-env.bat"
echo Building the pages and uploading them to Cloudflare. This takes about a minute...
echo.
python -m pressdigest.cli publish
echo.
if errorlevel 1 (echo FAILED. Send a screenshot of this window.) else (echo DONE. Close and reopen the home-screen app on your phone.)
echo.
pause
