"""Rate-limited Home Assistant push notifications for SmartHeat anomalies."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, List, Optional, Set

from .ha_client import HAClient
from .models import BoilerStatus, HAConfig, ThermalStatus
from .numerics import sanitize_sensitive_text

logger = logging.getLogger("smartheat.notifier")


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_cooldown_key(event_type: str, target_id: Optional[str] = None) -> str:
    """Build granular cooldown key scoped by event type and target identifier."""
    evt = str(event_type or "").strip()
    if target_id is None:
        return evt
    tgt = str(target_id).strip()
    return f"{evt}:{tgt}" if tgt else evt


class AlertNotifier:
    """Dispatches deduplicated, rate-limited hardware, sensor, and calendar alerts via HA."""

    def __init__(
        self,
        ha_client: HAClient,
        cooldown_state: Optional[Dict[str, str]] = None,
    ) -> None:
        self.ha_client = ha_client
        self._notified_at: Dict[str, datetime] = {}
        self._previously_offline_rooms: Dict[str, str] = {}
        self._pending_tasks: Set[asyncio.Task[None]] = set()
        if cooldown_state:
            self.restore_cooldown_state(cooldown_state)

    def export_cooldown_state(self) -> Dict[str, str]:
        """Export rate-limit cooldown timestamps as ISO-8601 UTC strings for optional persistence."""
        return {k: _normalize_utc(v).isoformat() for k, v in self._notified_at.items()}

    def restore_cooldown_state(self, state: Optional[Dict[str, str]]) -> None:
        """Restore persisted cooldown timestamps, normalizing naive datetimes to UTC."""
        if not isinstance(state, dict):
            return
        for key, raw_ts in state.items():
            if not key or not isinstance(raw_ts, str):
                continue
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                self._notified_at[str(key)] = _normalize_utc(dt)
            except ValueError:
                continue

    async def drain(self) -> None:
        """Await any in-flight background notification tasks."""
        if not self._pending_tasks:
            return
        tasks = list(self._pending_tasks)
        await asyncio.gather(*tasks, return_exceptions=True)

    def _on_task_done(self, task: asyncio.Task[None], key: str) -> None:
        self._pending_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                "Background HA notification task failed (%s): %s",
                key,
                sanitize_sensitive_text(str(exc)),
            )

    async def _deliver(
        self,
        service: str,
        key: str,
        title: str,
        message: str,
        now_utc: datetime,
        prev_sent: Optional[datetime],
    ) -> None:
        safe_title = sanitize_sensitive_text(title)
        safe_message = sanitize_sensitive_text(message)
        try:
            await self.ha_client.send_notification(service, safe_title, safe_message)
            self._notified_at[key] = now_utc
        except Exception as exc:
            if prev_sent is None:
                self._notified_at.pop(key, None)
            else:
                self._notified_at[key] = prev_sent
            logger.warning(
                "Failed to send HA notification (%s): %s",
                key,
                sanitize_sensitive_text(str(exc)),
            )

    def schedule_rate_limited_alert(
        self,
        ha_cfg: HAConfig,
        key: str,
        title: str,
        message: str,
        now_utc: datetime,
        cooldown_minutes: int = 120,
        target_id: Optional[str] = None,
    ) -> Optional[asyncio.Task[None]]:
        """Schedule a non-blocking background alert task when an event loop is running."""
        if not ha_cfg.notify_enabled or not ha_cfg.notify_service:
            return None
        now_norm = _normalize_utc(now_utc)
        full_key = build_cooldown_key(key, target_id)
        last_sent = self._notified_at.get(full_key)
        if last_sent is not None and (now_norm - _normalize_utc(last_sent)) < timedelta(minutes=cooldown_minutes):
            return None
        loop = asyncio.get_running_loop()
        # Reserve slot immediately to avoid duplicate bursts before the task completes
        self._notified_at[full_key] = now_norm
        task = loop.create_task(
            self._deliver(ha_cfg.notify_service, full_key, title, message, now_norm, last_sent)
        )
        self._pending_tasks.add(task)
        task.add_done_callback(lambda t, k=full_key: self._on_task_done(t, k))
        return task

    async def send_rate_limited_alert(
        self,
        ha_cfg: HAConfig,
        key: str,
        title: str,
        message: str,
        now_utc: datetime,
        cooldown_minutes: int = 120,
        target_id: Optional[str] = None,
        background: bool = False,
    ) -> None:
        if not ha_cfg.notify_enabled or not ha_cfg.notify_service:
            return
        now_norm = _normalize_utc(now_utc)
        full_key = build_cooldown_key(key, target_id)
        last_sent = self._notified_at.get(full_key)
        if last_sent is not None and (now_norm - _normalize_utc(last_sent)) < timedelta(minutes=cooldown_minutes):
            return
        if background:
            try:
                self.schedule_rate_limited_alert(
                    ha_cfg,
                    key,
                    title,
                    message,
                    now_norm,
                    cooldown_minutes=cooldown_minutes,
                    target_id=target_id,
                )
                return
            except RuntimeError:
                pass
        await self._deliver(ha_cfg.notify_service, full_key, title, message, now_norm, last_sent)

    async def process_notifications(
        self,
        ha_cfg: HAConfig,
        now_utc: datetime,
        rooms: List[Any],
        thermal_status: ThermalStatus,
        boiler: BoilerStatus,
        calendar_warning: Optional[str] = None,
        background: bool = False,
    ) -> None:
        """Evaluate sensor offline, TRV, cloud, fault, and low-battery alerts."""
        now_norm = _normalize_utc(now_utc)
        if calendar_warning:
            await self.send_rate_limited_alert(
                ha_cfg,
                "calendar_warning",
                "威能智能供暖：排班日历订阅提醒",
                calendar_warning,
                now_norm,
                cooldown_minutes=1440,
                target_id="ics",
                background=background,
            )

        current_offline: Dict[str, str] = {}
        for r in rooms:
            if r.simulated:
                rid = str(getattr(r, "id", None) or r.name)
                current_offline[rid] = str(r.name)

        newly_offline_ids = sorted(set(current_offline.keys()) - set(self._previously_offline_rooms.keys()))
        recovered_ids = sorted(set(self._previously_offline_rooms.keys()) - set(current_offline.keys()))
        prev_offline_map = self._previously_offline_rooms
        self._previously_offline_rooms = current_offline

        for rid in newly_offline_ids:
            rname = current_offline[rid]
            await self.send_rate_limited_alert(
                ha_cfg,
                "sensor_offline",
                "威能智能供暖：传感器掉线（已启用曲线模拟）",
                f"{rname} 温湿度计已离线，系统已按近期曲线自动模拟室温维持供暖，请有空检查电池或网关连接。",
                now_norm,
                target_id=rid,
                background=background,
            )
        for rid in recovered_ids:
            rname = prev_offline_map[rid]
            await self.send_rate_limited_alert(
                ha_cfg,
                "sensor_recovered",
                "威能智能供暖：传感器已恢复在线",
                f"{rname} 温湿度计已恢复数据上报，系统已自动切回真实传感器测温。",
                now_norm,
                target_id=rid,
                background=background,
            )
        if thermal_status.trv_choking_alert and thermal_status.trv_alert_message:
            await self.send_rate_limited_alert(
                ha_cfg,
                "trv_choking",
                "威能智能供暖：暖气片水路预警",
                thermal_status.trv_alert_message,
                now_norm,
                target_id="system",
                background=background,
            )
        if boiler.gateway_offline:
            await self.send_rate_limited_alert(
                ha_cfg,
                "gateway_cloud_offline",
                "威能智能供暖：威能云端断线（已暂缓下发）",
                "检测到威能网关云端离线或主控实体不可用，系统已自动暂缓水温下发并隔离该时段数据，重连后将自动恢复同步。",
                now_norm,
                cooldown_minutes=60,
                target_id="gateway",
                background=background,
            )
        if boiler.need_refill_water:
            press_hint = f"（当前水压 {boiler.pressure_bar:.2f} bar）" if boiler.pressure_bar is not None else ""
            await self.send_rate_limited_alert(
                ha_cfg,
                "boiler_refill",
                "威能智能供暖：锅炉缺水/水压预警",
                f"检测到威能锅炉需要补水或系统水压偏低{press_hint}，请及时检查补水阀以免锅炉停机保护。",
                now_norm,
                cooldown_minutes=120,
                target_id="boiler",
                background=background,
            )
        if boiler.boiler_faults:
            fault_key = ",".join(sorted(str(f) for f in boiler.boiler_faults))
            await self.send_rate_limited_alert(
                ha_cfg,
                "boiler_fault",
                "威能智能供暖：锅炉硬件故障报警",
                f"威能网关上报锅炉故障代码：{'、'.join(boiler.boiler_faults)}，请尽快检查锅炉面板。",
                now_norm,
                cooldown_minutes=60,
                target_id=fault_key,
                background=background,
            )
        if boiler.gateway_faults:
            gw_fault_key = ",".join(sorted(str(f) for f in boiler.gateway_faults))
            await self.send_rate_limited_alert(
                ha_cfg,
                "gateway_fault",
                "威能智能供暖：网关通信故障报警",
                f"威能 familyCONNECT 网关上报故障代码：{'、'.join(boiler.gateway_faults)}，请检查网关状态。",
                now_norm,
                cooldown_minutes=60,
                target_id=gw_fault_key,
                background=background,
            )
        if boiler.ebus_ok is False:
            await self.send_rate_limited_alert(
                ha_cfg,
                "ebus_offline",
                "威能智能供暖：eBUS 总线通信中断",
                "威能网关与锅炉 eBUS 通信状态异常（断开），下发水温可能失效，请检查网关接线或供电。",
                now_norm,
                cooldown_minutes=60,
                target_id="ebus",
                background=background,
            )
        for r in rooms:
            if r.battery_pct is not None and r.battery_pct <= 15.0:
                await self.send_rate_limited_alert(
                    ha_cfg,
                    "low_battery",
                    "威能智能供暖：传感器低电量提醒",
                    f"{r.name} 温湿度计电量仅剩 {r.battery_pct:.0f}%，建议尽快更换电池以防掉线。",
                    now_norm,
                    cooldown_minutes=720,
                    target_id=str(getattr(r, "id", None) or r.name),
                    background=background,
                )
