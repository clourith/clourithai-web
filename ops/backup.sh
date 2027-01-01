#!/usr/bin/env bash
set -euo pipefail
umask 077

: "${DB_CONTAINER:?Set DB_CONTAINER to the PostgreSQL container name}"
: "${DB_USER:?Set DB_USER}"
: "${DB_NAME:?Set DB_NAME}"
: "${FILES_PATH:?Set FILES_PATH to the persistent Core file volume}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/clourithai}"
if [[ "${BACKUP_QUIESCED:-}" != "true" ]]; then
  echo "Stop all application/worker writers and set BACKUP_QUIESCED=true before copying DB and files." >&2
  exit 2
fi
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK_DIR="$(mktemp -d)"
OUT_DIR=""
trap 'rm -rf "$WORK_DIR"; if [[ -n "$OUT_DIR" && -d "$OUT_DIR" ]]; then rm -rf "$OUT_DIR"; fi' EXIT

if [[ ! -d "$FILES_PATH" ]]; then
  echo "FILES_PATH does not exist: $FILES_PATH" >&2
  exit 2
fi
if ! docker inspect "$DB_CONTAINER" >/dev/null 2>&1; then
  echo "Database container not found." >&2
  exit 2
fi
if [[ -z "${AGE_RECIPIENT:-}" && "${ALLOW_UNENCRYPTED_BACKUP:-}" != "true" ]]; then
  echo "Set AGE_RECIPIENT for encrypted backups, or explicitly set ALLOW_UNENCRYPTED_BACKUP=true." >&2
  exit 2
fi
if [[ -n "${AGE_RECIPIENT:-}" ]] && ! command -v age >/dev/null 2>&1; then
  echo "age is required when AGE_RECIPIENT is set." >&2
  exit 2
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$WORK_DIR/database.dump"
tar -czf "$WORK_DIR/files.tar.gz" -C "$FILES_PATH" .

OUT_DIR="$(mktemp -d "$BACKUP_DIR/.${STAMP}.partial.XXXXXX")"
chmod 700 "$OUT_DIR"
if [[ -n "${AGE_RECIPIENT:-}" ]]; then
  age -r "$AGE_RECIPIENT" -o "$OUT_DIR/database.dump.age" "$WORK_DIR/database.dump"
  age -r "$AGE_RECIPIENT" -o "$OUT_DIR/files.tar.gz.age" "$WORK_DIR/files.tar.gz"
else
  install -m 600 "$WORK_DIR/database.dump" "$OUT_DIR/database.dump"
  install -m 600 "$WORK_DIR/files.tar.gz" "$OUT_DIR/files.tar.gz"
fi
{
  echo "created_utc=$STAMP"
  echo "database=$DB_NAME"
  echo "files_path=$FILES_PATH"
  echo "encrypted=$([[ -n "${AGE_RECIPIENT:-}" ]] && echo true || echo false)"
} > "$OUT_DIR/manifest.txt"
(
  cd "$OUT_DIR"
  sha256sum -- * > SHA256SUMS
)
chmod 600 "$OUT_DIR"/*
FINAL_DIR="$BACKUP_DIR/$STAMP"
if [[ -e "$FINAL_DIR" ]]; then
  echo "Backup destination already exists: $FINAL_DIR" >&2
  exit 2
fi
mv "$OUT_DIR" "$FINAL_DIR"
OUT_DIR=""
echo "Backup created: $FINAL_DIR"
