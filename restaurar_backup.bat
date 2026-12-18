@echo off
title Arremate - restaurar backup
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
echo Isso devolve para o banco online (Neon) tudo o que esta na pasta dados\ (junta, nao apaga nada).
choice /m "Continuar"
if errorlevel 2 exit /b
.venv\Scripts\python backup.py restaurar
pause
