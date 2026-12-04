# 威能智能供暖系统 · Vaillant SmartHeat for Home Assistant

[![Open your Home Assistant instance and show the add add-on repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjelinfu%2Fvaillant-smart-heat)

专为 **威能（Vaillant）锅炉 + 全屋暖气片（机械温控阀）+ 小米/Aqara 温湿度计** 打造的 Home Assistant 全栈智能供暖控制 Add-on，支持作为 **HAOS 加载项（预构建多架构镜像 + 自动更新）** 运行，也支持在本地开发机独立启动调试。

---

## 核心特性

1. **实体自动扫描与三模式自适应驱动**
   - 自动扫描 HA 中的威能网关实体，智能识别并切换最优控制模式：
     - **Mode A（出水温度直控）**：直接按负荷连续调节采暖目标出水温度，精准省气。
     - **Mode B（动态补偿曲线调优）**：在保留室外气候补偿基础上动态调整补偿斜率。
     - **Mode C（虚拟室温偏置引导）**：兼容仅暴露标准 `climate.*` 的原厂网关（如威能 `familyCONNECT` / 温暖家 / myVAILLANT），自动抵消原厂单面板温度误判。
2. **多房间时段加权 & 0.1°C 精准调温 & 开窗识别**
   - 白天与夜间分时段设置不同房间权重（100% 联动平衡），支持 `0.1°C` 精准步进控温。
   - 检测到房间短时骤降（疑似开窗通风）自动剔除该房间权重，防止锅炉盲目猛烧。
3. **室内外双闭环 + 趋势预测 & TRV 憋水预警**
   - 结合室外气温与 HA 天气预报未来变化前馈，叠加室内升温斜率（`°C/h`）阻尼回调，消除暖气片余热过冲。
   - 具备最小连续燃烧/停机冷却防频繁启停保护，并对机械温控阀（TRV）憋水异常自动预警。
4. **威能网关与生活热水（DHW）集成**
   - 自动解析燃烧、循环水泵、风机、eBUS 通信、Wi-Fi 信号及锅炉/网关故障码并支持 HA 推送告警；支持生活热水 `0.5°C` 快捷控温与以立方米（`m³`）为主的燃气消耗复盘统计。
5. **审批式纯中文自学习与一键回滚**
   - 持续记录 SQLite 时序数据，在干净采样窗口上生成纯中文结论与参数优化提案，需人工确认 **「采纳并生效」** 或 **「忽略」**，并支持任意历史版本一键回滚。

---

## 1. 在 HAOS 中作为 Add-on 安装（推荐 · 支持自动更新）

1. 点击上方 **Add Repository to My Home Assistant** 徽章，或在 Home Assistant 中手动进入：
   **设置 → 应用（加载项） → 加载项商店 → 右上角三点菜单 → 仓库（Repositories）**，添加仓库地址：
   ```text
   https://github.com/jelinfu/vaillant-smart-heat
   ```
2. 刷新商店后找到 **「威能智能供暖 SmartHeat」**，点击 **安装**（将直接从 GHCR 拉取对应 `aarch64` / `amd64` 预构建镜像）。
3. 推荐打开加载项界面的四个开关：
   - **开机启动 (Start on boot)**
   - **看门狗 (Watchdog)**
   - **自动更新 (Auto update)**
   - **在侧边栏中显示 (Show in sidebar)**
4. 启动后既可在 HA 侧边栏使用，也可直接通过 `http://<HAOS局域网IP>:8099/` 在 iPhone Safari 打开并「添加到主屏幕」作为 PWA 应用。

> 若之前通过其它方式运行过 SmartHeat，可在首次启动本加载项前将已有数据库放到 `/share/vaillant-smart-heat/smartheat.db`，系统会自动导入到 `/data/smartheat.db`。此后每次自动更新或重启均会完整保留 `/data/smartheat.db`。

---

## 2. 本地开发启动（Mac / Linux）

```bash
git clone https://github.com/jelinfu/vaillant-smart-heat.git
cd vaillant-smart-heat
./start.sh
```

启动后在浏览器打开 `http://localhost:8099`。首次启动默认处于 **「演示沙盒 + 观察模式（Shadow Mode）」**，不会向真实锅炉下发控制指令；在 **「连接与实体向导」** 中填入 HA 地址与长期访问令牌并扫描绑定后，建议先观察运行再开启 **「自动接管」**。
