"""Self-healing integration watchdog, command reconciler, and external HA heartbeat."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Literal, Optional, Tuple

from .models import ReliabilityConfig, ReliabilityEvent, ReliabilityStatus


def _parse_iso(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


@dataclass
class WatchdogDecision:
    """Output of one IntegrationWatchdog evaluation tick."""

    reload_targets: List[Tuple[Literal["sensors", "boiler"], str]] = field(default_factory=list)
    sensor_cohort_frozen: bool = False
    open_loop_failsafe: bool = False
    degraded_mode: Literal[
        "normal",
        "backup_sensor",
        "sensor_reloading",
        "open_loop_failsafe",
        "gateway_offline",
    ] = "normal"
    headline: str = ""
    alerts: List[Tuple[str, str, str, int]] = field(default_factory=list)  # (key, title, msg, cooldown_min)


class IntegrationWatchdog:
    """Detects silent sensor integration freezes & prolonged boiler disconnects, triggering safe HA reloads."""

    VERIFY_WINDOW_SEC: float = 180.0
    HARD_UNAVAIL_TRIGGER_SEC: float = 180.0

    def __init__(self) -> None:
        self._all_unavail_since: Optional[datetime] = None
        self._boiler_offline_since: Optional[datetime] = None
        self._sensor_reloads: Deque[datetime] = deque(maxlen=20)
        self._boiler_reloads: Deque[datetime] = deque(maxlen=20)
        self._pending_verify: Dict[str, datetime] = {}
        self._sensor_reload_failed: bool = False
        self._sensor_circuit_open: bool = False
        self._boiler_circuit_open: bool = False
        self._events: Deque[ReliabilityEvent] = deque(maxlen=25)
        self._last_backup_rooms: Tuple[str, ...] = ()

    def record_event(
        self,
        now: datetime,
        kind: str,
        target: str,
        message: str,
        ok: bool = True,
    ) -> None:
        self._events.appendleft(
            ReliabilityEvent(
                ts=now.isoformat(),
                kind=kind,  # type: ignore[arg-type]
                target=target,
                ok=ok,
                message=message,
            )
        )

    def _prune_24h(self, now: datetime) -> None:
        cutoff = now - timedelta(hours=24)
        while self._sensor_reloads and self._sensor_reloads[0] < cutoff:
            self._sensor_reloads.popleft()
        while self._boiler_reloads and self._boiler_reloads[0] < cutoff:
            self._boiler_reloads.popleft()

    def _can_reload(self, bucket: Deque[datetime], now: datetime, cfg: ReliabilityConfig) -> Tuple[bool, bool]:
        """Return (allowed, circuit_breaker_hit)."""
        if len(bucket) >= cfg.reload_max_per_24h:
            return False, True
        if bucket and (now - bucket[-1]).total_seconds() < float(cfg.reload_cooldown_minutes) * 60.0:
            return False, False
        return True, False

    def mark_reload_executed(self, now: datetime, kind: Literal["sensors", "boiler"], entity_id: str, ok: bool, detail: str = "") -> None:
        self._prune_24h(now)
        if kind == "sensors":
            self._sensor_reloads.append(now)
            self._pending_verify["sensors"] = now
            self.record_event(
                now,
                "sensor_reload",
                entity_id,
                detail or (f"触发传感器集成自愈重载（{entity_id}）" if ok else f"传感器集成重载失败: {detail}"),
                ok=ok,
            )
        else:
            self._boiler_reloads.append(now)
            self._pending_verify["boiler"] = now
            self.record_event(
                now,
                "boiler_reload",
                entity_id,
                detail or (f"触发威能网关集成自愈重载（{entity_id}）" if ok else f"威能网关集成重载失败: {detail}"),
                ok=ok,
            )

    def evaluate(
        self,
        now: datetime,
        cfg: ReliabilityConfig,
        cohort_silence_min: int,
        all_primary_unavail: bool,
        all_primary_simulated: bool,
        primary_entities: List[str],
        backup_room_names: List[str],
        in_deadband_hold: bool,
        flow_temp: Optional[float],
        recent_burn_min: float,
        gateway_offline: bool,
        boiler_entity: Optional[str],
    ) -> WatchdogDecision:
        self._prune_24h(now)
        decision = WatchdogDecision()

        # Track backup sensor takeover transitions for audit trail
        backup_tuple = tuple(sorted(backup_room_names))
        if backup_tuple != self._last_backup_rooms:
            if backup_tuple:
                self.record_event(
                    now,
                    "backup_failover",
                    "、".join(backup_tuple),
                    f"主传感器异常，已自动切换至备用温度探头（{'、'.join(backup_tuple)}）",
                    ok=True,
                )
                decision.alerts.append((
                    "backup_failover",
                    "威能智能供暖：已切换备用温度传感器",
                    f"{'、'.join(backup_tuple)} 主探头离线或冻结，已自动无感切至备用温度传感器继续控温。",
                    60,
                ))
            self._last_backup_rooms = backup_tuple

        # 1) Determine whether primary sensor cohort is physically frozen
        freeze_min = max(15, int(cfg.sensor_freeze_minutes))
        thermal_contradiction = (
            (in_deadband_hold and flow_temp is not None and flow_temp < 33.0)
            or (recent_burn_min >= 15.0 and flow_temp is not None and flow_temp >= 52.0)
        )
        cohort_frozen = bool(
            primary_entities
            and not backup_room_names
            and (
                (cohort_silence_min >= freeze_min and thermal_contradiction)
                or cohort_silence_min >= freeze_min * 2
            )
        )

        # 2) Track hard unavailability streak across all primary rooms
        if all_primary_unavail and primary_entities:
            if self._all_unavail_since is None:
                self._all_unavail_since = now
        else:
            self._all_unavail_since = None

        hard_unavail_triggered = bool(
            self._all_unavail_since is not None
            and (now - self._all_unavail_since).total_seconds() >= self.HARD_UNAVAIL_TRIGGER_SEC
        )

        sensor_trouble = cohort_frozen or hard_unavail_triggered
        if not sensor_trouble and not all_primary_simulated:
            # Healthy again -> verify pending sensor reload & clear failure flags
            if "sensors" in self._pending_verify:
                self._pending_verify.pop("sensors", None)
                self.record_event(now, "reload_verified", primary_entities[0] if primary_entities else "sensors", "传感器集成自愈重载后已恢复新鲜数据上报", ok=True)
                decision.alerts.append((
                    "sensor_reload_verified",
                    "威能智能供暖：传感器集成自愈成功",
                    "自动重载集成后温湿度数据已恢复正常上报，系统已切回双闭环精准控温。",
                    30,
                ))
            self._sensor_reload_failed = False
            self._sensor_circuit_open = False
        elif "sensors" in self._pending_verify:
            elapsed_v = (now - self._pending_verify["sensors"]).total_seconds()
            if elapsed_v >= self.VERIFY_WINDOW_SEC:
                self._pending_verify.pop("sensors", None)
                self._sensor_reload_failed = True
                self.record_event(now, "reload_failed", primary_entities[0] if primary_entities else "sensors", "传感器集成重载 3 分钟后仍无新读数，切入开环保底防冻", ok=False)
                decision.alerts.append((
                    "sensor_reload_failed",
                    "威能智能供暖：传感器自愈未恢复（已切开环保底）",
                    "已自动重载传感器集成，但 3 分钟后主力室温仍无刷新。系统已自动解除 30°C 死区，切换室外气候补偿保底供暖，请检查 HAOS 网关或传感器。",
                    60,
                ))

        if sensor_trouble and primary_entities:
            decision.sensor_cohort_frozen = cohort_frozen
            verifying_now = "sensors" in self._pending_verify
            if cfg.auto_reload_sensors and not verifying_now:
                allowed, breaker = self._can_reload(self._sensor_reloads, now, cfg)
                if allowed:
                    decision.reload_targets.append(("sensors", primary_entities[0]))
                    decision.alerts.append((
                        "sensor_auto_reload",
                        "威能智能供暖：检测到传感器集成假死，正在自动重载",
                        f"主力室温传感器已群体静默 {cohort_silence_min} 分钟（或全部不可用），已自动调用 HA 重载所属集成并将在 3 分钟后核验恢复。",
                        30,
                    ))
                elif breaker and not self._sensor_circuit_open:
                    self._sensor_circuit_open = True
                    self.record_event(
                        now,
                        "circuit_breaker",
                        primary_entities[0],
                        f"传感器集成 24 小时内已重载 {len(self._sensor_reloads)} 次触发熔断，停止自动重试并保持开环保底",
                        ok=False,
                    )
                    decision.alerts.append((
                        "sensor_circuit_breaker",
                        "威能智能供暖：传感器自愈熔断告警",
                        f"24 小时内已自动重载传感器集成 {len(self._sensor_reloads)} 次仍异常，已触发熔断停止重试并维持室外气候补偿保底供暖，请人工排查。",
                        120,
                    ))

            # Escalate to open-loop failsafe if reload disabled, already failed, or circuit breaker/cooldown active while stuck
            if not verifying_now and not decision.reload_targets:
                if (not cfg.auto_reload_sensors) or self._sensor_reload_failed or self._sensor_circuit_open or cohort_frozen:
                    decision.open_loop_failsafe = True

        # 3) Boiler gateway prolonged offline watchdog
        if gateway_offline and boiler_entity:
            if self._boiler_offline_since is None:
                self._boiler_offline_since = now
            offline_sec = (now - self._boiler_offline_since).total_seconds()
            if "boiler" in self._pending_verify and (now - self._pending_verify["boiler"]).total_seconds() >= self.VERIFY_WINDOW_SEC:
                self._pending_verify.pop("boiler", None)
                self.record_event(now, "reload_failed", boiler_entity, "威能网关集成重载 3 分钟后仍显示云端离线", ok=False)
            if (
                cfg.auto_reload_boiler
                and "boiler" not in self._pending_verify
                and offline_sec >= float(cfg.boiler_offline_reload_minutes) * 60.0
            ):
                allowed, breaker = self._can_reload(self._boiler_reloads, now, cfg)
                if allowed:
                    decision.reload_targets.append(("boiler", boiler_entity))
                    decision.alerts.append((
                        "boiler_auto_reload",
                        "威能智能供暖：威能网关离线超时，正在自动重载集成",
                        f"检测到威能云端已持续离线满 {int(offline_sec // 60)} 分钟，已自动调用 HA 重载威能集成。",
                        30,
                    ))
                elif breaker and not self._boiler_circuit_open:
                    self._boiler_circuit_open = True
                    self.record_event(
                        now,
                        "circuit_breaker",
                        boiler_entity,
                        f"威能集成 24 小时内已重载 {len(self._boiler_reloads)} 次触发熔断，停止自动重试",
                        ok=False,
                    )
        else:
            if "boiler" in self._pending_verify:
                self._pending_verify.pop("boiler", None)
                self.record_event(now, "reload_verified", boiler_entity or "boiler", "威能网关集成自愈重载后已恢复云端在线", ok=True)
            self._boiler_offline_since = None
            self._boiler_circuit_open = False

        # 4) Compose high-level degraded mode & compact headline for Dashboard banner
        if gateway_offline:
            decision.degraded_mode = "gateway_offline"
            decision.headline = "威能云端已断线，已暂缓下发等待重连"
        elif decision.open_loop_failsafe:
            decision.degraded_mode = "open_loop_failsafe"
            decision.headline = "主力室温传感器冻结/失联，已切换室外气候补偿保底供暖"
        elif "sensors" in self._pending_verify or any(k == "sensors" for k, _ in decision.reload_targets):
            decision.degraded_mode = "sensor_reloading"
            decision.headline = "检测到传感器集成异常，正在自动重载自愈中"
        elif backup_room_names:
            decision.degraded_mode = "backup_sensor"
            decision.headline = f"{'、'.join(backup_room_names)} 已切换备用温度探头控温"
        else:
            decision.degraded_mode = "normal"
            decision.headline = ""

        return decision

    def build_status(
        self,
        now: datetime,
        decision: WatchdogDecision,
        cohort_silence_min: int,
        reconcile_pending: bool,
        reconcile_retries_today: int,
        heartbeat_last_sent_at: Optional[str],
    ) -> ReliabilityStatus:
        self._prune_24h(now)
        return ReliabilityStatus(
            degraded_mode=decision.degraded_mode,
            headline=decision.headline,
            cohort_silence_min=cohort_silence_min,
            sensor_reloads_24h=len(self._sensor_reloads),
            boiler_reloads_24h=len(self._boiler_reloads),
            circuit_breaker_open=bool(self._sensor_circuit_open or self._boiler_circuit_open),
            reconcile_pending=reconcile_pending,
            reconcile_retries_today=reconcile_retries_today,
            heartbeat_last_sent_at=heartbeat_last_sent_at,
            recent_events=list(self._events)[:20],
        )

    def export_state(self) -> Dict[str, Any]:
        return {
            "sensor_reloads": [ts.isoformat() for ts in self._sensor_reloads],
            "boiler_reloads": [ts.isoformat() for ts in self._boiler_reloads],
            "sensor_circuit_open": self._sensor_circuit_open,
            "boiler_circuit_open": self._boiler_circuit_open,
            "events": [ev.model_dump() for ev in list(self._events)[:20]],
        }

    def restore_state(self, data: Dict[str, Any], now: datetime) -> None:
        if not isinstance(data, dict):
            return
        cutoff = now - timedelta(hours=24)
        self._sensor_reloads.clear()
        for raw in data.get("sensor_reloads") or []:
            dt = _parse_iso(raw)
            if dt is not None and dt >= cutoff:
                self._sensor_reloads.append(dt)
        self._boiler_reloads.clear()
        for raw in data.get("boiler_reloads") or []:
            dt = _parse_iso(raw)
            if dt is not None and dt >= cutoff:
                self._boiler_reloads.append(dt)
        self._sensor_circuit_open = bool(data.get("sensor_circuit_open", False)) and bool(self._sensor_reloads)
        self._boiler_circuit_open = bool(data.get("boiler_circuit_open", False)) and bool(self._boiler_reloads)
        self._events.clear()
        for raw_ev in data.get("events") or []:
            if isinstance(raw_ev, dict):
                try:
                    self._events.append(ReliabilityEvent.model_validate(raw_ev))
                except Exception:
                    continue


@dataclass
class ReconcileResult:
    """Outcome of a command read-back verification check."""

    action: Literal["none", "retry", "verified", "external_override", "failed"] = "none"
    command: Optional[Dict[str, Any]] = None
    message: str = ""


class CommandReconciler:
    """Verifies gateway read-back after command dispatch; retries drops while respecting manual edits."""

    VERIFY_DELAY_SEC: float = 60.0
    MAX_RETRIES: int = 2

    def __init__(self) -> None:
        self._pending: Optional[Dict[str, Any]] = None
        self._retries_day: Optional[str] = None
        self._retries_today: int = 0

    @property
    def is_pending(self) -> bool:
        return self._pending is not None

    @property
    def retries_today(self) -> int:
        return self._retries_today

    def clear(self) -> None:
        self._pending = None

    def record_dispatch(
        self,
        now: datetime,
        prev_val: Optional[float],
        expected_val: float,
        command: Dict[str, Any],
    ) -> None:
        self._pending = {
            "sent_at": now,
            "prev_val": prev_val,
            "expected_val": float(expected_val),
            "command": dict(command),
            "retries": 0,
        }

    def check(
        self,
        now: datetime,
        actual_val: Optional[float],
        enabled: bool,
        boiler_burning: bool,
        dhw_active: bool,
        gateway_offline: bool,
        hw_anti_cycle: bool,
    ) -> ReconcileResult:
        day_key = now.strftime("%Y-%m-%d")
        if self._retries_day != day_key:
            self._retries_day = day_key
            self._retries_today = 0

        if not enabled or self._pending is None or actual_val is None:
            return ReconcileResult()
        if boiler_burning or dhw_active or gateway_offline or hw_anti_cycle:
            return ReconcileResult()

        elapsed = (now - self._pending["sent_at"]).total_seconds()
        if elapsed < self.VERIFY_DELAY_SEC:
            return ReconcileResult()

        expected = float(self._pending["expected_val"])
        prev = self._pending.get("prev_val")
        actual = float(actual_val)

        if abs(actual - expected) <= 0.5:
            self._pending = None
            return ReconcileResult(action="verified", message=f"网关回读确认已生效（{actual:.1f}°C）")

        # Still stuck at previous value -> cloud command drop
        if prev is not None and abs(actual - float(prev)) <= 0.5:
            retries = int(self._pending.get("retries", 0))
            if retries < self.MAX_RETRIES:
                self._pending["retries"] = retries + 1
                self._pending["sent_at"] = now
                self._retries_today += 1
                return ReconcileResult(
                    action="retry",
                    command=dict(self._pending["command"]),
                    message=f"指令回读仍停留在旧值 {actual:.1f}°C（预期 {expected:.1f}°C），执行第 {retries + 1} 次丢包补发",
                )
            self._pending = None
            return ReconcileResult(
                action="failed",
                message=f"水温指令 {expected:.1f}°C 连续 {self.MAX_RETRIES} 次补发后网关仍停留在 {actual:.1f}°C，请检查威能云端连接",
            )

        # Changed to a third value -> external manual adjustment (e.g. official Vaillant app)
        self._pending = None
        return ReconcileResult(
            action="external_override",
            message=f"检测到外部手动调整水温为 {actual:.1f}°C（预期 {expected:.1f}°C），尊重人工干预暂不强覆盖",
        )


class HeartbeatManager:
    """Rate-limited publisher for sensor.smartheat_heartbeat used by external HA watchdog automation."""

    ENTITY_ID: str = "sensor.smartheat_heartbeat"
    INTERVAL_SEC: float = 180.0

    def __init__(self) -> None:
        self._last_sent_at: Optional[datetime] = None
        self._last_signature: Optional[Tuple[Any, ...]] = None

    @property
    def last_sent_iso(self) -> Optional[str]:
        return self._last_sent_at.isoformat() if self._last_sent_at is not None else None

    def should_publish(
        self,
        now: datetime,
        enabled: bool,
        guard_state: str,
        degraded_mode: str,
        applied_output: Optional[float],
    ) -> bool:
        if not enabled:
            return False
        sig = (guard_state, degraded_mode, applied_output)
        if self._last_sent_at is None or self._last_signature != sig:
            return True
        return (now - self._last_sent_at).total_seconds() >= self.INTERVAL_SEC

    def mark_sent(
        self,
        now: datetime,
        guard_state: str,
        degraded_mode: str,
        applied_output: Optional[float],
    ) -> None:
        self._last_sent_at = now
        self._last_signature = (guard_state, degraded_mode, applied_output)


def build_ha_watchdog_blueprint_yaml(
    control_entity: Optional[str],
    driver_mode: str,
    notify_service: Optional[str],
    safe_flow_temp: float = 50.0,
) -> str:
    """Generate a ready-to-paste Home Assistant native automation guarding against SmartHeat Add-on crash."""
    entity = control_entity or "climate.zhi_neng_wang_guan"
    safe_val = round(max(40.0, min(58.0, float(safe_flow_temp))) * 2.0) / 2.0
    is_number = driver_mode == "flow_temp" and entity.startswith("number.")
    notify_action = notify_service.strip() if notify_service and notify_service.strip() else "persistent_notification.create"

    if is_number:
        cond_expr = f"{{{{ (states('{entity}') | float(50)) < 38 or (states('{entity}') | float(50)) > 60 }}}}"
        recover_block = f"""  - action: number.set_value
    target:
      entity_id: {entity}
    data:
      value: {safe_val:.1f}"""
    else:
        cond_expr = f"{{{{ (state_attr('{entity}', 'temperature') | float(50)) < 38 or (state_attr('{entity}', 'temperature') | float(50)) > 60 }}}}"
        recover_block = f"""  - action: climate.set_temperature
    target:
      entity_id: {entity}
    data:
      temperature: {safe_val:.1f}"""

    return f"""# Vaillant SmartHeat v4.0 外部宕机兜底看门狗（粘贴到 HA「设置 → 自动化 → 右上角 YAML 编辑」）
alias: "SmartHeat 宕机防冻看门狗"
description: "当 SmartHeat 心跳中断 ≥15 分钟且威能锅炉停留在待机(<38°C)或过高(>60°C)水温时，自动拉回安全中温并告警"
mode: single
triggers:
  - trigger: time_pattern
    minutes: "/5"
conditions:
  - condition: template
    value_template: >
      {{% set hb = states('sensor.smartheat_heartbeat') %}}
      {{% if hb in ['unknown', 'unavailable', ''] %}}
        false
      {{% else %}}
        {{{{ (as_timestamp(now()) - as_timestamp(hb, 0)) >= 900 }}}}
      {{% endif %}}
  - condition: template
    value_template: "{cond_expr}"
actions:
{recover_block}
  - action: {notify_action}
    data:
      title: "威能智能供暖：Add-on 心跳中断，已接管安全水温"
      message: "检测到 SmartHeat 心跳已中断超过 15 分钟，HA 原生看门狗已自动将威能出水目标拉回 {safe_val:.1f}°C 防冻保底，请检查 Add-on 运行状态。"
"""
