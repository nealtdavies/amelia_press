@echo off
rem Points everything at the bundled Python, Node, wrangler and Chromium. Called by the other .bat files.
set "PD_HOME=%~dp0"
set "PD_HOME=%PD_HOME:~0,-1%"
set "PATH=%PD_HOME%\runtime\python;%PD_HOME%\runtime\python\Scripts;%PD_HOME%\runtime\node;%PATH%"
set "PLAYWRIGHT_BROWSERS_PATH=%PD_HOME%\runtime\browsers"
set "PRESSDIGEST_WRANGLER=%PD_HOME%\runtime\wrangler\node_modules\.bin\wrangler.cmd"
set "PYTHONUTF8=1"
set "NODE_OPTIONS=--use-system-ca"
rem A Cloudflare sign-in bundled with a ready-to-run copy lives here.
if exist "%PD_HOME%\data\xdg" set "XDG_CONFIG_HOME=%PD_HOME%\data\xdg"
cd /d "%PD_HOME%"
if not exist config.yaml copy config.example.yaml config.yaml >nul
