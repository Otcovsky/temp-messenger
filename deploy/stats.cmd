@echo off
chcp 65001 >nul
rem Статистика сервера из Windows (cmd или PowerShell), то же, что deploy/stats.sh:
rem   deploy\stats.cmd [--days N]
rem Нужен ssh из Windows (OpenSSH) и алиас oracle-comments в ~/.ssh/config; другой сервер — DEPLOY_HOST.
setlocal
set "HOST=%DEPLOY_HOST%"
if "%HOST%"=="" set "HOST=oracle-comments"
ssh %HOST% "cd temp-messenger/server && TM_DB_PATH=../data/relay.sqlite3 PYTHONIOENCODING=utf-8 .venv/bin/python -m app.stats %*"
