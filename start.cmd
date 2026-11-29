@echo off
cd /d "%~dp0"
uv run --no-project --with-requirements requirements.txt python app.py --port 8767 --open
pause
