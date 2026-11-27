@echo off
title Build MikuBoard.exe
cd /d "%~dp0"

set "PYTHON_EXE=E:\new\venv_rvc\Scripts\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"

echo Building MikuBoard.exe with PyInstaller...
"%PYTHON_EXE%" -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --windowed ^
  --name MikuBoard ^
  --icon "assets\mikuboard.ico" ^
  --add-data "assets;assets" ^
  --collect-data customtkinter ^
  --collect-data pyrnnoise ^
  --collect-binaries sounddevice ^
  --hidden-import pynput.keyboard._win32 ^
  --hidden-import pynput.mouse._win32 ^
  --exclude-module torch ^
  --exclude-module torchaudio ^
  --exclude-module torchvision ^
  --exclude-module onnxruntime ^
  --exclude-module kokoro_onnx ^
  --exclude-module matplotlib ^
  --exclude-module pandas ^
  --exclude-module sympy ^
  --exclude-module cv2 ^
  --exclude-module IPython ^
  --exclude-module jupyter ^
  --exclude-module pytest ^
  --exclude-module numba ^
  --exclude-module llvmlite ^
  --exclude-module librosa ^
  --exclude-module sklearn ^
  --exclude-module transformers ^
  --exclude-module PyQt5 ^
  --exclude-module PyQt6 ^
  --exclude-module PySide2 ^
  --exclude-module PySide6 ^
  --distpath . ^
  main.py

if errorlevel 1 (
    echo Build failed!
    exit /b 1
)

echo.
echo Built MikuBoard.exe successfully!
