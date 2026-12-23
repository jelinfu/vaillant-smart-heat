"""Rate-limited Home Assistant push notifications for SmartHeat anomalies."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any, Dict, List, Optional, Set

from .ha_client import HAClient
from .models import BoilerStatus, HAConfig, ThermalStatus

logger = logging.getLogger("smartheat.notifier")


class AlertNotifier:
    """Dispatches deduplicated, rate-limited hardware, sensor, and calendar alerts via HA."""

    def __init__(self, ha_client: HAClient) -> None:
        self.ha_client = ha_client
        self._notified_at: Dict[str, datetime] = {}
        self._previously_offline_rooms: Set[str] = set()

    async def send_rate_limited_alert(
        self,
        ha_cfg: HAConfig,
        key: str,
        title: str,
        message: str,
        now_utc: datetime,
        cooldown_minutes: int = 120,
    ) -> None:
        if not ha_cfg.notify_enabled or not ha_cfg.notify_service:
            return
        last_sent = self._notified_at.get(key)
        if last_sent is not None and (now_utc - last_sent) < timedelta(minutes=cooldown_minutes):
            return
        try:
            await self.ha_client.send_notification(ha_cfg.notify_service, title, message)
            self._notified_at[key] = now_utc
        except Exception as exc:
            logger.warning("Failed to send HA notification (%s): %s", key, exc)

    async def process_notifications(
        self,
        ha_cfg: HAConfig,
        now_utc: datetime,
        rooms: List[Any],
        thermal_status: ThermalStatus,
        boiler: BoilerStatus,
        calendar_warning: Optional[str] = None,
    ) -> None:
        """Evaluate sensor offline, TRV, cloud, fault, and low-battery alerts."""
        if calendar_warning:
            await self.send_rate_limited_alert(
                ha_cfg,
                "calendar_warning",
                "威能智能供暖：排班日历订阅提醒",
                calendar_warning,
                now_utc,
                cooldown_minutes=1440,
            )
        current_offline = {r.name for r in rooms if r.simulated}
        newly_offline = sorted(current_offline - self._previously_offline_rooms)
        recovered = sorted(self._previously_offline_rooms - current_offline)
        self._previously_offline_rooms = current_offline

        if newly_offline:
            await self.send_rate_limited_alert(
                ha_cfg,
                "sensor_offline",
                "威能智能供暖：传感器掉线（已启用曲线模拟）",
                f"{'、'.join(newly_offline)} 温湿度计已离线，系统已按近期曲线自动模拟室温维持供暖，请有空检查电池或网关连接。",
                now_utc,
            )
        if recovered:
            await self.send_rate_limited_alert(
                ha_cfg,
                "sensor_recovered",
                "威能智能供暖：传感器已恢复在线",
                f"{'、'.join(recovered)} 温湿度计已恢复数据上报，系统已自动切回真实传感器测温。",
                now_utc,
            )
        if thermal_status.trv_choking_alert and thermal_status.trv_alert_message:
            await self.send_rate_limited_alert(
                ha_cfg,
                "trv_choking",
                "威能智能供暖：暖气片水路预警",
                thermal_status.trv_alert_message,
                now_utc,
            )
        if boiler.gateway_offline:
            await self.send_rate_limited_alert(
                ha_cfg,
                "gateway_cloud_offline",
                "威能智能供暖：威能云端断线（已暂缓下发）",
                "检测到威能网关云端离线或主控实体不可用，系统已自动暂缓水温下发并隔离该时段数据，重连后将自动恢复同步。",
                now_utc,
                cooldown_minutes=60,
            )
        if boiler.need_refill_water:
            press_hint = f"（当前水压 {boiler.pressure_bar:.2f} bar）" if boiler.pressure_bar is not None else ""
            await self.send_rate_limited_alert(
                ha_cfg,
                "boiler_refill",
                "威能智能供暖：锅炉缺水/水压预警",
                f"检测到威能锅炉需要补水或系统水压偏低{press_hint}，请及时检查补水阀以免锅炉停机保护。",
                now_utc,
                cooldown_minutes=120,
            )
        if boiler.boiler_faults:
            await self.send_rate_limited_alert(
                ha_cfg,
                "boiler_fault",
                "威能智能供暖：锅炉硬件故障报警",
                f"威能网关上报锅炉故障代码：{'、'.join(boiler.boiler_faults)}，请尽快检查锅炉面板。",
                now_utc,
                cooldown_minutes=60,
            )
        if boiler.gateway_faults:
            await self.send_rate_limited_alert(
                ha_cfg,
                "gateway_fault",
                "威能智能供暖：网关通信故障报警",
                f"威能 familyCONNECT 网关上报故障代码：{'、'.join(boiler.gateway_faults)}，请检查网关状态。",
                now_utc,
                cooldown_minutes=60,
            )
        if boiler.ebus_ok is False:
            await self.send_rate_limited_alert(
                ha_cfg,
                "ebus_offline",
                "威能智能供暖：eBUS 总线通信中断",
                "威能网关与锅炉 eBUS 通信状态异常（断开），下发水温可能失效，请检查网关接线或供电。",
                now_utc,
                cooldown_minutes=60,
            )
        for r in rooms:
            if r.battery_pct is not None and r.battery_pct <= 15.0:
                await self.send_rate_limited_alert(
                    ha_cfg,
                    f"low_battery_{r.id}",
                    "威能智能供暖：传感器低电量提醒",
                    f"{r.name} 温湿度计电量仅剩 {r.battery_pct:.0f}%，建议尽快更换电池以防掉线。",
                    now_utc,
                    cooldown_minutes=720,
                )
