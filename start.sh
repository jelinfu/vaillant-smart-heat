#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

ADDON_DIR="${ROOT_DIR}/vaillant_smart_heat"
if [ "${1:-}" = "--sandbox" ]; then
  export SMARTHEAT_DATA_DIR="${ROOT_DIR}/data_sandbox"
  echo "[SmartHeat] 以独立离线演示沙盒目录启动：${SMARTHEAT_DATA_DIR}"
else
  export SMARTHEAT_DATA_DIR="${SMARTHEAT_DATA_DIR:-${ROOT_DIR}/data}"
fi
export SMARTHEAT_FRONTEND_DIST="${SMARTHEAT_FRONTEND_DIST:-${ADDON_DIR}/frontend/dist}"

if [ ! -d "${ADDON_DIR}/backend/.venv" ]; then
  echo "[SmartHeat] 正在创建 Python 虚拟环境并安装依赖..."
  python3 -m venv "${ADDON_DIR}/backend/.venv"
  "${ADDON_DIR}/backend/.venv/bin/python3" -m pip install -r "${ADDON_DIR}/backend/requirements.txt"
fi

if [ ! -f "${ADDON_DIR}/frontend/dist/index.html" ]; then
  echo "[SmartHeat] 正在构建前端界面..."
  (cd "${ADDON_DIR}/frontend" && npm install && npm run build)
fi

echo "[SmartHeat] 启动威能智能供暖控制台 -> http://localhost:8099"
exec "${ADDON_DIR}/backend/.venv/bin/python3" -m uvicorn app.main:app --app-dir "${ADDON_DIR}/backend" --host 0.0.0.0 --port 8099
