#!/usr/bin/env bash
# Starts the dashboard and guard. Secrets come from the environment or from a local .env file (never committed).
cd "$(dirname "$0")"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
PY="${PYTHON:-python3}"
# caffeinate (macOS) keeps the computer from idle-sleeping while the guard runs.
if command -v caffeinate >/dev/null 2>&1; then exec caffeinate -i "$PY" -u pump_app.py; else exec "$PY" -u pump_app.py; fi
