@echo off
title Updating CutVelo Local PC...
echo.
echo  === Updating CutVelo Local PC (keeping your saved data) ===
echo.
powershell -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/Wakssss/Relay-cloud/main/install-desktop.ps1 | iex"
pause
