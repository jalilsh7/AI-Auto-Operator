@echo off
setlocal
title AI Auto Operator - Chrome CDP

set "PROFILE_DIR=%~dp0operator_chrome_profile"
set "CHROME="

if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined CHROME if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not defined CHROME if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "CHROME=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"

if not defined CHROME (
  echo Google Chrome was not found.
  pause
  exit /b 1
)

powershell -NoProfile -Command "try { $r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:9222/json/version' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if not errorlevel 1 (
  echo Chrome CDP is already running on port 9222.
  echo You can start AI Auto Operator now.
  pause
  exit /b 0
)

echo.
echo This opens Chrome with the persistent AI Auto Operator profile.
echo Sign in to ChatGPT once in this Chrome window. Your session is kept in:
echo %PROFILE_DIR%
echo.
echo Close other Chrome windows first if you want to avoid confusion.
echo Do not delete the operator_chrome_profile folder after signing in.
echo.
start "AI Auto Operator Chrome" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="%PROFILE_DIR%" --no-first-run --no-default-browser-check --start-maximized "https://chatgpt.com/"
echo Chrome launch requested. Wait for ChatGPT to load, sign in if needed,
echo then start AI Auto Operator and paste your conversation URL.
pause
endlocal
