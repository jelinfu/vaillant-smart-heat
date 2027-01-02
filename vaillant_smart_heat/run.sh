#!/usr/bin/env bash
set -euo pipefail

export SMARTHEAT_DATA_DIR="${SMARTHEAT_DATA_DIR:-/data}"
export SMARTHEAT_FRONTEND_DIST="${SMARTHEAT_FRONTEND_DIST:-/app/frontend/dist}"

if [ ! -f "${SMARTHEAT_DATA_DIR}/smartheat.db" ] && [ -f "/share/vaillant-smart-heat/smartheat.db" ]; then
  mkdir -p "${SMARTHEAT_DATA_DIR}"
  cp "/share/vaillant-smart-heat/smartheat.db" "${SMARTHEAT_DATA_DIR}/smartheat.db"
  for suffix in -wal -shm; do
    if [ -f "/share/vaillant-smart-heat/smartheat.db${suffix}" ]; then
      cp "/share/vaillant-smart-heat/smartheat.db${suffix}" "${SMARTHEAT_DATA_DIR}/smartheat.db${suffix}"
    fi
  done
  echo "[SmartHeat] Migrated initial database from /share/vaillant-smart-heat/smartheat.db"
fi

LOG_LEVEL=$(python3 -c '
import json
try:
    with open("/data/options.json") as f:
        lvl = str(json.load(f).get("log_level", "info")).lower()
    print(lvl if lvl in ("debug", "info", "warning", "error") else "info")
except Exception:
    print("info")
')

exec uvicorn app.main:app --app-dir /app/backend --host 0.0.0.0 --port 8099 --log-level "${LOG_LEVEL}"
