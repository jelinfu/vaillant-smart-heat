# 威能智能供暖 SmartHeat

专为 **威能（Vaillant）锅炉 + 全屋暖气片（机械温控阀）+ 多房间温湿度传感器** 打造的 Home Assistant 全栈智能供暖控制加载项（**V5.0**：双锅炉物理策略、统一 5 态热力状态机、多房间单向风扇协同、历史闭环回放沙盒与结构化自学习 3.0）。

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

## 历史数据自动迁移与 V4 → V5 无损升级

如果启动前尚未存在 `/data/smartheat.db`，且在 `/share/vaillant-smart-heat/smartheat.db` 中放入了已有数据库备份，加载项在启动时会自动完成一次性导入，并保留全部排程、房间权重、燃气校准系数与历史时序曲线。

从 `V1–V4` 升级至 **`V5.0.0`** 时，启动流程会在任何表结构修改前先原子备份原始库至 `/data/smartheat.v4.bak.db`，再无损迁移房间传感器、风扇绑定、排程、在室规则、阶梯气价及历史遥测结构化枚举；日常版本升级（无论手动重建或自动更新）均会 **100% 自动保留** `/data/smartheat.db`。如需回退 `:4.2.1` 或 `:4.1.3`，切换镜像并还原 `/data/smartheat.v4.bak.db` 即可。

---

## 访问方式与手机端 PWA

- **HA 侧边栏（Ingress）**：直接在 Home Assistant 左侧边栏点击 **「威能智能供暖」** 打开。
- **独立端口直连 & iPhone 主屏幕应用**：默认映射 `8099` 端口，可在局域网或 VPN 中使用 Safari 访问 `http://<HAOS_IP>:8099/` 并通过 **分享 → 添加到主屏幕** 作为独立 PWA 使用。

---

## 加载项配置选项

```yaml
log_level: info # 可选: debug | info | warning | error
```
