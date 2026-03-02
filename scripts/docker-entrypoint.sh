#!/bin/sh
# For Docker only. Do not run with python. Locally: python -m prisma migrate deploy
set -e
cd /app
python -m prisma migrate deploy
exec "$@"
