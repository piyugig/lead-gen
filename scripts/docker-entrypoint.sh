#!/bin/sh
# Container entrypoint: bring the durable database up to date, then serve.
#
# `seed_locations` applies migrations and loads the India + USA locality catalogues
# (with coordinates) -- it is idempotent, skipping the load when the table is already
# populated, so it is safe to run on every start. The app also migrates on startup,
# which is a no-op after this. Fail fast: if the DB cannot be prepared, do not serve.
set -e

echo "[entrypoint] Preparing database (migrate + seed locality catalogue)..."
python -m app.infrastructure.db.seed_locations

echo "[entrypoint] Starting the Lead Generator backend..."
exec python -m app.main
