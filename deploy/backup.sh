#!/usr/bin/env bash
# 数据库备份。建议加进 crontab：0 3 * * * /path/to/deploy/backup.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"

BACKUP_DIR="${BACKUP_DIR:-$APP_DIR/backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
mkdir -p "$BACKUP_DIR"

STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$BACKUP_DIR/peipao-$STAMP.sql.gz"

# shellcheck disable=SC1091
set -a; [ -f .env ] && . ./.env; set +a

docker compose exec -T db pg_dump \
  -U "${POSTGRES_USER:-peipao}" "${POSTGRES_DB:-peipao}" | gzip > "$OUT"

echo "已备份到 $OUT （$(du -h "$OUT" | cut -f1)）"

find "$BACKUP_DIR" -name 'peipao-*.sql.gz' -mtime "+$KEEP_DAYS" -delete
echo "已清理 $KEEP_DAYS 天前的备份"
