@echo off
setlocal
cd /d "%~dp0"
title AI Auto Operator - Installer

echo [1/4] Checking Python...
py --version
if errorlevel 1 (
  echo Python launcher was not found. Install Python and enable Add Python to PATH.
  pause
  exit /b 1
)

echo [2/4] Updating pip...
py -m pip install --upgrade pip
if errorlevel 1 goto :error

echo [3/4] Installing project requirements...
py -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :error

echo [4/4] Installing Playwright Chromium...
py -m playwright install chromium
if errorlevel 1 goto :error

echo.
echo Installation completed successfully.
pause
exit /b 0

:error
echo.
echo Installation failed. Check the error messages above.
pause
exit /b 1
