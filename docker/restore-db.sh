#!/usr/bin/env bash
set -euo pipefail

# Restore ZeekrMate PostgreSQL database from a custom pg_dump (.dump) archive.
# Stops the zeekrmate app container during restore so no concurrent writes corrupt state.
# Usage: ./docker/restore-db.sh <path/to/zeekrmate_*.dump>

if [ $# -lt 1 ]; then
  echo "Usage: $0 <backup_file.dump>" >&2
  exit 1
fi

BACKUP_FILE="$1"
if [ ! -f "$BACKUP_FILE" ]; then
  echo "[restore] Error: file not found: $BACKUP_FILE" >&2
  exit 1
fi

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

echo "[restore] Stopping zeekrmate service cleanly..."
docker compose -f "$COMPOSE_FILE" stop zeekrmate

cleanup() {
  echo "[restore] Starting zeekrmate service (runs alembic upgrade head automatically)..."
  docker compose -f "$COMPOSE_FILE" start zeekrmate
}
trap cleanup EXIT

echo "[restore] Restoring $BACKUP_FILE into database '$DB_NAME'..."
docker compose -f "$COMPOSE_FILE" exec -T database \
  pg_restore -U "$DB_USER" -d "$DB_NAME" --clean --if-exists --no-owner --no-acl --exit-on-error < "$BACKUP_FILE"

echo "[restore] PostgreSQL restore finished."
