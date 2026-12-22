#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  (umask 077; printf 'APP_DB_PASSWORD=%s\nAPP_PORT=8080\n' "$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')" > .env)
fi
docker compose up --build -d --wait --wait-timeout 180
docker compose ps
printf 'Open the local address reported by docker compose ps (default: http://127.0.0.1:8080).\n'
