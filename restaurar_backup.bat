@echo off
title Arremate - restaurar backup
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
echo Isso recria o leilao.db a partir da pasta dados\ (o banco atual vira leilao.db.antigo).
choice /m "Continuar"
if errorlevel 2 exit /b
.venv\Scripts\python backup.py restaurar
pause
