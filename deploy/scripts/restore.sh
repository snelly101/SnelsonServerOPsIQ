#!/usr/bin/env bash
# Restore a backup made by backup.sh into an EMPTY database. Usage: restore.sh /path/opsiq-<stamp>.dump
set -euo pipefail
cd "$(dirname "$0")/.."
FILE="${1:?usage: restore.sh <dump file>}"
[ -f "$FILE.sha256" ] && sha256sum -c "$FILE.sha256"
read -r -p "This replaces ALL S.A.M. data in the running database. Type 'restore' to continue: " ok
[ "$ok" = "restore" ] || exit 1
docker compose stop api worker scheduler
docker compose exec -T postgres psql -U opsiq -d postgres -c "drop database if exists opsiq with (force)" -c "create database opsiq owner opsiq"
docker compose exec -T postgres pg_restore -U opsiq -d opsiq --no-owner --exit-on-error < "$FILE"
docker compose run --rm migrate
docker compose up -d api worker scheduler
docker compose exec -T api python -m app.cli verify-audit
docker compose exec -T api python -m app.cli verify-snapshots
echo "restore complete"
