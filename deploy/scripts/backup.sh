#!/usr/bin/env bash
# Database backup (custom format, compressed). Schedule from cron on the host, e.g.
#   15 1 * * * /opt/opsiq/deploy/scripts/backup.sh /var/backups/opsiq >> /var/log/opsiq-backup.log 2>&1
# The credential encryption key (secrets/credential_keys) is deliberately NOT included: store it separately.
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="${1:-/var/backups/opsiq}"
KEEP_DAYS="${KEEP_DAYS:-14}"
mkdir -p "$DEST"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$DEST/opsiq-$STAMP.dump"
docker compose exec -T postgres pg_dump -U opsiq -d opsiq --format=custom --compress=6 > "$OUT.partial"
mv "$OUT.partial" "$OUT"
docker compose exec -T postgres pg_restore --list < "$OUT" > /dev/null   # archive is readable
sha256sum "$OUT" > "$OUT.sha256"
find "$DEST" -name 'opsiq-*.dump*' -mtime +"$KEEP_DAYS" -delete
# surface on the Application Health page
docker run --rm -v opsiq_backup-status:/s busybox:1.36 sh -c 'date -u +%FT%TZ > /s/last-success'
echo "backup complete: $OUT"
