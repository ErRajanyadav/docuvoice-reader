@echo off
REM ============================================================================
REM DocuVoice Reader — one-command setup (Windows)
REM
REM Usage (in Command Prompt or PowerShell, from the project folder):
REM   install.bat
REM
REM Installs Tesseract OCR (+ Hindi data) and Poppler via winget if available,
REM then installs every Python package this project needs.
REM ============================================================================

echo ==============================================
echo  DocuVoice Reader - Setup
echo ==============================================

where winget >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    echo --^> winget found. Installing Tesseract OCR and Poppler...
    winget install --id UB-Mannheim.TesseractOCR -e --silent
    winget install --id oschwartz10612.Poppler -e --silent
) else (
    echo --^> winget not found. Please install manually:
    echo     Tesseract OCR: https://github.com/UB-Mannheim/tesseract/wiki
    echo       ^(check the "Hindi" language box during setup^)
    echo     Poppler:       https://github.com/oschwartz10612/poppler-windows/releases
    echo       ^(unzip and add its "bin" folder to your PATH^)
)

echo --^> Installing Python packages...
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt --only-binary=:all:
if %ERRORLEVEL% NEQ 0 (
    python -m pip install -r requirements.txt
)

echo ==============================================
echo  Setup complete! Run the app with:
echo    python main.py
echo ==============================================
echo.
echo  NOTE: reading aloud uses the online edge-tts voice service,
echo  so an internet connection is needed for speech.
pause
