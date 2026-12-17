#!/usr/bin/env bash
set -euo pipefail

# Backup PostgreSQL database of ZeekrMate using custom compressed pg_dump format (.dump).
# Usage: ./docker/backup-db.sh [output_dir]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
DB_USER="${DATABASE_USER:-zeekrmate}"
DB_NAME="${DATABASE_NAME:-zeekrmate}"
BACKUP_DIR="${1:-$PROJECT_DIR/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
OUT_FILE="$BACKUP_DIR/zeekrmate_${DB_NAME}_${TIMESTAMP}.dump"

mkdir -p "$BACKUP_DIR"

echo "[backup] Dumping PostgreSQL database '$DB_NAME' to $OUT_FILE ..."
docker compose -f "$COMPOSE_FILE" exec -T database \
  pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc --no-owner --no-acl > "$OUT_FILE"

if [ ! -s "$OUT_FILE" ]; then
  rm -f "$OUT_FILE"
  echo "[backup] Error: generated dump file is empty." >&2
  exit 1
fi

if [ "$RETENTION_DAYS" -gt 0 ] 2>/dev/null; then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name "zeekrmate_${DB_NAME}_*.dump" -mtime "+$RETENTION_DAYS" -delete
fi

echo "[backup] Done: $OUT_FILE ($(du -h "$OUT_FILE" | cut -f1))"
echo "[backup] Reminder: keep a secure offline copy of .env (especially ENCRYPTION_KEY)."
