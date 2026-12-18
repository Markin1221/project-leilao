@echo off
title Arremate - copiar o banco para o Neon (primeira vez)
cd /d "%~dp0"
call preparar.bat || (pause & exit /b 1)
if not exist .env (
  echo Falta o arquivo .env com o endereco do Neon.
  echo Crie um arquivo chamado .env nesta pasta com a linha:
  echo DATABASE_URL=postgresql://...   ^(copie de Neon, Connection string^)
  pause & exit /b 1
)
echo Copiando o leilao.db inteiro para o Postgres do Neon. Pode levar alguns minutos...
.venv\Scripts\python sincronizar.py migrar
pause
