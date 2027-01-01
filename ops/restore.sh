#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ "${1:-}" != "--confirm" ]]; then
  echo "Refusing restore without explicit --confirm. Stop Core and workers first." >&2
  exit 2
fi
: "${DB_CONTAINER:?Set DB_CONTAINER}"
: "${DB_USER:?Set DB_USER}"
: "${DB_NAME:?Set DB_NAME}"
: "${FILES_PATH:?Set FILES_PATH to an EMPTY restore directory}"
: "${BACKUP_PATH:?Set BACKUP_PATH to one backup directory}"

if [[ ! -d "$BACKUP_PATH" || ! -f "$BACKUP_PATH/SHA256SUMS" ]]; then
  echo "Backup path or checksum manifest is missing." >&2
  exit 2
fi
(
  cd "$BACKUP_PATH"
  sha256sum -c SHA256SUMS
)
if ! docker inspect "$DB_CONTAINER" >/dev/null 2>&1; then
  echo "Database container not found." >&2
  exit 2
fi
mkdir -p "$FILES_PATH"
if find "$FILES_PATH" -mindepth 1 -maxdepth 1 -print -quit | grep -q .; then
  echo "FILES_PATH must be empty. Move the current files directory aside first." >&2
  exit 2
fi

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT
if [[ -f "$BACKUP_PATH/database.dump.age" || -f "$BACKUP_PATH/files.tar.gz.age" ]]; then
  : "${AGE_IDENTITY:?Set AGE_IDENTITY to the private age identity file}"
  command -v age >/dev/null 2>&1 || { echo "age is required." >&2; exit 2; }
  age -d -i "$AGE_IDENTITY" -o "$WORK_DIR/database.dump" "$BACKUP_PATH/database.dump.age"
  age -d -i "$AGE_IDENTITY" -o "$WORK_DIR/files.tar.gz" "$BACKUP_PATH/files.tar.gz.age"
else
  cp "$BACKUP_PATH/database.dump" "$WORK_DIR/database.dump"
  cp "$BACKUP_PATH/files.tar.gz" "$WORK_DIR/files.tar.gz"
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python3 "$SCRIPT_DIR/validate_archive.py" "$WORK_DIR/files.tar.gz"
if [[ ! -s "$WORK_DIR/database.dump" ]]; then
  echo "Database dump is missing or empty." >&2
  exit 2
fi
# Inspect the dump before any destructive database operation.
docker exec -i "$DB_CONTAINER" pg_restore --list < "$WORK_DIR/database.dump" > "$WORK_DIR/database.contents"
if [[ ! -s "$WORK_DIR/database.contents" ]]; then
  echo "Database dump inventory is empty; refusing restore." >&2
  exit 2
fi

docker exec -i "$DB_CONTAINER" pg_restore -U "$DB_USER" -d "$DB_NAME" --clean --if-exists --no-owner < "$WORK_DIR/database.dump"
tar -xzf "$WORK_DIR/files.tar.gz" -C "$FILES_PATH"
chown -R "${FILES_UID:-10001}:${FILES_GID:-10001}" "$FILES_PATH"
echo "Restore completed. Verify DB, file ownership, health checks and user access before restarting traffic."
