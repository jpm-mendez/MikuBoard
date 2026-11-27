@echo off
title MikuBoard - Voice Changer & Soundboard
cd /d "%~dp0"

if exist "%~dp0MikuBoard.exe" (
    start "" "%~dp0MikuBoard.exe"
    exit /b 0
)

if exist "E:\new\venv_rvc\Scripts\python.exe" (
    set "PYTHON_EXE=E:\new\venv_rvc\Scripts\python.exe"
) else if exist "%~dp0venv_rvc\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0venv_rvc\Scripts\python.exe"
) else (
    set "PYTHON_EXE=python"
)

echo Starting MikuBoard [%PYTHON_EXE%]...
"%PYTHON_EXE%" main.py
if errorlevel 1 (
    echo.
    echo An error occurred while running MikuBoard.
    pause
)
