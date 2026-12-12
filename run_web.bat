@echo off
cd /d "%~dp0"
echo Запуск веб-сайта на http://127.0.0.1:8001
python -m uvicorn api.api:app --host 127.0.0.1 --port 8001
pause
