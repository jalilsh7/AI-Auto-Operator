@echo off
setlocal
cd /d "%~dp0"
title AI Auto Operator - Installer

echo [1/3] Checking Python...
py --version
if errorlevel 1 (
  echo Python launcher was not found. Install Python and enable Add Python to PATH.
  pause
  exit /b 1
)

echo [2/3] Updating pip...
py -m pip install --upgrade pip
if errorlevel 1 goto :error

echo [3/3] Installing project requirements...
py -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :error

echo.
echo Python dependencies installed.
echo This project uses Google Chrome already installed on this computer.
echo Playwright Chromium download is not required.
echo If Google Chrome is missing, install it from https://www.google.com/chrome/
pause
exit /b 0

:error
echo.
echo Installation failed. Check the error messages above.
pause
exit /b 1
