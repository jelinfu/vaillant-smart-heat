"""Multi-room unidirectional radiator-fan synergy controller (V5).

Strict architectural invariant: fans are pure downstream actuators. They observe
ThermalState, BoilerStatus, and their own room's reading/quiet-hours/open-window
state, and NEVER mutate boiler flow temperature setpoints or lag guards.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    BoilerStatus,
    ControlMode,
    OccupancyMode,
    ResolvedControlProfile,
    RoomFanConfig,
    RoomFanState,
    RoomFanStatus,
    RoomReading,
    RoomSensorConfig,
    SchedulePhase,
    ThermalState,
)
from .numerics import safe_elapsed_sec, safe_float

FAN_SWITCH_COOLDOWN_SEC: float = 45.0
GEAR_CHANGE_COOLDOWN_SEC: float = 180.0
GEAR_DOWNSHIFT_DWELL_SEC: float = 240.0
PUMP_OFF_SCAVENGE_MAX_SEC: float = 180.0


def _elapsed_sec(now: datetime, prev: Optional[datetime]) -> float:
    if prev is None:
        return 0.0
    now_aw = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    prev_aw = prev if prev.tzinfo else prev.replace(tzinfo=timezone.utc)
    return safe_elapsed_sec(now_aw.timestamp(), prev_aw.timestamp())


def _parse_hhmm_minutes(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    return int(parts[0]) * 60 + int(parts[1]) if len(parts) == 2 else 0


def is_in_quiet_hours(now_local: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    """Return True if local wall-clock time falls inside [start_hhmm, end_hhmm), wrapping midnight."""
    now_min = now_local.hour * 60 + now_local.minute
    start_min = _parse_hhmm_minutes(start_hhmm)
    end_min = _parse_hhmm_minutes(end_hhmm)
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= now_min < end_min
    return now_min >= start_min or now_min < end_min


def _safe_float(val: Any) -> Optional[float]:
    return safe_float(val)


def snap_fan_speed(
    requested_pct: int,
    attrs: Dict[str, Any],
    domain: str,
) -> Tuple[int, Optional[str], Optional[float], bool]:
    req = max(1, min(100, int(round(requested_pct))))
    if domain != "fan":
        return 100, "开关 ON", None, False

    raw_features = attrs.get("supported_features")
    has_pct_attrs = ("percentage" in attrs) or ("percentage_step" in attrs)
    if isinstance(raw_features, int) and (raw_features & 1) == 0 and not has_pct_attrs:
        return 100, "开关 ON", None, False

    step = _safe_float(attrs.get("percentage_step"))
    if step is not None and 0.0 < step <= 100.0:
        max_gears = max(1, int(round(100.0 / step)))
        gear = max(1, min(max_gears, int(round(req / step))))
        snapped = min(100, max(1, int(round(gear * step))))
        gear_label = f"{gear}档 ({snapped}%)" if max_gears <= 6 else f"{snapped}%"
        return snapped, gear_label, step, True

    return req, f"{req}%", None, True


def build_fan_service_call(
    entity_id: str,
    desired_on: bool,
    snapped_pct: int,
    actual_on: Optional[bool],
    supports_percentage: bool,
) -> Dict[str, Any]:
    domain = entity_id.split(".", 1)[0] if "." in entity_id else "fan"
    if not desired_on:
        return {
            "domain": domain,
            "service": "turn_off",
            "entity_id": entity_id,
            "payload": {"entity_id": entity_id},
        }
    if domain == "fan" and supports_percentage:
        svc = "set_percentage" if actual_on is True else "turn_on"
        return {
            "domain": "fan",
            "service": svc,
            "entity_id": entity_id,
            "payload": {"entity_id": entity_id, "percentage": snapped_pct},
        }
    return {
        "domain": domain,
        "service": "turn_on",
        "entity_id": entity_id,
        "payload": {"entity_id": entity_id},
    }


def parse_fan_actual_state(
    state_obj: Optional[Dict[str, Any]],
) -> Tuple[bool, Optional[bool], Optional[int], Dict[str, Any]]:
    if not state_obj:
        return False, None, None, {}
    raw_state = str(state_obj.get("state", "")).strip().lower()
    attrs = state_obj.get("attributes") or {}
    if raw_state in ("unavailable", "unknown", ""):
        return False, None, None, attrs
    actual_on = raw_state == "on"
    raw_pct = _safe_float(attrs.get("percentage"))
    actual_pct = int(round(raw_pct)) if raw_pct is not None else None
    return True, actual_on, actual_pct, attrs


class RoomFanUnit:
    """Stateful per-room radiator fan hysteresis, anti-flap, and emergency-stop unit."""

    def __init__(self) -> None:
        self._was_heating_on: bool = False
        self._pump_stopped_at: Optional[datetime] = None
        self._last_command_at: Optional[datetime] = None
        self._last_command_iso: Optional[str] = None
        self._last_gear_change_at: Optional[datetime] = None
        self._last_heating_gear_pct: Optional[int] = None
        self._downshift_pending_since: Optional[datetime] = None
        self._low_flow_pending_since: Optional[datetime] = None
        self._last_shadow_sig: Optional[Tuple[bool, int]] = None
        self._test_until: Optional[datetime] = None
        self._test_entity: Optional[str] = None
        self._test_speed_pct: int = 50

    def reset(self) -> None:
        self._was_heating_on = False
        self._pump_stopped_at = None
        self._last_command_at = None
        self._last_gear_change_at = None
        self._last_heating_gear_pct = None
        self._downshift_pending_since = None
        self._low_flow_pending_since = None
        self._last_shadow_sig = None
        self._test_until = None
        self._test_entity = None

    def _clear_heating_memory(self) -> None:
        self._was_heating_on = False
        self._pump_stopped_at = None
        self._downshift_pending_since = None
        self._low_flow_pending_since = None
        self._last_heating_gear_pct = None

    def start_test(self, now_utc: datetime, entity_id: str, speed_pct: int, duration_sec: int) -> None:
        self._test_entity = entity_id
        self._test_speed_pct = max(1, min(100, int(speed_pct)))
        self._test_until = now_utc + timedelta(seconds=max(5, min(60, int(duration_sec))))

    def stop_test(self) -> None:
        self._test_until = None
        self._test_entity = None

    def is_test_active(self, now_utc: datetime) -> bool:
        if self._test_until is None:
            return False
        if now_utc >= self._test_until:
            self._test_until = None
            self._test_entity = None
            return False
        return True

    def mark_dispatched(self, now_utc: datetime, desired_on: bool, target_pct: int, is_gear_change: bool) -> None:
        self._last_command_at = now_utc
        self._last_command_iso = now_utc.isoformat()
        if desired_on:
            self._last_heating_gear_pct = target_pct
            if is_gear_change or self._last_gear_change_at is None:
                self._last_gear_change_at = now_utc
        else:
            self._last_heating_gear_pct = None
            self._downshift_pending_since = None
            self._last_gear_change_at = None

    def mark_shadow_logged(self, now_utc: datetime, desired_on: bool, target_pct: int) -> None:
        self._last_shadow_sig = (desired_on, target_pct if desired_on else 0)
        self._last_command_iso = now_utc.isoformat()

    def evaluate(
        self,
        *,
        room_id: str,
        room_name: str,
        fan_cfg: RoomFanConfig,
        room_temp: Optional[float],
        room_open_window: bool,
        target_temp: float,
        now_utc: datetime,
        now_local: datetime,
        thermal_state: ThermalState,
        schedule_phase: SchedulePhase,
        occupancy_mode: OccupancyMode,
        boiler: BoilerStatus,
        resolved: ResolvedControlProfile,
        fan_state_obj: Optional[Dict[str, Any]],
        control_mode: ControlMode,
    ) -> Tuple[RoomFanStatus, Optional[Dict[str, Any]]]:
        if self.is_test_active(now_utc) and self._test_entity:
            eid = self._test_entity
            domain = eid.split(".", 1)[0] if "." in eid else "fan"
            available, actual_on, actual_pct, attrs = parse_fan_actual_state(fan_state_obj)
            snapped_pct, gear_label, step, supports_pct = snap_fan_speed(self._test_speed_pct, attrs, domain)
            rem = max(0, int(_elapsed_sec(self._test_until, now_utc))) if self._test_until else 0
            cmd: Optional[Dict[str, Any]] = None
            if available:
                tol = max(1.0, (step or 1.0) / 2.0)
                matches = bool(
                    actual_on is True and (not supports_pct or (actual_pct is not None and abs(actual_pct - snapped_pct) <= tol))
                )
                if not matches and (control_mode == "active" or self._last_shadow_sig != (True, snapped_pct)):
                    cmd = build_fan_service_call(eid, True, snapped_pct, actual_on, supports_pct)
            return (
                RoomFanStatus(
                    room_id=room_id,
                    room_name=room_name,
                    enabled=fan_cfg.enabled,
                    fan_entity=eid,
                    state="test",
                    fan_on=bool(actual_on) if available else True,
                    target_speed_pct=snapped_pct,
                    gear_label=gear_label,
                    percentage_step=step,
                    reason=f"手动试转自检中（{gear_label}，剩 {rem}s）",
                    last_command_at=self._last_command_iso,
                    test_remaining_sec=rem,
                ),
                cmd,
            )

        eid = (fan_cfg.fan_entity or "").strip() or None
        if not fan_cfg.enabled or not eid:
            self._clear_heating_memory()
            return (
                RoomFanStatus(
                    room_id=room_id,
                    room_name=room_name,
                    enabled=False,
                    fan_entity=eid,
                    state="disabled",
                    reason="未启用本房间风扇联动",
                    last_command_at=self._last_command_iso,
                ),
                None,
            )

        domain = eid.split(".", 1)[0] if "." in eid else "fan"
        available, actual_on, actual_pct, attrs = parse_fan_actual_state(fan_state_obj)
        flow_temp = safe_float(boiler.flow_temp)
        return_temp = safe_float(boiler.return_temp)
        room_temp = safe_float(room_temp)
        safe_tgt = safe_float(target_temp, 20.5)
        assert safe_tgt is not None
        target_temp = safe_tgt
        room_deficit = (target_temp - room_temp) if room_temp is not None else 0.0

        desired_on = False
        requested_pct = fan_cfg.normal_speed_pct
        state: RoomFanState = "idle_silent"
        emergency_off = False
        reason = ""

        if boiler.dhw_active:
            self._clear_heating_memory()
            state = "emergency_stop"
            emergency_off = True
            reason = "生活热水切阀（DHW），0s 急停锁温"
        elif room_open_window:
            self._clear_heating_memory()
            state = "emergency_stop"
            emergency_off = True
            reason = f"{room_name}检测到开窗降温，0s 急停防加速失热"
        elif fan_cfg.quiet_hours_enabled and is_in_quiet_hours(now_local, fan_cfg.quiet_start, fan_cfg.quiet_end):
            self._clear_heating_memory()
            state = "emergency_stop"
            emergency_off = True
            reason = f"静音时段（{fan_cfg.quiet_start}–{fan_cfg.quiet_end}），0s 停风"
        elif thermal_state == "standby_coast":
            self._clear_heating_memory()
            state = "emergency_stop"
            emergency_off = True
            reason = "锅炉进入 30°C 零耗气待机休眠，停风锁余温"
        elif flow_temp is None:
            self._clear_heating_memory()
            state = "idle_silent"
            reason = "暂无锅炉出水温度，保守停风等待"
        elif flow_temp <= resolved.fan_off_flow_temp + 1e-9:
            ch_circulating = bool(boiler.burning or boiler.pump_running is True or boiler.burn_status_code == 7)
            deep_cold = flow_temp <= (resolved.fan_off_flow_temp - 4.0) + 1e-9
            can_defer = bool(
                self._was_heating_on
                and ch_circulating
                and not deep_cold
                and resolved.fan_low_flow_confirm_sec > 0
            )
            if can_defer:
                if self._low_flow_pending_since is None:
                    self._low_flow_pending_since = now_utc
                elapsed_low = _elapsed_sec(now_utc, self._low_flow_pending_since)
                if elapsed_low < float(resolved.fan_low_flow_confirm_sec):
                    state = "scavenge"
                    desired_on = True
                    requested_pct = self._last_heating_gear_pct or fan_cfg.normal_speed_pct
                    rem_low = max(1, int(float(resolved.fan_low_flow_confirm_sec) - elapsed_low))
                    reason = f"出水暂降至 {flow_temp:.1f}°C（泵循环防眨眼确认剩 {rem_low}s）"
                else:
                    self._clear_heating_memory()
                    state = "emergency_stop"
                    emergency_off = True
                    reason = f"出水持续 ≤ {resolved.fan_off_flow_temp:.1f}°C 满 {resolved.fan_low_flow_confirm_sec}s，确认停风"
            else:
                self._clear_heating_memory()
                state = "emergency_stop"
                emergency_off = True
                reason = f"出水低温 {flow_temp:.1f}°C ≤ {resolved.fan_off_flow_temp:.1f}°C，0s 急停防冷吹"
        else:
            self._low_flow_pending_since = None
            ch_circulating = bool(boiler.burning or boiler.pump_running is True or boiler.burn_status_code == 7)
            pump_known_stopped = bool(not boiler.burning and boiler.pump_running is False)
            post_dhw_stagnant = bool(
                not boiler.burning
                and boiler.pump_running is None
                and return_temp is not None
                and flow_temp <= return_temp + 1.5
            )
            if ch_circulating:
                self._pump_stopped_at = None
            elif self._was_heating_on and pump_known_stopped and self._pump_stopped_at is None:
                self._pump_stopped_at = now_utc

            scavenge_expired = bool(
                self._was_heating_on
                and pump_known_stopped
                and self._pump_stopped_at is not None
                and _elapsed_sec(now_utc, self._pump_stopped_at) >= PUMP_OFF_SCAVENGE_MAX_SEC
            )
            if scavenge_expired:
                self._clear_heating_memory()
                state = "emergency_stop"
                emergency_off = True
                reason = "熄火停泵满 3 分钟，余热榨取结束强制停风"
            elif flow_temp >= resolved.fan_on_flow_temp - 1e-9:
                if not self._was_heating_on and (pump_known_stopped or post_dhw_stagnant):
                    state = "idle_silent"
                    reason = f"停泵或滞热态（{flow_temp:.1f}°C），禁止误启动冷吹"
                else:
                    self._was_heating_on = True
                    state = "active_assist"
                    desired_on = True
                    if schedule_phase in ("early_coast", "ramp_down"):
                        requested_pct = fan_cfg.normal_speed_pct
                        reason = f"睡前降坡轻风协同（出水 {flow_temp:.1f}°C）"
                    elif occupancy_mode == "commute_preheat" or schedule_phase == "preheat" or thermal_state == "preheat_boost":
                        if room_temp is not None and room_deficit < 0.05 - 1e-9:
                            requested_pct = fan_cfg.normal_speed_pct
                            reason = f"预热期间本室已达温（差 {room_deficit:+.2f}°C），维持轻风静音（出水 {flow_temp:.1f}°C）"
                        elif fan_cfg.allow_occupied_high_speed or occupancy_mode in ("away_eco", "commute_preheat"):
                            requested_pct = fan_cfg.high_speed_pct
                            reason = f"预热/速暖强吹增效（出水 {flow_temp:.1f}°C）"
                        else:
                            requested_pct = fan_cfg.boost_speed_pct
                            reason = f"预热中档增效（出水 {flow_temp:.1f}°C）"
                    elif room_deficit >= 0.28 - 1e-9 and (fan_cfg.allow_occupied_high_speed or occupancy_mode == "away_eco"):
                        requested_pct = fan_cfg.high_speed_pct
                        reason = f"{room_name}欠温 {room_deficit:.2f}°C 强吹快拉（出水 {flow_temp:.1f}°C）"
                    elif room_deficit >= 0.15 - 1e-9 or occupancy_mode == "arrival_boost":
                        requested_pct = fan_cfg.boost_speed_pct
                        reason = f"{room_name}助热吹风（欠温 {room_deficit:.2f}°C / 出水 {flow_temp:.1f}°C）"
                    else:
                        requested_pct = fan_cfg.normal_speed_pct
                        reason = f"采暖稳态轻风散温（出水 {flow_temp:.1f}°C）"
            else:
                if self._was_heating_on:
                    if self._downshift_pending_since is None:
                        self._downshift_pending_since = now_utc
                    dwell_elapsed = _elapsed_sec(now_utc, self._downshift_pending_since)
                    if (
                        schedule_phase not in ("early_coast", "ramp_down")
                        and self._last_heating_gear_pct is not None
                        and self._last_heating_gear_pct > fan_cfg.normal_speed_pct
                        and dwell_elapsed < GEAR_DOWNSHIFT_DWELL_SEC
                    ):
                        state = "scavenge"
                        desired_on = True
                        requested_pct = self._last_heating_gear_pct
                        rem_d = max(1, int(GEAR_DOWNSHIFT_DWELL_SEC - dwell_elapsed))
                        reason = f"余热榨取稳档驻留（出水 {flow_temp:.1f}°C，剩 {rem_d}s）"
                    else:
                        state = "scavenge"
                        desired_on = True
                        requested_pct = fan_cfg.normal_speed_pct
                        reason = f"余热榨取续转（出水 {flow_temp:.1f}°C）"
                else:
                    state = "idle_silent"
                    reason = f"暖气片未热（{flow_temp:.1f}°C < {resolved.fan_on_flow_temp:.1f}°C），静音待命"

        snapped_pct = 0
        gear_label: Optional[str] = "已停风"
        step = _safe_float(attrs.get("percentage_step"))
        supports_pct = domain == "fan"
        if desired_on:
            snapped_pct, gear_label, step, supports_pct = snap_fan_speed(requested_pct, attrs, domain)
            if (
                available
                and actual_on is True
                and supports_pct
                and actual_pct is not None
                and snapped_pct < actual_pct
                and schedule_phase not in ("early_coast", "ramp_down")
            ):
                if self._downshift_pending_since is None:
                    self._downshift_pending_since = now_utc
                dwell_elapsed = _elapsed_sec(now_utc, self._downshift_pending_since)
                if dwell_elapsed < GEAR_DOWNSHIFT_DWELL_SEC:
                    held_pct, held_label, step, supports_pct = snap_fan_speed(actual_pct, attrs, domain)
                    snapped_pct = held_pct
                    gear_label = held_label
                    rem_d = max(1, int(GEAR_DOWNSHIFT_DWELL_SEC - dwell_elapsed))
                    reason = f"{reason}（降档驻留剩 {rem_d}s）"
            elif state != "scavenge":
                self._downshift_pending_since = None
            reason = f"{reason} · {gear_label}"
        else:
            self._downshift_pending_since = None

        cmd_out: Optional[Dict[str, Any]] = None
        if not available:
            if control_mode == "active":
                reason = f"{reason}（实体不可用，暂缓下发）"
            else:
                sig = (desired_on, snapped_pct if desired_on else 0)
                if sig != self._last_shadow_sig:
                    cmd_out = build_fan_service_call(eid, desired_on, snapped_pct, None, supports_pct)
        else:
            tol = max(1.0, (step or 1.0) / 2.0)
            already_matches = (
                bool(actual_on is True and (not supports_pct or (actual_pct is not None and abs(actual_pct - snapped_pct) <= tol)))
                if desired_on
                else bool(actual_on is False)
            )
            if control_mode == "active":
                if not already_matches:
                    is_gear = bool(desired_on and actual_on is True and supports_pct)
                    ref_ts = (self._last_gear_change_at or self._last_command_at) if is_gear else self._last_command_at
                    cd_limit = GEAR_CHANGE_COOLDOWN_SEC if is_gear else FAN_SWITCH_COOLDOWN_SEC
                    ref_elapsed = _elapsed_sec(now_utc, ref_ts)
                    if not emergency_off and ref_ts is not None and ref_elapsed < cd_limit:
                        rem_cd = max(1, int(cd_limit - ref_elapsed))
                        reason = f"{reason}（切档冷却剩 {rem_cd}s）"
                    else:
                        cmd_out = build_fan_service_call(eid, desired_on, snapped_pct, actual_on, supports_pct)
            else:
                sig = (desired_on, snapped_pct if desired_on else 0)
                if sig != self._last_shadow_sig:
                    cmd_out = build_fan_service_call(eid, desired_on, snapped_pct, actual_on, supports_pct)

        if cmd_out is not None:
            cmd_out["room_id"] = room_id
            cmd_out["room_name"] = room_name
            cmd_out["desired_on"] = desired_on
            cmd_out["target_speed_pct"] = snapped_pct
            cmd_out["reason"] = reason
            cmd_out["is_gear_change"] = bool(cmd_out["service"] == "set_percentage")

        return (
            RoomFanStatus(
                room_id=room_id,
                room_name=room_name,
                enabled=True,
                fan_entity=eid,
                state=state,
                fan_on=bool(actual_on) if available else desired_on,
                target_speed_pct=snapped_pct,
                gear_label=gear_label,
                percentage_step=step,
                reason=reason,
                last_command_at=self._last_command_iso,
            ),
            cmd_out,
        )


class MultiRoomFanSynergy:
    """Manages independent unidirectional radiator-fan units across all configured rooms."""

    def __init__(self) -> None:
        self._units: Dict[str, RoomFanUnit] = {}

    def get_unit(self, room_id: str) -> RoomFanUnit:
        if room_id not in self._units:
            self._units[room_id] = RoomFanUnit()
        return self._units[room_id]

    def active_test_entities(self, now_utc: datetime) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for rid, unit in self._units.items():
            if unit.is_test_active(now_utc) and unit._test_entity:
                out[rid] = unit._test_entity
        return out

    def reset_room(self, room_id: str) -> None:
        unit = self._units.get(room_id)
        if unit is not None:
            unit.reset()

    def managed_entity_ids(self, rooms_cfg: List[RoomSensorConfig]) -> set:
        ids = set()
        for r in rooms_cfg:
            eid = (r.fan.fan_entity or "").strip()
            if r.enabled and r.fan.enabled and eid:
                ids.add(eid)
        return ids

    def evaluate_all(
        self,
        *,
        rooms_cfg: List[RoomSensorConfig],
        room_readings: List[RoomReading],
        target_temp: float,
        now_utc: datetime,
        now_local: datetime,
        thermal_state: ThermalState,
        schedule_phase: SchedulePhase,
        occupancy_mode: OccupancyMode,
        boiler: BoilerStatus,
        resolved: ResolvedControlProfile,
        states_map: Dict[str, Dict[str, Any]],
        control_mode: ControlMode,
    ) -> Tuple[List[RoomFanStatus], List[Dict[str, Any]]]:
        reading_by_id = {rd.id: rd for rd in room_readings}
        statuses: List[RoomFanStatus] = []
        commands: List[Dict[str, Any]] = []

        active_ids = {r.id for r in rooms_cfg if r.enabled}
        for stale_id in [rid for rid in self._units if rid not in active_ids]:
            self._units.pop(stale_id, None)

        for r_cfg in rooms_cfg:
            if not r_cfg.enabled:
                continue
            rd = reading_by_id.get(r_cfg.id)
            unit = self.get_unit(r_cfg.id)
            test_eid = unit._test_entity if unit.is_test_active(now_utc) else None
            eval_eid = test_eid or ((r_cfg.fan.fan_entity or "").strip() or None)
            fan_state_obj = states_map.get(eval_eid) if eval_eid else None

            status, cmd = unit.evaluate(
                room_id=r_cfg.id,
                room_name=r_cfg.name,
                fan_cfg=r_cfg.fan,
                room_temp=rd.temperature if rd else None,
                room_open_window=bool(rd.open_window) if rd else False,
                target_temp=target_temp,
                now_utc=now_utc,
                now_local=now_local,
                thermal_state=thermal_state,
                schedule_phase=schedule_phase,
                occupancy_mode=occupancy_mode,
                boiler=boiler,
                resolved=resolved,
                fan_state_obj=fan_state_obj,
                control_mode=control_mode,
            )
            if rd is not None:
                rd.fan_status = status
            if status.enabled or status.state == "test":
                statuses.append(status)
            if cmd is not None:
                commands.append(cmd)

        return statuses, commands
