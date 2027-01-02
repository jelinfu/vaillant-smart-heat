# 威能智能供暖 SmartHeat

专为 **威能（Vaillant）锅炉 + 全屋暖气片（机械温控阀）+ 多房间温湿度传感器** 打造的 Home Assistant 全栈智能供暖控制加载项（**V5.1**：双锅炉物理策略、统一 5 态热力状态机、多房间单向风扇协同、历史闭环回放沙盒、结构化自学习 3.0 与安全/发布全链路加固）。

---

## 安装与零配置接入

1. 安装本加载项后，推荐在加载项信息页打开以下开关：
   - **开机启动 (Start on boot)**
   - **看门狗 (Watchdog)**
   - **自动更新 (Auto update)**（开启后支持 GitHub 仓库版本更新自动拉取镜像升级）
   - **在侧边栏中显示 (Show in sidebar)**
2. 启动加载项后，系统会自动通过 Home Assistant **Supervisor 内网通道（`SUPERVISOR_TOKEN`）** 免密连接本机 HA Core，无需手动填写 `ha_url` 或长期令牌。
3. 首次进入 **「连接与实体向导」** 点击一键扫描与自动推荐绑定即可开始运行。

---

## V5.1 模块架构概览

- **控制闭环与热力学**：`engine.py`（编排与并发锁）、`thermal_fsm.py`（统一 5 态状态机）、`boiler_strategy.py`（双锅炉物理策略）、`boiler_parser.py`（威能状态与 S 码解析）、`fan_synergy.py`（多房间单向风扇协同）
- **感知、在室、排程与天气**：`fusion.py`（多源融合与开窗/阻尼保护）、`occupancy.py`（ICS 日历与防宠物在室融合）、`schedule_engine.py`（排程单一真源）、`weather.py`（天气预报与缓存）、`discovery.py`（实体扫描与拼音后缀匹配）
- **能耗、平衡、自学习与回放**：`gas_ledger.py`（北京时间零点燃气账本）、`billing.py`（阶梯气价估算）、`hydronic.py`（水力平衡顾问）、`learner.py`（结构化自学习 3.0）、`replay.py`（历史闭环回放沙盒）
- **平台与可靠性基础**：`database.py`（SQLite WAL 单连接复用）、`migration.py`（原子备份与无损迁移）、`models.py`（契约校验与凭据脱敏）、`ha_client.py`（WS/HTTP 连接池与容错）、`reliability.py`（自愈看门狗与对账）、`notifier.py`（推送通知）、`clock.py`（确定性时钟）、`numerics.py`（数值有限性与脱敏工具）、`version.py`（`APP_VERSION` 版本单一真源）

---

## 历史数据自动迁移与 V4 → V5 无损升级

如果启动前尚未存在 `/data/smartheat.db`，且在 `/share/vaillant-smart-heat/smartheat.db` 中放入了已有数据库备份，加载项在启动时会自动完成一次性导入（若存在伴生 `-wal` / `-shm` 文件将一并复制，防止 SQLite WAL 未落盘数据丢失），并保留全部排程、房间权重、燃气校准系数与历史时序曲线。

从 `V1–V4` 升级至 **`V5.0 / V5.1`** 时，启动流程会在任何表结构修改前先原子备份原始库至 `/data/smartheat.v4.bak.db`（通过同目录临时文件 + 原子替换写入），再无损迁移房间传感器、风扇绑定、排程、在室规则、阶梯气价及历史遥测结构化枚举；日常版本升级（无论手动重建或自动更新）均会 **100% 自动保留** `/data/smartheat.db`。如需回退 `:5.0.5`、`:4.2.1` 或 `:4.1.3`，切换对应镜像（跨大版本回退时还原 `/data/smartheat.v4.bak.db`）即可。

---

## 访问方式、安全边界与手机端 PWA

- **HA 侧边栏（Ingress · 推荐）**：直接在 Home Assistant 左侧边栏点击 **「威能智能供暖」** 打开，默认复用 HA 鉴权边界。
- **独立端口直连 & iPhone 主屏幕应用**：默认映射 `8099` 端口，可在局域网或 VPN 中使用 Safari 访问 `http://<HAOS_IP>:8099/` 并通过 **分享 → 添加到主屏幕** 作为独立 PWA 使用。
- **凭据脱敏与 CORS 收窄**：自 `V5.1.0` 起，API 响应不再明文回传 `ha_token` 或 `ics_url`（仅返回 `*_configured` 布尔标志，更新时留空保持原值）；默认关闭通配符 `CORS *`（仅当显式配置环境变量 `SMARTHEAT_CORS_ORIGINS` 时启用），且上游异常响应自动脱敏 URL 与 Bearer 凭据。
- **容器健康探针与最小镜像**：生产镜像内置基于 Python 标准库 `/api/health` 的 `HEALTHCHECK` 探针，并将 `pytest`/`httpx` 拆分至 `backend/requirements-dev.txt`，仅打包锁死版本的生产依赖。

---

## 加载项配置选项

```yaml
log_level: info # 可选: debug | info | warning | error
```
