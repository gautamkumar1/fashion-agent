#!/usr/bin/env bash
set -e
# Apply Prisma migrations so the DB has all tables (e.g. user) before the app runs.
# Required on first deploy / fresh DB (e.g. VPS). Safe to run on already-migrated DB.
cd /app
python -m prisma migrate deploy
exec "$@"
