@echo off
title Arremate - buscando resultados
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
.venv\Scripts\python copart.py resultados
echo.
echo Terminou. O registro completo esta em robo.log
if "%1"=="" pause
