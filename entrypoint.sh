#!/bin/sh
# Boot sequence for the EMI assistant container.
#
# 1. Seed the SQLite volume on first boot (the image ships a pre-seeded
#    demo database; a re-deploy must NOT overwrite live data).
# 2. Start gunicorn.
set -e

DB_PATH="/data/database.db"

if [ ! -f "$DB_PATH" ]; then
  echo "[entrypoint] first boot — seeding ${DB_PATH}"
  if [ -f /app/instance/database.db ]; then
    cp /app/instance/database.db "$DB_PATH"
  else
    touch "$DB_PATH"
    chmod 666 "$DB_PATH"
  fi
fi

# The app derives its SQLite path from DATABASE_URL (set in the Dockerfile).
export DATABASE_URL="${DATABASE_URL:-sqlite:////data/database.db}"

echo "[entrypoint] starting gunicorn on 0.0.0.0:${PORT:-8080}"
exec gunicorn app:app \
  --bind "0.0.0.0:${PORT:-8080}" \
  --workers "${GUNICORN_WORKERS:-1}" \
  --threads "${GUNICORN_THREADS:-8}" \
  --timeout "${GUNICORN_TIMEOUT:-60}" \
  --access-logfile - \
  --error-logfile -
