@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" run.py
    goto :done
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3.12 run.py
    goto :done
)

python run.py

:done
if %errorlevel% neq 0 (
    echo.
    echo [!] Бот завершился с ошибкой. Проверьте настройки .env и вывод выше.
    pause
)
