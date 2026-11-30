#!/usr/bin/env bash
# Статистика сервера по суткам (только суммы, см. server/app/stats.py).
# Запуск из корня репозитория: bash deploy/stats.sh [--days N]
# Сервер по умолчанию — SSH-алиас oracle-comments; другой: DEPLOY_HOST=user@host bash deploy/stats.sh
set -euo pipefail

HOST="${DEPLOY_HOST:-oracle-comments}"
REMOTE="${DEPLOY_DIR:-temp-messenger}"   # относительно домашнего каталога

ARGS=""
for a in "$@"; do ARGS="$ARGS $(printf '%q' "$a")"; done
ssh "$HOST" "cd $REMOTE/server && TM_DB_PATH=../data/relay.sqlite3 PYTHONIOENCODING=utf-8 .venv/bin/python -m app.stats$ARGS"
