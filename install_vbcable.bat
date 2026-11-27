@echo off
title Install VB-Audio Virtual Cable
echo ========================================================
echo Installing VB-Audio Virtual Cable for MikuBoard
echo ========================================================
echo.
cd /d "%~dp0vbcable"
powershell -Command "Start-Process '.\VBCABLE_Setup_x64.exe' -Verb RunAs"
pause
