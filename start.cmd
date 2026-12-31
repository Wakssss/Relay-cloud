@echo off
title CutVelo Local PC Server (Keep Open / Minimize)
cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
set RELAY_HIGH_RAM=1
set CUTVELO_HIGH_FPS=1
set CUTVELO_4K=1
echo.
echo  === CutVelo Local PC (Own RAM · 4K 60fps + Lifelike HDR) ===
echo  Keep this window open (you can minimize it) while using CutVelo.
echo.
uv run --python 3.12 --no-project --with-requirements requirements-cloud.txt python app.py --port 8767 --open
echo.
echo  CutVelo Local PC stopped. If there is an error above, screenshot it!
pause
