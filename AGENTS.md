# Vaillant SmartHeat 工作区规范（V5.1）

## 项目架构
Home Assistant Add-on（`vaillant_smart_heat/`），后端采用 FastAPI + SQLite（`backend/app/`），前端采用 React + Vite + Tailwind（`frontend/src/`），通过 `.github/workflows/build.yaml` 自动构建并发布至 GHCR（`aarch64` / `amd64`）。

### 核心模块（`vaillant_smart_heat/`）
- **控制编排与热力引擎**：`backend/app/{engine.py,thermal_fsm.py,boiler_strategy.py,boiler_parser.py,fan_synergy.py}`
- **感知、在室、排程与天气**：`backend/app/{fusion.py,occupancy.py,schedule_engine.py,weather.py,discovery.py}`
- **水力、自学习、燃气与回放**：`backend/app/{hydronic.py,learner.py,gas_ledger.py,billing.py,replay.py}`
- **平台、可靠性与基础设施**：`backend/app/{database.py,migration.py,models.py,ha_client.py,reliability.py,notifier.py,clock.py,numerics.py,version.py,main.py,api/routes.py}`
- **前端页面与核心入口**：`frontend/src/pages/{Dashboard.tsx,Schedule.tsx,Analytics.tsx,SetupWizard.tsx}` 与 `frontend/src/{App.tsx,api.ts,types.ts}`

## 验证命令
- **后端测试**（Python 3.9+）：`cd vaillant_smart_heat/backend && .venv/bin/python3 -m pytest`（严禁直接运行 `.venv/bin/pytest`，其 shebang 早于子目录迁移）。
- **前端构建**：`cd vaillant_smart_heat/frontend && npm run build`

## 硬性约束与规范
- **依赖严格锁死**：`vaillant_smart_heat/backend/requirements.txt` 仅含生产依赖，`vaillant_smart_heat/backend/requirements-dev.txt` 以 `-r requirements.txt` 继承并承载测试依赖（`pytest`、`httpx`）；两份文件所有版本必须严格精确锁死（`==x.y.z`），严禁解除锁定。
- **Python 兼容性**：本地维持 Python 3.9 语法兼容（`from __future__ import annotations`），Docker 镜像兼容 Python 3.11。
- **时间确定性**：除 `backend/app/clock.py` 外，业务代码禁止直接调用 `datetime.now()` / `datetime.utcnow()`，统一通过注入 `Clock` 获取时间。
- **版本单一真源与发版核对**：`backend/app/version.py`（`APP_VERSION`）是 `backend/app/main.py` 与 `backend/app/api/routes.py` 的版本单一真源。发版时仍需核对 6 处：`vaillant_smart_heat/config.yaml`、`vaillant_smart_heat/backend/app/version.py`、`vaillant_smart_heat/frontend/package.json`、`vaillant_smart_heat/frontend/src/App.tsx`、`vaillant_smart_heat/CHANGELOG.md` 首个版本标题，以及 `main.py` / `routes.py` 对 `APP_VERSION` 的引用校验。
- **产品边界**：保持驾驶舱简洁；禁止新增 Scene Capsules、DHW Boost（“畅洗模式”）及锅炉维保/健康卡片。离家节能回退保持宠物友好温和值（默认 `~19.9–20.0°C`，后端护栏不激进降温）。
- **安全与隐私红线**：绝不提交、记录、回显或打印任何 Home Assistant Token、Apple Calendar / 私有 ICS URL、GitHub PAT 或 `.env`。默认响应模型对凭据仅返回脱敏状态标志。
