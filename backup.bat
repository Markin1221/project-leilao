@echo off
title Arremate - backup
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
echo Exportando o banco para a pasta dados\ e enviando para o GitHub...
.venv\Scripts\python backup.py
if /i not "%1"=="auto" pause
