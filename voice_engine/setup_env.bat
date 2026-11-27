@echo off
setlocal enabledelayedexpansion

echo ============================================================
echo  MikuBoard Voice Engine - Environment Setup (Python 3.11 + CUDA)
echo ============================================================
echo.

cd /d "%~dp0"
set "VENV_DIR=%~dp0venv"

:: Locate Python 3.11 explicitly (fairseq / numpy 1.23.5 / faiss-cpu 1.7.3 require 3.11)
set "BASE_PYTHON="
py -3.11 -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)" >nul 2>&1
if %errorlevel%==0 (
    set "BASE_PYTHON=py -3.11"
) else (
    python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)" >nul 2>&1
    if %errorlevel%==0 (
        set "BASE_PYTHON=python"
    )
)

if "%BASE_PYTHON%"=="" (
    echo [ERROR] Python 3.11 was not found.
    echo RVC dependencies ^(fairseq, numpy==1.23.5, faiss-cpu==1.7.3^) require Python 3.11 on Windows.
    echo Please install Python 3.11 ^(64-bit^) and re-run this script.
    exit /b 1
)

echo [1/5] Using base interpreter: %BASE_PYTHON%
if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo Creating virtual environment at "%VENV_DIR%"...
    %BASE_PYTHON% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        exit /b 1
    )
) else (
    echo Virtual environment already exists at "%VENV_DIR%".
)

set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "VENV_PIP=%VENV_DIR%\Scripts\pip.exe"

echo.
echo [2/5] Ensuring compatible pip/wheel/setuptools (pip==24.0)...
"%VENV_PY%" -m pip install "pip==24.0" setuptools wheel
if errorlevel 1 (
    echo [ERROR] Failed to prepare pip/setuptools/wheel.
    exit /b 1
)

echo.
echo [3/5] Installing PyTorch 2.1.2 + CUDA 11.8 (GTX 1650 Turing compatible)...
"%VENV_PIP%" install torch==2.1.2+cu118 torchaudio==2.1.2+cu118 --index-url https://download.pytorch.org/whl/cu118
if errorlevel 1 (
    echo [ERROR] Failed to install PyTorch CUDA 11.8.
    exit /b 1
)

echo.
echo [4/5] Installing RVC inference dependencies and prebuilt fairseq cp311 wheel...
"%VENV_PIP%" install ^
    "https://huggingface.co/Jmica/rvc/resolve/main/fairseq-0.12.4-cp311-cp311-win_amd64.whl" ^
    "numpy==1.23.5" ^
    "scipy<1.14" ^
    "faiss-cpu==1.7.3" ^
    "praat-parselmouth>=0.4.2" ^
    "pyworld" ^
    "soundfile" ^
    "av" ^
    "librosa" ^
    "soxr" ^
    "psutil" ^
    "requests" ^
    "torchcrepe" ^
    "fastapi" ^
    "uvicorn" ^
    "pydantic" ^
    "python-multipart" ^
    "ffmpeg-python" ^
    "loguru"
if errorlevel 1 (
    echo [ERROR] Failed to install RVC dependencies.
    exit /b 1
)

echo.
echo [5/5] Installing rvc-python==0.1.5...
"%VENV_PIP%" install --no-deps rvc-python==0.1.5
if errorlevel 1 (
    echo [ERROR] Failed to install rvc-python.
    exit /b 1
)

echo.
echo Verifying installation and CUDA availability...
"%VENV_PY%" -c "import torch, fairseq, faiss, parselmouth, pyworld, soundfile, psutil, soxr, rvc_python; print('PyTorch:', torch.__version__, '| CUDA available:', torch.cuda.is_available(), '| Device:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU')"
if errorlevel 1 (
    echo [WARNING] Verification check failed. See output above.
    exit /b 1
)

echo.
echo ============================================================
echo  Setup complete!
echo  Start server: "%VENV_PY%" "%~dp0server.py"
echo  Run tests:    "%VENV_PY%" "%~dp0test_voices.py"
echo ============================================================
exit /b 0
