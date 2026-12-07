@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 先關閉仍佔用 5000 埠的舊版程式，避免新舊版同時執行
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":5000 " ^| findstr "LISTENING"') do (
  echo 關閉舊版程式 PID %%p ...
  taskkill /F /PID %%p >nul 2>&1
)
if not exist .venv (
  echo 第一次執行，正在建立環境並安裝套件...
  python -m venv .venv
  call .venv\Scripts\activate.bat
  python -m pip install -r requirements.txt
) else (
  call .venv\Scripts\activate.bat
)
python app.py
pause
