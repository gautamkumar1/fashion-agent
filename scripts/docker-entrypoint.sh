#!/bin/sh
# Entrypoint for Docker container.
# DB tables are already created via chatbot_tables.sql — no migrations needed.
set -e
cd /app
exec "$@"
