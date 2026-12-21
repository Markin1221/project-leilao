@echo off
title Arremate - redefinir senha
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
set /p CONTA="Conta (Enter = adm): "
if "%CONTA%"=="" set CONTA=adm
.venv\Scripts\python redefinir_senha.py %CONTA%
pause
