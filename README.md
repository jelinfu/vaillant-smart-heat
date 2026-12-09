# 威能智能供暖系统 · Vaillant SmartHeat

[![Open your Home Assistant instance and show the add add-on repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjelinfu%2Fvaillant-smart-heat)
![Version](https://img.shields.io/badge/Version-v2.0.10-f59e0b?style=flat-square)
![Arch](https://img.shields.io/badge/HAOS%20Add--on-aarch64%20%7C%20amd64-03a9f4?style=flat-square)
![PWA](https://img.shields.io/badge/Mobile-PWA%20Ready-10b981?style=flat-square)

专为 **威能（Vaillant）燃气壁挂炉 + 全屋暖气片（机械温控阀 TRV）+ 小米/Aqara 温湿度计** 打造的 Home Assistant 全栈智能供暖控制 Add-on。它不只是一套「看天烧水」的温控脚本，而是围绕真实中国家庭采暖痛点打磨的闭环能源管家：支持作为 **HAOS 加载项（预构建多架构镜像 + 自动更新）** 运行，也可一键在本地沙盒独立体验。

![Vaillant SmartHeat 供暖驾驶舱总览](docs/images/dashboard.png)

---

## 核心亮点：源于真实居家的巧思设计

### 1. 告别耗电 GPS，用「日历订阅 + 家庭在室防抖」搞定多人弹性作息
很多家庭成员作息并不固定，手机后台常驻地理围栏定位既费电又容易误判。SmartHeat 采用**零手机耗电的双引擎方案**：
- **通用 ICS 日历订阅 + 通勤时间感知**：支持 iCloud / Google / 飞书 / 钉钉等任意 `webcal://` 或 `https://` 日历订阅链接（关键词匹配），自动按你设定的「提前出门时间」进入温和节能档，并留足居家宠物舒适底线（如 `19.9°C`）；下班时按通勤时长提前预热，并在温和天气下启用低负荷预热兜底水温，保证推门即暖。
- **多人在室联动 + 10 分钟防抖**：接入 HomeKit「最后一人离开 / 任意一人回家」虚拟开关，或 HA 原生 `zone.home` / 存在传感器；只要有家人留守或提前归来，系统即刻保持或恢复舒适温度并触发可一键取消的「到家速暖」；全员离开做 **10 分钟防抖**，彻底避免门磁或网关瞬断导致的误关停。

### 2. 零额外硬件的「全屋水力平衡自诊断」
不换电动温控阀、不装回水支路温度计，也能调平全屋冷热不均：
- 系统自动识别并聚类「有效连续燃烧升温波段」，剔除恒温小火和自然降温干扰；
- 按时间窗口量化每个房间的真实升温斜率（`°C/h`）与稳态温差，直接给出哪组暖气片机械温控阀（TRV）该**顺时针关小**、哪组该**逆时针开大**的实操建议，并在憋水异常时提前预警。

### 3. 算得清的「阶梯气价账单 + 抄表校准」
把抽象的锅炉参数翻译成日常感知：
- 内置本地燃气**一 / 二 / 三阶梯气价配置**，实时折算今日、昨日与本月采暖燃气量（`m³`）和电费级清晰度的人民币账单（`¥`）；
- 支持随时输入燃气表实抄读数进行校准，并可在趋势页直接模拟「降 0.5°C 一周能省多少钱」。

### 4. 室内外双闭环 + 7 天天气前馈 + 审批式自学习
- **多房间分时段加权**：白天侧重客厅/书房、夜间侧重卧室，权重滑块 100% 自动平衡；开窗通风导致室温骤降时自动隔离该房间权重，防止锅炉盲目猛烧。
- **防过冲趋势阻尼与停机保护**：叠加未来 2 小时天气前馈、7 天未来寒潮用气预估与室内升温斜率（`°C/h`）阻尼，在暖气片余热尚未散尽前提前收火；并守住最小燃烧/冷却时长护栏，拒绝频繁点火。
- **纯中文自学习与安全审批**：定期分析历史干净采样窗口（自动过滤手动调低目标温后的自然降温滑行期），输出通俗中文调优建议，需人工点击 **「采纳并生效」** 才写入参数，且支持任意历史版本一键回滚。

### 5. 全系威能网关三模式自适应（Mode A / B / C）
接入后自动扫描 Home Assistant 实体并匹配最佳驱动方式，同时集成威能锅炉水泵、风机、eBUS 通信、Wi-Fi 信号、缺水故障告警及生活热水（DHW）`0.5°C` 快捷控温：
- **Mode A（出水温度直控）**：连续下发目标采暖水温，效率最高、最省气；
- **Mode B（动态补偿曲线调优）**：在气候补偿曲线上动态修正斜率；
- **Mode C（虚拟室温偏置引导）**：兼容仅暴露标准 `climate.*` 的原厂网关（如威能 `familyCONNECT` / 温暖家 / myVAILLANT），自动抵消原厂单面板测温偏差。

---

## 界面一览

| 供暖驾驶舱 · 双闭环实况 & 7 天天气 | 排程与权重 · 数字孪生 & 多房间权重 |
| :---: | :---: |
| ![供暖驾驶舱](docs/images/dashboard.png) | ![排程与权重](docs/images/schedule.png) |
| **实时掌握**：全屋加权室温、锅炉水路实况、生活热水与未来 7 天天气趋势 | **可视化排班**：24 小时室温数字孪生推演、分时段权重分配、日历订阅与在室联动 |

| 趋势与自学习 · 水力平衡 & 曲线复盘 | 连接与实体向导 · 自动扫描 & 三模式识别 |
| :---: | :---: |
| ![趋势与自学习](docs/images/analytics.png) | ![连接与实体向导](docs/images/setup.png) |
| **深度复盘**：全屋升温速率诊断、四线同框追踪、阶梯气价账单与自学习提案 | **零门槛上手**：一键扫描 HA 实体、Demo 沙盒演练与观察/接管安全切换 |

---

## 智能控温决策链路

```mermaid
flowchart LR
    A["小米/Aqara 多房间传感器"] --> B["开窗识别 + 时段加权室温"]
    C["排班日历订阅 (ICS) + 家庭在室防抖"] --> D["当前有效目标室温 (离家节能/通勤预热/正常)"]
    E["室外温度 + HA 未来天气预报"] --> F["室内外双闭环 PID + 斜率防过冲"]
    B --> F
    D --> F
    F --> G["最小启停护栏 & 憋水保护"]
    G --> H["威能锅炉 Mode A/B/C 下发"]
    H --> I["SQLite 时序记录 -> 水力平衡 / 阶梯账单 / 自学习"]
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
- 此后所有排程、自学习记录、抄表校准与配置均持久化保存在 `/data/smartheat.db`，加载项重启或自动升级版本均不会丢失历史数据。

</details>

<details>
<summary><b>本地开发与演示沙盒模式启动（Mac / Linux）</b></summary>

```bash
git clone https://github.com/jelinfu/vaillant-smart-heat.git
cd vaillant-smart-heat
./start.sh
```

启动后浏览器访问 `http://localhost:8099`。首次启动默认处于 **「本地演示沙盒 + 观察模式（只算不下发）」**，不会控制真实锅炉，适合体验完整 UI、水力平衡诊断与 24 小时数字孪生推演。

如需连接真实 Home Assistant，可在 **「连接与实体向导」** 中填入 HA 地址与长期访问令牌并扫描绑定实体，先观察 1–2 个采暖周期确认建议水温合理后，再切换至 **「自动接管模式」**。

</details>
