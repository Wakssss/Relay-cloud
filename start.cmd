@echo off
cd /d "%~dp0"
set RELAY_HIGH_RAM=1
set CUTVELO_HIGH_FPS=1
uv run --no-project --with-requirements requirements.txt python app.py --port 8767 --open
pause
