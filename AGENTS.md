# Vaillant SmartHeat Workspace Rules

## Project Architecture
Home Assistant Add-on (`vaillant_smart_heat/`) built with FastAPI + SQLite (`backend/app/`) and React + Vite + Tailwind (`frontend/src/`), auto-published to GHCR (`aarch64`/`amd64`) via `.github/workflows/build.yaml`.

### Key Modules (`vaillant_smart_heat/`)
- **Control & Sensing**: `backend/app/{engine.py,controller.py,guard.py,fusion.py,learner.py}`
- **Smart V2 Features**: `backend/app/{work_calendar.py,billing.py,hydronic.py,weather.py}`
- **Persistence & API**: `backend/app/{database.py,models.py,ha_client.py,main.py,api/routes.py}`
- **Frontend Pages**: `frontend/src/pages/{Dashboard.tsx,Schedule.tsx,Analytics.tsx,Setup.tsx}` & `frontend/src/{App.tsx,api.ts,types.ts}`

## Verification Commands
- **Backend tests** (Python 3.9+): `cd vaillant_smart_heat/backend && .venv/bin/python3 -m pytest` (never run `.venv/bin/pytest` directly; its shebang predates the subfolder move).
- **Frontend build**: `cd vaillant_smart_heat/frontend && npm run build`

## Hard Constraints & Conventions
- Keep `vaillant_smart_heat/backend/requirements.txt` strictly pinned (`fastapi==0.128.8`, etc.); do NOT unpin dependencies.
- Maintain Python 3.9 syntax compatibility locally and Python 3.11 compatibility in Docker.
- When releasing a new version, update all 6 places: `config.yaml`, `backend/app/main.py`, `backend/app/api/routes.py`, `frontend/package.json`, `frontend/src/App.tsx`, and `CHANGELOG.md`.
- **Product Boundaries**: Keep the dashboard clean; no Scene Capsules, no DHW Boost ("畅洗模式"), and no boiler maintenance/health card. Keep eco setback gentle (`~19.9–20.0°C`) for pets.
- **Security**: Never commit, log, or print Home Assistant tokens, Apple Calendar ICS URLs, or GitHub PATs.
