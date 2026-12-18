@echo off
title Arremate - sincronizar com o site
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
.venv\Scripts\python sincronizar.py
if /i not "%1"=="auto" pause
