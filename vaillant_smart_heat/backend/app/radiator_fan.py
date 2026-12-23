"""Radiator-fan synergy controller for Vaillant SmartHeat Beta (v4.2.0-beta.1)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from .models import BetaBoosterConfig, BetaBoosterStatus, BoilerStatus

FAN_SWITCH_COOLDOWN_SEC: float = 45.0
PUMP_OFF_SCAVENGE_MAX_SEC: float = 180.0


def _parse_hhmm_minutes(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        return 0
    return int(parts[0]) * 60 + int(parts[1])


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
    try:
        if val in (None, "", "unknown", "unavailable"):
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def snap_fan_speed(
    requested_pct: int,
    attrs: Dict[str, Any],
    domain: str,
) -> Tuple[int, Optional[str], Optional[float], bool]:
    """Snap desired percentage to hardware gear step (e.g. 1-4 gears at percentage_step=25).

    Returns (snapped_pct, gear_label, percentage_step, supports_percentage).
    """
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
        if max_gears <= 6:
            gear_label = f"{gear}档 ({snapped}%)"
        else:
            gear_label = f"{snapped}%"
        return snapped, gear_label, step, True

    return req, f"{req}%", None, True


def build_fan_service_call(
    entity_id: str,
    desired_on: bool,
    snapped_pct: int,
    actual_on: Optional[bool],
    supports_percentage: bool,
) -> Dict[str, Any]:
    """Build Home Assistant domain/service/payload dict for fan.* or switch.*/input_boolean.*."""
    domain = entity_id.split(".", 1)[0] if "." in entity_id else "fan"
    if not desired_on:
        return {
            "domain": domain,
            "service": "turn_off",
            "entity_id": entity_id,
            "payload": {"entity_id": entity_id},
        }
    if domain == "fan" and supports_percentage:
        if actual_on is True:
            return {
                "domain": "fan",
                "service": "set_percentage",
                "entity_id": entity_id,
                "payload": {"entity_id": entity_id, "percentage": snapped_pct},
            }
        return {
            "domain": "fan",
            "service": "turn_on",
            "entity_id": entity_id,
            "payload": {"entity_id": entity_id, "percentage": snapped_pct},
        }
    return {
        "domain": domain,
        "service": "turn_on",
        "entity_id": entity_id,
        "payload": {"entity_id": entity_id},
    }


def parse_fan_actual_state(state_obj: Optional[Dict[str, Any]]) -> Tuple[bool, Optional[bool], Optional[int], Dict[str, Any]]:
    """Return (available, actual_on, actual_pct, attrs) from an HA state dict."""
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


class RadiatorFanController:
    """Stateful hysteresis + residual-scavenge + emergency-stop controller for radiator fan synergy."""

    def __init__(self) -> None:
        self._was_heating_on: bool = False
        self._pump_stopped_at: Optional[datetime] = None
        self._last_command_at: Optional[datetime] = None
        self._last_command_iso: Optional[str] = None
        self._last_action_summary: Optional[str] = None
        self._last_dispatched_on: Optional[bool] = None
        self._last_dispatched_pct: Optional[int] = None
        self._last_heating_gear_pct: Optional[int] = None
        self._downshift_pending_since: Optional[datetime] = None
        self._low_flow_pending_since: Optional[datetime] = None
        self._last_gear_change_at: Optional[datetime] = None
        self._last_shadow_sig: Optional[Tuple[bool, int]] = None
        self._test_until: Optional[datetime] = None
        self._test_entity: Optional[str] = None
        self._test_speed_pct: int = 50
        self._active_assist: bool = False

    @property
    def is_actively_assisting(self) -> bool:
        """True when the radiator fan is actively boosting heat transfer during CH demand."""
        return self._active_assist

    def reset(self) -> None:
        self._was_heating_on = False
        self._pump_stopped_at = None
        self._last_command_at = None
        self._last_dispatched_on = None
        self._last_dispatched_pct = None
        self._last_heating_gear_pct = None
        self._downshift_pending_since = None
        self._low_flow_pending_since = None
        self._last_gear_change_at = None
        self._last_shadow_sig = None
        self._test_until = None
        self._test_entity = None
        self._active_assist = False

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

    def mark_dispatched(
        self,
        now_utc: datetime,
        desired_on: bool,
        target_pct: int,
        summary: str,
        is_gear_change: bool = False,
    ) -> None:
        self._last_command_at = now_utc
        self._last_command_iso = now_utc.isoformat()
        self._last_action_summary = summary
        self._last_dispatched_on = desired_on
        self._last_dispatched_pct = target_pct if desired_on else 0
        if desired_on:
            self._last_heating_gear_pct = target_pct
            if is_gear_change or self._last_gear_change_at is None:
                self._last_gear_change_at = now_utc
        else:
            self._last_heating_gear_pct = None
            self._downshift_pending_since = None
            self._last_gear_change_at = None

    def mark_shadow_logged(self, now_utc: datetime, desired_on: bool, target_pct: int, summary: str) -> None:
        self._last_shadow_sig = (desired_on, target_pct if desired_on else 0)
        self._last_action_summary = f"[观察模式] {summary}"
        self._last_command_iso = now_utc.isoformat()

    def _clear_heating_memory(self) -> None:
        self._was_heating_on = False
        self._pump_stopped_at = None
        self._downshift_pending_since = None
        self._low_flow_pending_since = None
        self._last_heating_gear_pct = None

    def evaluate(
        self,
        *,
        now_utc: datetime,
        now_local: datetime,
        cfg: BetaBoosterConfig,
        boiler: BoilerStatus,
        guard_state: str,
        schedule_phase: str,
        commute_state: str,
        home_occupied: Optional[bool],
        any_open_window: bool,
        fan_state_obj: Optional[Dict[str, Any]],
        pulse_boost_active: bool,
        pulse_boost_c: float,
        suppress_lag_hold_active: bool,
        control_mode: str = "active",
        deficit_c: float = 0.0,
        night_schedule_active: bool = False,
        soft_maintain_active: bool = False,
        soft_maintain_flow_temp: Optional[float] = None,
        flow_offset_c: float = 0.0,
    ) -> Tuple[BetaBoosterStatus, Optional[Dict[str, Any]], bool]:
        """Evaluate desired fan synergy state and optional HA command.

        Returns (BetaBoosterStatus, command_spec_or_None, is_emergency_off).
        """
        # 1) Manual test spin overrides normal automation while timer is running
        if self.is_test_active(now_utc) and self._test_entity:
            entity_id = self._test_entity
            domain = entity_id.split(".", 1)[0] if "." in entity_id else "fan"
            available, actual_on, actual_pct, attrs = parse_fan_actual_state(fan_state_obj)
            snapped_pct, gear_label, step, supports_pct = snap_fan_speed(self._test_speed_pct, attrs, domain)
            rem = max(0, int((self._test_until - now_utc).total_seconds())) if self._test_until else 0
            self._active_assist = False
            cmd: Optional[Dict[str, Any]] = None
            reason = f"手动试转自检中（{gear_label}，剩余 {rem}s）"
            if available:
                tol = max(1.0, (step or 1.0) / 2.0)
                matches = bool(actual_on is True and (not supports_pct or (actual_pct is not None and abs(actual_pct - snapped_pct) <= tol)))
                if not matches:
                    if control_mode == "active":
                        cmd = build_fan_service_call(entity_id, True, snapped_pct, actual_on, supports_pct)
                    elif self._last_shadow_sig != (True, snapped_pct):
                        cmd = build_fan_service_call(entity_id, True, snapped_pct, actual_on, supports_pct)
            status = BetaBoosterStatus(
                active=True,
                state="test",
                fan_entity=entity_id,
                fan_on=bool(actual_on) if available else True,
                target_speed_pct=snapped_pct,
                gear_label=gear_label,
                percentage_step=step,
                pulse_boost_active=False,
                pulse_boost_c=0.0,
                suppress_lag_hold_active=False,
                reason=reason,
                last_command_at=self._last_command_iso,
                last_action_summary=self._last_action_summary,
                test_remaining_sec=rem,
            )
            return status, cmd, False

        # 2) Beta master switch OFF -> strictly dormant
        if not cfg.enabled:
            self._clear_heating_memory()
            self._active_assist = False
            return (
                BetaBoosterStatus(
                    active=False,
                    state="disabled",
                    fan_entity=cfg.fan_entity,
                    reason="Beta 实验模式未启用（当前为纯 v4.1.3 逻辑）",
                    last_command_at=self._last_command_iso,
                    last_action_summary=self._last_action_summary,
                ),
                None,
                False,
            )

        # 3) Beta enabled, fan synergy disabled or entity unbound
        entity_id = (cfg.fan_entity or "").strip() or None
        if not cfg.fan_enabled or not entity_id:
            self._clear_heating_memory()
            self._active_assist = False
            msg = "仅脉冲速热生效（未启用风扇联动）" if not cfg.fan_enabled else "未绑定风扇实体，仅运行脉冲逻辑"
            return (
                BetaBoosterStatus(
                    active=True,
                    state="idle_silent",
                    fan_entity=entity_id,
                    pulse_boost_active=pulse_boost_active,
                    pulse_boost_c=round(pulse_boost_c, 1) if pulse_boost_active else 0.0,
                    suppress_lag_hold_active=False,
                    reason=msg,
                    last_command_at=self._last_command_iso,
                    last_action_summary=self._last_action_summary,
                ),
                None,
                False,
            )

        domain = entity_id.split(".", 1)[0] if "." in entity_id else "fan"
        available, actual_on, actual_pct, attrs = parse_fan_actual_state(fan_state_obj)
        flow_temp = boiler.flow_temp

        # 4) Decide target state, speed, and emergency-OFF flag
        desired_on = False
        requested_pct = cfg.normal_speed_pct
        state: str = "idle_silent"
        emergency_off = False
        reason = ""

        if boiler.dhw_active:
            self._clear_heating_memory()
            state = "deep_sleep"
            emergency_off = True
            reason = "生活热水切阀（DHW），紧急停风锁住客厅热量"
        elif any_open_window:
            self._clear_heating_memory()
            state = "deep_sleep"
            emergency_off = True
            reason = "检测到开窗降温，紧急停风防加速失热"
        elif cfg.quiet_hours_enabled and is_in_quiet_hours(now_local, cfg.quiet_start, cfg.quiet_end):
            self._clear_heating_memory()
            state = "deep_sleep"
            emergency_off = True
            reason = f"夜间静音时段（{cfg.quiet_start}–{cfg.quiet_end}），强制停风"
        elif guard_state == "deadband_hold":
            self._clear_heating_memory()
            state = "deep_sleep"
            emergency_off = True
            reason = "已达标进入 30°C 待机休眠，零风感停风锁余温"
        elif not cfg.allow_in_eco and commute_state == "eco_active":
            self._clear_heating_memory()
            state = "idle_silent"
            emergency_off = True
            reason = "离家节能期已禁用风扇联动，保持停风"
        elif flow_temp is None:
            self._clear_heating_memory()
            state = "idle_silent"
            reason = "暂无锅炉实时出水温度，保守停风等待"
        elif flow_temp <= cfg.fan_off_flow_temp + 1e-9:
            ch_circulating = bool(boiler.burning or boiler.pump_running is True or boiler.burn_status_code == 7)
            deep_cold = flow_temp <= (cfg.fan_off_flow_temp - 4.0) + 1e-9
            can_defer_low_flow = bool(
                self._was_heating_on
                and ch_circulating
                and not deep_cold
                and cfg.fan_low_flow_confirm_sec > 0
            )
            if can_defer_low_flow:
                if self._low_flow_pending_since is None:
                    self._low_flow_pending_since = now_utc
                elapsed_low = (now_utc - self._low_flow_pending_since).total_seconds()
                if elapsed_low < float(cfg.fan_low_flow_confirm_sec):
                    state = "scavenge"
                    desired_on = True
                    requested_pct = self._last_heating_gear_pct or cfg.normal_speed_pct
                    rem_low = max(1, int(float(cfg.fan_low_flow_confirm_sec) - elapsed_low))
                    reason = f"出水暂降至 {flow_temp:.1f}°C（泵循环确认剩 {rem_low}s 防眨眼停启）"
                else:
                    self._clear_heating_memory()
                    state = "deep_sleep"
                    emergency_off = True
                    reason = f"出水温度 {flow_temp:.1f}°C ≤ {cfg.fan_off_flow_temp:.1f}°C 持续满 {int(cfg.fan_low_flow_confirm_sec)}s，确认停风"
            else:
                self._clear_heating_memory()
                state = "deep_sleep"
                emergency_off = True
                reason = f"出水温度 {flow_temp:.1f}°C ≤ {cfg.fan_off_flow_temp:.1f}°C，冷暖气片立即停风"
        else:
            # 5) Active heating & residual scavenge hysteresis
            self._low_flow_pending_since = None
            ch_circulating = bool(boiler.burning or boiler.pump_running is True or boiler.burn_status_code == 7)
            pump_known_stopped = bool(not boiler.burning and boiler.pump_running is False)
            post_dhw_stagnant = bool(
                not boiler.burning
                and boiler.pump_running is None
                and boiler.return_temp is not None
                and flow_temp <= boiler.return_temp + 1.5
            )

            if ch_circulating:
                self._pump_stopped_at = None
            elif self._was_heating_on and pump_known_stopped and self._pump_stopped_at is None:
                self._pump_stopped_at = now_utc

            scavenge_expired = bool(
                self._was_heating_on
                and pump_known_stopped
                and self._pump_stopped_at is not None
                and (now_utc - self._pump_stopped_at).total_seconds() >= PUMP_OFF_SCAVENGE_MAX_SEC
            )

            if scavenge_expired:
                self._clear_heating_memory()
                state = "deep_sleep"
                emergency_off = True
                reason = f"熄火停泵满 {int(PUMP_OFF_SCAVENGE_MAX_SEC // 60)} 分钟，余热榨取结束强制停风"
            elif flow_temp >= cfg.fan_on_flow_temp - 1e-9:
                if not self._was_heating_on and (pump_known_stopped or post_dhw_stagnant):
                    state = "idle_silent"
                    desired_on = False
                    reason = f"当前停泵或处于滞热态（{flow_temp:.1f}°C），禁止误启动风扇冷吹"
                else:
                    self._was_heating_on = True
                    state = "pulse_boost"
                    desired_on = True
                    if schedule_phase in ("early_coast", "ramp_down"):
                        requested_pct = cfg.normal_speed_pct
                        reason = f"睡前降坡轻风协同贴坡（出水 {flow_temp:.1f}°C）"
                    elif soft_maintain_active:
                        requested_pct = cfg.normal_speed_pct
                        mt = f"{soft_maintain_flow_temp:.1f}°C" if soft_maintain_flow_temp is not None else f"{flow_temp:.1f}°C"
                        reason = f"白天温和保温轻风散温（保温 {mt} / 实时 {flow_temp:.1f}°C）"
                    elif commute_state == "preheating_home" or (
                        schedule_phase == "preheat" and home_occupied is False
                    ):
                        requested_pct = cfg.preheat_unoccupied_speed_pct
                        reason = f"无人预热强吹速热（出水 {flow_temp:.1f}°C）"
                    elif cfg.allow_occupied_high_speed and (
                        (schedule_phase == "preheat" and deficit_c >= 0.25 - 1e-9)
                        or (not night_schedule_active and deficit_c >= cfg.high_speed_deficit_c - 1e-9)
                    ):
                        requested_pct = cfg.preheat_unoccupied_speed_pct
                        reason = (
                            f"晨间预热 3档 速热（出水 {flow_temp:.1f}°C）"
                            if schedule_phase == "preheat"
                            else f"大温差极速升温吹风（欠温 {deficit_c:.2f}°C / 出水 {flow_temp:.1f}°C）"
                        )
                    elif (
                        pulse_boost_active
                        or deficit_c >= 0.20 - 1e-9
                        or commute_state == "arrival_boost"
                        or schedule_phase == "preheat"
                    ):
                        requested_pct = cfg.boost_speed_pct
                        reason = f"脉冲速热增效吹风（出水 {flow_temp:.1f}°C）"
                    else:
                        requested_pct = cfg.normal_speed_pct
                        reason = f"采暖稳态轻风散温（出水 {flow_temp:.1f}°C）"

                    if night_schedule_active and schedule_phase == "steady":
                        requested_pct = min(requested_pct, cfg.boost_speed_pct)
                    if (
                        not cfg.allow_occupied_high_speed
                        and home_occupied is not False
                        and commute_state != "preheating_home"
                    ):
                        requested_pct = min(requested_pct, cfg.boost_speed_pct)
            else:
                # Hysteresis band: fan_off_flow_temp < flow_temp < fan_on_flow_temp
                if self._was_heating_on:
                    if self._downshift_pending_since is None:
                        self._downshift_pending_since = now_utc
                    dwell_elapsed = (now_utc - self._downshift_pending_since).total_seconds()
                    if (
                        not soft_maintain_active
                        and schedule_phase not in ("early_coast", "ramp_down")
                        and self._last_heating_gear_pct is not None
                        and self._last_heating_gear_pct > cfg.normal_speed_pct
                        and cfg.gear_downshift_dwell_sec > 0
                        and dwell_elapsed < float(cfg.gear_downshift_dwell_sec)
                    ):
                        state = "scavenge"
                        desired_on = True
                        requested_pct = self._last_heating_gear_pct
                        rem_dwell = max(1, int(cfg.gear_downshift_dwell_sec - dwell_elapsed))
                        reason = (
                            f"S.07 余热榨取稳档驻留（出水 {flow_temp:.1f}°C，"
                            f"降档驻留剩 {rem_dwell}s 防抽风）"
                        )
                    else:
                        state = "scavenge"
                        desired_on = True
                        requested_pct = cfg.normal_speed_pct
                        reason = f"S.07 余热榨取续转（出水 {flow_temp:.1f}°C，>{cfg.fan_off_flow_temp:.1f}°C）"
                else:
                    state = "idle_silent"
                    desired_on = False
                    reason = f"暖气片尚未烧热（出水 {flow_temp:.1f}°C < {cfg.fan_on_flow_temp:.1f}°C），静音待机"

        snapped_pct = 0
        gear_label: Optional[str] = "已停风"
        step = _safe_float(attrs.get("percentage_step"))
        supports_pct = domain == "fan"
        if desired_on:
            snapped_pct, gear_label, step, supports_pct = snap_fan_speed(requested_pct, attrs, domain)
            # Apply downshift dwell across non-emergency gear drops (e.g. 3->2 or 2->1) to eliminate flapping
            if (
                available
                and actual_on is True
                and supports_pct
                and actual_pct is not None
                and snapped_pct < actual_pct
                and not soft_maintain_active
                and schedule_phase not in ("early_coast", "ramp_down")
                and cfg.gear_downshift_dwell_sec > 0
            ):
                if self._downshift_pending_since is None:
                    self._downshift_pending_since = now_utc
                dwell_elapsed = (now_utc - self._downshift_pending_since).total_seconds()
                if dwell_elapsed < float(cfg.gear_downshift_dwell_sec):
                    held_pct, held_label, step, supports_pct = snap_fan_speed(actual_pct, attrs, domain)
                    snapped_pct = held_pct
                    gear_label = held_label
                    rem_dwell = max(1, int(cfg.gear_downshift_dwell_sec - dwell_elapsed))
                    reason = f"{reason}（降档驻留剩 {rem_dwell}s）"
            elif state != "scavenge":
                self._downshift_pending_since = None
            reason = f"{reason} · {gear_label}"
        else:
            self._downshift_pending_since = None

        self._active_assist = bool(desired_on and state in ("pulse_boost", "scavenge"))

        # 6) Dedup & cooldown (separate 180s gear-change cooldown vs 45s switch cooldown vs 0s emergency OFF)
        cmd_out: Optional[Dict[str, Any]] = None
        if not available:
            if control_mode == "active":
                reason = f"{reason}（风扇实体离线或不可用，暂缓下发）"
            else:
                sig = (desired_on, snapped_pct if desired_on else 0)
                if sig != self._last_shadow_sig:
                    cmd_out = build_fan_service_call(entity_id, desired_on, snapped_pct, None, supports_pct)
        else:
            tol = max(1.0, (step or 1.0) / 2.0)
            if desired_on:
                already_matches = bool(
                    actual_on is True
                    and (not supports_pct or (actual_pct is not None and abs(actual_pct - snapped_pct) <= tol))
                )
            else:
                already_matches = bool(actual_on is False)

            if control_mode == "active":
                if not already_matches:
                    is_gear_change = bool(desired_on and actual_on is True and supports_pct)
                    ref_ts = (
                        (self._last_gear_change_at or self._last_command_at)
                        if is_gear_change
                        else self._last_command_at
                    )
                    cooldown_limit = (
                        float(cfg.gear_change_cooldown_sec)
                        if is_gear_change
                        else FAN_SWITCH_COOLDOWN_SEC
                    )
                    in_cooldown = (
                        not emergency_off
                        and ref_ts is not None
                        and (now_utc - ref_ts).total_seconds() < cooldown_limit
                    )
                    if in_cooldown:
                        rem_cd = max(1, int(cooldown_limit - (now_utc - ref_ts).total_seconds()))
                        reason = f"{reason}（切档防抖冷却剩 {rem_cd}s）"
                    else:
                        cmd_out = build_fan_service_call(
                            entity_id, desired_on, snapped_pct, actual_on, supports_pct
                        )
            else:
                sig = (desired_on, snapped_pct if desired_on else 0)
                if sig != self._last_shadow_sig:
                    cmd_out = build_fan_service_call(
                        entity_id, desired_on, snapped_pct, actual_on, supports_pct
                    )

        status = BetaBoosterStatus(
            active=True,
            state=state,  # type: ignore[arg-type]
            fan_entity=entity_id,
            fan_on=bool(actual_on) if available else desired_on,
            target_speed_pct=snapped_pct,
            gear_label=gear_label,
            percentage_step=step,
            pulse_boost_active=pulse_boost_active,
            pulse_boost_c=round(pulse_boost_c, 1) if pulse_boost_active else 0.0,
            suppress_lag_hold_active=suppress_lag_hold_active,
            soft_maintain_active=soft_maintain_active,
            soft_maintain_flow_temp=soft_maintain_flow_temp,
            flow_offset_c=round(flow_offset_c, 1),
            reason=reason,
            last_command_at=self._last_command_iso,
            last_action_summary=self._last_action_summary,
            test_remaining_sec=0,
        )
        return status, cmd_out, emergency_off
