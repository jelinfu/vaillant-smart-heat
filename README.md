# 威能智能供暖系统 · Vaillant SmartHeat

[![Open your Home Assistant instance and show the add add-on repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjelinfu%2Fvaillant-smart-heat)
![Version](https://img.shields.io/badge/Version-v5.0.3-f59e0b?style=flat-square)
![Arch](https://img.shields.io/badge/HAOS%20Add--on-aarch64%20%7C%20amd64-03a9f4?style=flat-square)
![PWA](https://img.shields.io/badge/Mobile-PWA%20Ready-10b981?style=flat-square)

专为 **威能（Vaillant）燃气壁挂炉 + 全屋暖气片（机械温控阀 TRV）+ 小米/Aqara 温湿度计** 打造的 Home Assistant 全栈智能供暖控制 Add-on。它不只是一套「看天烧水」的温控脚本，而是围绕真实中国家庭采暖痛点打磨的闭环能源管家：支持作为 **HAOS 加载项（预构建多架构镜像 + 自动更新）** 运行，也可一键在本地沙盒独立体验。

![Vaillant SmartHeat 供暖驾驶舱总览](docs/images/dashboard.png)

---

## 核心亮点：源于真实居家的巧思设计

### 1. 告别耗电 GPS，用「日历订阅 + 家庭在室防抖」搞定多人弹性作息
很多家庭成员作息并不固定，手机后台常驻地理围栏定位既费电又容易误判。SmartHeat 采用**零手机耗电的双引擎方案**：
- **通用 ICS 日历订阅 + 通勤时间感知**：支持 iCloud / Google / 飞书 / 钉钉等任意 `webcal://` 或 `https://` 日历订阅链接（关键词匹配），自动按你设定的「提前出门时间」进入温和节能档，并留足居家宠物舒适底线（如 `19.9°C`）；下班时按通勤时长提前预热，并在温和天气下启用低负荷预热兜底水温，保证推门即暖。
- **多实体 OR 融合 + 可调 15 分钟防抖**：同时勾选多个 `person.*` / `device_tracker.*` / HomeKit 开关 / `zone.home` 互为备份（任一在室即维持舒适，全员离开确认防抖默认 `15 分钟`，可随时自定义），防止单一手机或地理围栏漏触发；归来自动触发可一键取消的「到家速暖」。

### 2. 零额外硬件的「全屋水力平衡自诊断」
不换电动温控阀、不装回水支路温度计，也能调平全屋冷热不均：
- 系统自动识别并聚类「有效连续燃烧升温波段」，剔除恒温小火和自然降温干扰；
- 按时间窗口量化每个房间的真实升温斜率（`°C/h`）与稳态温差，直接给出哪组暖气片机械温控阀（TRV）该**顺时针关小**、哪组该**逆时针开大**的实操建议，并在憋水异常时提前预警。

### 3. 算得清的「阶梯气价账单 + 抄表校准」
把抽象的锅炉参数翻译成日常感知：
- 内置本地燃气**一 / 二 / 三阶梯气价配置**，实时折算今日、昨日与本月采暖燃气量（`m³`）和电费级清晰度的人民币账单（`¥`）；
- 支持随时输入燃气表实抄读数进行校准，并可在趋势页直接模拟「降 0.5°C 一周能省多少钱」。

### 4. V5.0 双物理策略 + 统一 5 态机 + 闭环回放沙盒 + 自学习 3.0
- **双锅炉物理策略 & 显式 5 态 `ThermalFSM`**：默认 `standard_radiator`（常规炉+暖气片：`64–70°C` 高穿透燃烧 + `30°C` 零耗气待机 + `15 分钟` 斜率预测唤醒），并支持一键切换 `condensing_modulating`（冷凝炉：`38–58°C` 连续低温调制）；内置三通阀浴后柔和恢复、开窗隔离、单传感器挪动阻尼与气候补偿保底防冻。
- **多房间单向暖气片风扇协同**：按房间独立配置与试转（欠温分级、`0s` 急停、`150s` 低温确认、`180s/240s` 防抽风），仅强化本房间对流散热，绝不反向扰动锅炉水温设定。
- **意图驱动画像 + 零隐藏上限专家覆盖抽屉**：日常仅需选择锅炉类型与三档舒适预设（柔和省气 / 均衡舒适 / 强劲穿透）；专家覆盖项直接生效且支持一键清空恢复推荐预设。
- **历史闭环回放沙盒 & 结构化自学习 3.0**：在「趋势与自学习」页内置 `24/48/72h` What-If 回放对比，量化待机率、点火次数、`<64°C` 短循环时长与预计耗气变化；自学习 3.0 仅依据结构化遥测枚举校准曲线斜率、截距与预热速度，锁定死区与 `Kp/Kd` 并保留审批与一键回滚。
- **原子无损 V4→V5 迁移与热状态持久化**：旧版升级自动原子备份 `smartheat.v4.bak.db`，并跨重启恢复状态机检查点与 `CH_startTimes` / 软件消抖点火计数。

### 5. 全系威能网关三模式自适应 · 实时事件驱动 PWA
接入后自动扫描 Home Assistant 实体并匹配最佳驱动方式，通过 HA WebSocket 实时事件驱动（关键状态翻转 1.5s 防抖响应）与轻量分包 PWA（首屏极速加载、顶部/主卡滚动联动北京时间与同步活性锚点、复盘趋势图叠加洗浴/节能/燃烧事件底色图层），同时集成水泵、风机、eBUS 通信、缺水故障告警及生活热水 `0.5°C` 快捷控温：
- **Mode A（出水温度直控）**：连续下发目标采暖水温，效率最高、最省气；
- **Mode B（动态补偿曲线调优）**：在气候补偿曲线上动态修正斜率；
- **Mode C（虚拟室温偏置引导）**：兼容仅暴露标准 `climate.*` 的原厂网关（如威能 `familyCONNECT` / 温暖家 / myVAILLANT），自动抵消原厂单面板测温偏差。

---

## 界面一览

| 供暖驾驶舱 · 双闭环实况 & 7 天天气 | 排程与权重 · 数字孪生 & 多房间权重 |
| :---: | :---: |
| ![供暖驾驶舱](docs/images/dashboard.png) | ![排程与权重](docs/images/schedule.png) |
| **实时掌握**：全屋加权室温、实时同步时间、锅炉/生活热水与 7 天天气趋势 | **可视化排班**：24h 数字孪生推演、分时段权重、ICS 日历与多人在室融合 |

| 趋势与自学习 · 水力平衡 & 曲线复盘 | 连接与实体向导 · 自动扫描 & 三模式识别 |
| :---: | :---: |
| ![趋势与自学习](docs/images/analytics.png) | ![连接与实体向导](docs/images/setup.png) |
| **深度复盘**：历史闭环回放沙盒、事件底色复盘与结构化自学习 3.0 | **零门槛上手**：锅炉物理画像与舒适预设、多房间单向风扇协同与观察/接管切换 |

---

## 智能控温决策链路

```mermaid
flowchart LR
    A["小米/Aqara 多房间传感器"] --> B["SensorFusion (备路/开窗/挪动阻尼)"]
    C["ICS 日历 + 多实体 OR 在室融合"] --> D["ScheduleEngine + OccupancyEngine"]
    E["室外温度 + 天气预报 + 硬件状态"] --> F["统一 5 态 ThermalFSM + 双锅炉物理策略"]
    B --> F
    D --> F
    F --> G["Mode A/B/C 实时下发 + 重启热恢复"]
    F -.单向协同.-> H["MultiRoomFanSynergy (独立房间风扇)"]
    G --> I["SQLite 结构化遥测 -> 回放沙盒 / 水力诊断 / 自学习 3.0"]
```

---

## 快速安装（HAOS Add-on 推荐 · 支持自动更新）

1. 点击页首 **Add Repository to My Home Assistant** 徽章，或在 Home Assistant 中手动进入：  
   **设置 → 应用（加载项） → 加载项商店 → 右上角三点菜单 → 仓库（Repositories）**，填入仓库地址：
   ```text
   https://github.com/jelinfu/vaillant-smart-heat
   ```
2. 刷新商店后找到 **「威能智能供暖 SmartHeat」**，点击 **安装**（将从 GHCR 自动拉取对应 `aarch64` / `amd64` 预构建镜像）。
3. 安装后建议开启加载项页面的四个开关：
   - **开机启动 (Start on boot)**
   - **看门狗 (Watchdog)**
   - **自动更新 (Auto update)**
   - **在侧边栏中显示 (Show in sidebar)**
4. 启动后可在 HA 侧边栏直接操作，也可在局域网通过 `http://<HAOS局域网IP>:8099/` 使用手机 Safari「添加到主屏幕」作为独立 PWA 应用打开。

---

<details>
<summary><b>数据持久化与旧版数据库迁移说明</b></summary>

- 若此前通过源码或其它方式运行过 SmartHeat，可在首次启动本加载项前将原有的 `smartheat.db` 放入 HAOS 宿主机 `/share/vaillant-smart-heat/smartheat.db`，系统首次启动时会自动导入至 `/data/smartheat.db`。
- 从 `V1–V4` 升级至 **`V5.0.0`** 时，启动流程会在执行任何表结构变更前先通过 SQLite 原子备份生成 `/data/smartheat.v4.bak.db`，再无损迁移实体、排程、风扇绑定（`beta_booster` → `RoomSensorConfig.fan`）、在室规则（`work_calendar` → `occupancy`）、阶梯气价与历史遥测，并自动清理旧版易引发短循环的死区/`Kp`/`Kd`/`min_flow_temp` 残留；如需回退 `:4.2.1` 或 `:4.1.3`，只需切回对应镜像并将 `smartheat.v4.bak.db` 还原为 `smartheat.db` 即可。
- 此后所有排程、自学习记录、抄表校准与配置均持久化保存在 `/data/smartheat.db`，加载项重启或自动升级版本均不会丢失历史数据。

</details>

<details>
<summary><b>本地开发与演示沙盒模式启动（Mac / Linux）</b></summary>

```bash
git clone https://github.com/jelinfu/vaillant-smart-heat.git
cd vaillant-smart-heat
./start.sh --sandbox   # 独立离线演示沙盒目录 data_sandbox（推荐）
# 或 ./start.sh        # 使用默认 data/ 目录（亦尊重外部 SMARTHEAT_DATA_DIR）
```

启动后浏览器访问 `http://localhost:8099`。首次启动默认处于 **「本地演示沙盒 + 观察模式（只算不下发）」**，不会控制真实锅炉，适合体验完整 UI、水力平衡诊断与 24 小时数字孪生推演。

如需连接真实 Home Assistant，可在 **「连接与实体向导」** 中填入 HA 地址与长期访问令牌并扫描绑定实体，先观察 1–2 个采暖周期确认建议水温合理后，再切换至 **「自动接管模式」**。

</details>
