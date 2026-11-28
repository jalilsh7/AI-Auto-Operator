@echo off
chcp 65001 >nul
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
py -m playwright install chromium
echo.
echo نصب تمام شد. برای اجرا run.bat را اجرا کنید.
pause
