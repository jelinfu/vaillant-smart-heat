"""Unified explicit 5-state Thermal FSM replacing split controller + guard modules."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, Optional, Tuple

from .boiler_strategy import ActuatorDriver, BaseBoilerStrategy, build_boiler_strategy
from .models import (
    BoilerStatus,
    EntityBinding,
    OccupancyMode,
    ResolvedControlProfile,
    SchedulePhase,
    StrategyBreakdown,
    ThermalState,
    ThermalStatus,
)
from .numerics import safe_elapsed_sec, safe_float


def _elapsed_sec(now: datetime, prev: Optional[datetime]) -> float:
    if prev is None:
        return 0.0
    now_aw = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    prev_aw = prev if prev.tzinfo else prev.replace(tzinfo=timezone.utc)
    return safe_elapsed_sec(now_aw.timestamp(), prev_aw.timestamp())

SENSOR_LAG_MIN_MINUTES: float = 12.0
SENSOR_LAG_MAX_HOLD_MINUTES: float = 35.0
PREDICT_LEAD_MIN: float = 15.0
PREDICT_MIN_SLOPE_C_PER_H: float = 0.30
PREDICT_MIN_HOLD_MIN: float = 8.0
FLOOR_EQUILIBRIUM_MIN: float = 60.0
FLOOR_EQUILIBRIUM_MIN_SLOPE_C_PER_H: float = -0.05
STALL_ESCALATION_MIN: float = 45.0
STALL_ESCALATION_SHORT_CYCLE_MIN: float = 30.0
STALL_ESCALATION_MAX_SLOPE_C_PER_H: float = 0.06
AWAY_ECO_WAKE_MARGIN_C: float = 0.15
AWAY_ECO_UPPER_DEADBAND_C: float = 0.05
AWAY_ECO_FLOOR_BOOST_C: float = 3.0
AWAY_ECO_PREDICT_LEAD_MIN: float = 10.0
AWAY_ECO_PREDICT_MIN_SLOPE_C_PER_H: float = 0.60


def is_sensor_lag_guard_active(
    *,
    arrival_boost_active: bool,
    schedule_phase: SchedulePhase,
    sensor_lag_minutes: float,
    recent_burn_min: float,
    weighted_temp: Optional[float],
    target_temp: float,
    approaching_preheat: bool = False,
    indoor_slope_c_per_h: float = 0.0,
    stall_escalation_active: bool = False,
) -> bool:
    """Protect against BLE step-reporting lag (12..35 min) within 0.15°C of target.

    Automatically unlocks past 35 minutes (equilibrium stall), during cooling, stall escalation,
    and skips preheat/arrival boost.
    """
    lag_val = safe_float(sensor_lag_minutes)
    burn_val = safe_float(recent_burn_min)
    wt_val = safe_float(weighted_temp)
    tgt_val = safe_float(target_temp)
    slope_val = safe_float(indoor_slope_c_per_h, 0.0)
    assert slope_val is not None
    if (
        approaching_preheat
        or arrival_boost_active
        or stall_escalation_active
        or slope_val < -0.05
        or schedule_phase in ("early_coast", "ramp_down", "preheat")
        or lag_val is None
        or lag_val < SENSOR_LAG_MIN_MINUTES
        or lag_val > SENSOR_LAG_MAX_HOLD_MINUTES
        or burn_val is None
        or burn_val < 4.0
        or wt_val is None
        or tgt_val is None
        or wt_val < tgt_val - 0.15 - 1e-9
    ):
        return False
    return True


@dataclass
class ThermalStepResult:
    """Output of one unified ThermalFSM evaluation step."""

    status: ThermalStatus
    breakdown: StrategyBreakdown
    should_send: bool
    command: Dict[str, Any]


class ThermalFSM:
    """Single authoritative 5-state thermal controller & anti-short-cycling guard."""

    def __init__(self, boiler_type: str = "standard_radiator") -> None:
        self._boiler_type: str = boiler_type
        self.strategy: BaseBoilerStrategy = build_boiler_strategy(boiler_type)
        self._state: ThermalState = "active_burn"
        self._in_standby: bool = False
        self._standby_since: Optional[datetime] = None
        self._standby_reason_kind: str = "deadband"
        self._floor_cruise_since: Optional[datetime] = None
        self._stall_since: Optional[datetime] = None
        self._stall_escalation_stage: int = 0
        self._last_target_temp: Optional[float] = None
        self._last_desired_flow: Optional[float] = None

        self._last_burning: Optional[bool] = None
        self._state_changed_at: Optional[datetime] = None
        self._pending_ignition_at: Optional[datetime] = None
        self._ignition_timestamps: Deque[datetime] = deque(maxlen=60)
        self._flow_history: Deque[Tuple[datetime, float]] = deque(maxlen=40)
        self._burn_history: Deque[Tuple[datetime, float]] = deque(maxlen=180)
        self._last_burn_ended_at: Optional[datetime] = None
        self._last_burning_delta_t: Optional[float] = None

        self._last_command_at: Optional[datetime] = None
        self._last_command_value: Optional[float] = None
        self._last_command_standby: Optional[bool] = None

        self._last_dhw_active: bool = False
        self._last_dhw_ended_at: Optional[datetime] = None
        self._dhw_active_since: Optional[datetime] = None
        self._dhw_session_accum_sec: float = 0.0
        self._post_dhw_recovery_until: Optional[datetime] = None
        self._last_dhw_tick_at: Optional[datetime] = None
        self._deficit_since: Optional[datetime] = None

    @property
    def state(self) -> ThermalState:
        return self._state

    @property
    def in_standby(self) -> bool:
        return self._in_standby

    def sync_strategy(self, boiler_type: str) -> None:
        if boiler_type != self._boiler_type:
            prev_int = self.strategy.export_integral()
            self._boiler_type = boiler_type
            self.strategy = build_boiler_strategy(boiler_type)
            self.strategy.restore_integral(prev_int)

    def wake_for_override_or_arrival(self) -> None:
        """Public explicit transition out of standby on manual override or arrival boost."""
        self._in_standby = False
        self._standby_since = None
        self._standby_reason_kind = "deadband"
        self._floor_cruise_since = None
        self._stall_since = None
        self._stall_escalation_stage = 0
        self.reset_command_cooldown()

    def reset_command_cooldown(self) -> None:
        self._last_command_at = None
        self._last_command_value = None
        self._last_command_standby = None

    def reset_all(self) -> None:
        self.strategy.reset_integral()
        self._state = "active_burn"
        self._in_standby = False
        self._standby_since = None
        self._standby_reason_kind = "deadband"
        self._floor_cruise_since = None
        self._stall_since = None
        self._stall_escalation_stage = 0
        self._last_target_temp = None
        self._last_desired_flow = None
        self._last_burning = None
        self._state_changed_at = None
        self._pending_ignition_at = None
        self._ignition_timestamps.clear()
        self._flow_history.clear()
        self._burn_history.clear()
        self._last_burn_ended_at = None
        self._last_burning_delta_t = None
        self._last_command_at = None
        self._last_command_value = None
        self._last_command_standby = None
        self._last_dhw_active = False
        self._last_dhw_ended_at = None
        self._dhw_active_since = None
        self._dhw_session_accum_sec = 0.0
        self._post_dhw_recovery_until = None
        self._last_dhw_tick_at = None
        self._deficit_since = None

    def get_recent_burn_minutes(self, now: datetime, window_minutes: int = 35) -> float:
        cutoff = now - timedelta(minutes=max(1, int(window_minutes)))
        while self._burn_history and self._burn_history[0][0] < cutoff:
            self._burn_history.popleft()
        return round(sum(sec for ts, sec in self._burn_history if ts >= cutoff) / 60.0, 2)

    def _update_dhw_state(
        self,
        now: datetime,
        dhw_active: bool,
        resolved: ResolvedControlProfile,
    ) -> None:
        min_dur = float(resolved.dhw_recovery_min_duration_min) * 60.0
        gap_sec = float(resolved.dhw_recovery_session_gap_min) * 60.0
        rec_win = float(resolved.dhw_recovery_window_min) * 60.0
        active = bool(dhw_active)

        if rec_win <= 0.0:
            self._post_dhw_recovery_until = None
            self._dhw_session_accum_sec = 0.0
            self._dhw_active_since = now if active else None
            if not active and self._last_dhw_active:
                self._last_dhw_ended_at = now
            self._last_dhw_active = active
            self._last_dhw_tick_at = now
            return

        if self._last_dhw_tick_at == now and active == self._last_dhw_active:
            return

        if active and not self._last_dhw_active:
            if self._last_dhw_ended_at is None or _elapsed_sec(now, self._last_dhw_ended_at) > gap_sec:
                self._dhw_session_accum_sec = 0.0
            self._dhw_active_since = now
        elif active and self._last_dhw_active:
            if self._dhw_active_since is not None:
                total = self._dhw_session_accum_sec + _elapsed_sec(now, self._dhw_active_since)
                if total >= min_dur:
                    self._post_dhw_recovery_until = now + timedelta(seconds=rec_win)
        elif not active and self._last_dhw_active:
            self._last_dhw_ended_at = now
            if self._dhw_active_since is not None:
                self._dhw_session_accum_sec += _elapsed_sec(now, self._dhw_active_since)
                self._dhw_active_since = None
            if self._dhw_session_accum_sec >= min_dur:
                self._post_dhw_recovery_until = now + timedelta(seconds=rec_win)
        elif not active and self._post_dhw_recovery_until is not None and now >= self._post_dhw_recovery_until:
            self._post_dhw_recovery_until = None

        self._last_dhw_active = active
        self._last_dhw_tick_at = now

    def is_post_dhw_recovery(self, now: datetime) -> bool:
        return (
            not self._last_dhw_active
            and self._post_dhw_recovery_until is not None
            and now < self._post_dhw_recovery_until
        )

    def _track_burn_cycles(
        self,
        now: datetime,
        ch_burning: bool,
        flow_temp: Optional[float],
        return_temp: Optional[float],
        dt_seconds: float,
    ) -> int:
        if self._last_burning is None:
            self._last_burning = ch_burning
            self._state_changed_at = now if ch_burning else None
        elif ch_burning != self._last_burning:
            if ch_burning:
                recent_flicker = (
                    self._last_burn_ended_at is not None
                    and _elapsed_sec(now, self._last_burn_ended_at) < 180.0
                )
                recent_cycle = bool(self._ignition_timestamps) and (
                    _elapsed_sec(now, self._ignition_timestamps[-1]) < 240.0
                )
                recent_dhw = (
                    self._last_dhw_ended_at is not None
                    and _elapsed_sec(now, self._last_dhw_ended_at) < 90.0
                )
                self._pending_ignition_at = now if (not recent_flicker and not recent_cycle and not recent_dhw) else None
            else:
                if self._pending_ignition_at is not None:
                    if _elapsed_sec(now, self._pending_ignition_at) >= 60.0:
                        self._ignition_timestamps.append(self._pending_ignition_at)
                    self._pending_ignition_at = None
                self._last_burn_ended_at = now
            self._last_burning = ch_burning
            self._state_changed_at = now
        elif ch_burning and self._pending_ignition_at is not None:
            if _elapsed_sec(now, self._pending_ignition_at) >= 60.0:
                self._ignition_timestamps.append(self._pending_ignition_at)
                self._pending_ignition_at = None

        flow_val = safe_float(flow_temp)
        ret_val = safe_float(return_temp)
        if ch_burning and flow_val is not None and ret_val is not None:
            self._last_burning_delta_t = round(flow_val - ret_val, 2)
        if ch_burning:
            dt_clean = safe_float(dt_seconds, 0.0)
            assert dt_clean is not None
            self._burn_history.append((now, max(0.0, min(120.0, dt_clean))))

        one_hour_ago = now - timedelta(hours=1)
        while self._ignition_timestamps and self._ignition_timestamps[0] < one_hour_ago:
            self._ignition_timestamps.popleft()
        return len(self._ignition_timestamps)

    def _detect_trv_choking(
        self,
        now: datetime,
        ch_burning: bool,
        dhw_active: bool,
        flow_temp: Optional[float],
        return_temp: Optional[float],
        desired_flow: float,
        weighted_temp: Optional[float],
        target_temp: float,
        cycles_last_hour: int,
        resolved: ResolvedControlProfile,
    ) -> Tuple[bool, Optional[str]]:
        burn_elapsed = int(_elapsed_sec(now, self._state_changed_at)) if (ch_burning and self._state_changed_at) else 0
        flow_val = safe_float(flow_temp)
        ret_val = safe_float(return_temp)
        if flow_val is not None and not dhw_active:
            self._flow_history.append((now, flow_val))
            recent = [(ts, f) for ts, f in self._flow_history if ts >= now - timedelta(minutes=3)]
            if (
                len(recent) >= 2
                and ch_burning
                and burn_elapsed >= 180
                and flow_val > desired_flow + 3.0
            ):
                dt_min = max(0.2, _elapsed_sec(recent[-1][0], recent[0][0]) / 60.0)
                rise_rate = (recent[-1][1] - recent[0][1]) / dt_min
                if rise_rate >= resolved.trv_rise_rate_alert_c_per_min and (
                    weighted_temp is not None and weighted_temp < target_temp - 0.3
                ):
                    return (
                        True,
                        f"检测到水温冲过设定值且骤升（+{rise_rate:.1f}°C/min）但室内偏冷，"
                        "疑似暖气片机械温控阀（TRV）开度过小导致憋热停机，建议将主要房间阀门拧至 5 档全开。",
                    )

        eff_dt = (
            (flow_val - ret_val)
            if (ch_burning and flow_val is not None and ret_val is not None)
            else self._last_burning_delta_t
        )
        if (
            cycles_last_hour >= 5
            and (weighted_temp is not None and weighted_temp < target_temp - 0.3)
            and (eff_dt is None or eff_dt > 8.5)
        ):
            return (
                True,
                f"过去 1 小时锅炉点火达 {cycles_last_hour} 次且室温未达标，"
                "疑似暖气片水路循环不畅或机械温控阀关小导致频繁启停。",
            )
        return False, None

    def evaluate(
        self,
        *,
        now: datetime,
        weighted_temp: Optional[float],
        target_temp: float,
        indoor_slope_c_per_h: float,
        outdoor_temp: Optional[float],
        forecast_temp_2h: Optional[float],
        resolved: ResolvedControlProfile,
        entities: EntityBinding,
        boiler: BoilerStatus,
        climate_attrs: Optional[Dict[str, Any]] = None,
        schedule_phase: SchedulePhase = "steady",
        occupancy_mode: OccupancyMode = "disabled",
        coast_floor_temp: Optional[float] = None,
        sensor_lag_minutes: float = 0.0,
        dt_seconds: float = 30.0,
        open_loop_failsafe: bool = False,
        failsafe_max_flow_temp: float = 55.0,
        weighted_from_simulation: bool = False,
        approaching_preheat: bool = False,
        arrival_boost_delta_c: float = 0.0,
        primary_room_temp: Optional[float] = None,
    ) -> ThermalStepResult:
        """Execute one deterministic 5-state FSM + strategy + anti-short-cycling cycle."""
        weighted_temp = safe_float(weighted_temp)
        fallback_tgt = self._last_target_temp if self._last_target_temp is not None else 20.5
        safe_tgt = safe_float(target_temp, fallback_tgt)
        assert safe_tgt is not None
        target_temp = safe_tgt
        safe_slope = safe_float(indoor_slope_c_per_h, 0.0)
        assert safe_slope is not None
        indoor_slope_c_per_h = safe_slope
        outdoor_temp = safe_float(outdoor_temp)
        forecast_temp_2h = safe_float(forecast_temp_2h)
        coast_floor_temp = safe_float(coast_floor_temp)
        safe_lag = safe_float(sensor_lag_minutes, 0.0)
        assert safe_lag is not None
        sensor_lag_minutes = max(0.0, safe_lag)
        safe_dt = safe_float(dt_seconds, 30.0)
        assert safe_dt is not None
        dt_seconds = max(0.0, safe_dt)
        safe_fs_max = safe_float(failsafe_max_flow_temp, 55.0)
        assert safe_fs_max is not None
        failsafe_max_flow_temp = safe_fs_max
        safe_boost = safe_float(arrival_boost_delta_c, 0.0)
        assert safe_boost is not None
        arrival_boost_delta_c = max(0.0, safe_boost)
        primary_room_temp = safe_float(primary_room_temp)

        self.sync_strategy(resolved.boiler_type)
        self._update_dhw_state(now, boiler.dhw_active, resolved)
        ch_burning = bool(boiler.burning and not boiler.dhw_active)
        post_dhw_recovery = self.is_post_dhw_recovery(now)
        cycles_last_hour = self._track_burn_cycles(now, ch_burning, boiler.flow_temp, boiler.return_temp, dt_seconds)
        recent_burn_min = self.get_recent_burn_minutes(now, window_minutes=35)

        t_in = weighted_temp if weighted_temp is not None else target_temp
        eff_primary_temp = primary_room_temp if primary_room_temp is not None else t_in
        floor_t = coast_floor_temp if coast_floor_temp is not None else target_temp

        # Target step integral & stall hygiene
        if self._last_target_temp is not None:
            t_delta = target_temp - self._last_target_temp
            if t_delta <= -0.2 + 1e-9:
                self.strategy.clear_positive_integral()
                self._stall_since = None
                self._stall_escalation_stage = 0
            elif t_delta >= 0.2 - 1e-9:
                self.strategy.clear_negative_integral()
                self._stall_since = None
                self._stall_escalation_stage = 0
        self._last_target_temp = target_temp

        is_away_eco_std = (
            resolved.boiler_type == "standard_radiator"
            and occupancy_mode == "away_eco"
            and schedule_phase == "steady"
        )
        overridden = set(resolved.overridden_fields or [])
        upper_deadband = (
            AWAY_ECO_UPPER_DEADBAND_C
            if (is_away_eco_std and "upper_deadband_c" not in overridden)
            else resolved.upper_deadband_c
        )
        wake_margin = (
            AWAY_ECO_WAKE_MARGIN_C
            if (is_away_eco_std and "wake_margin_c" not in overridden)
            else resolved.wake_margin_c
        )
        eff_predict_lead_min = AWAY_ECO_PREDICT_LEAD_MIN if is_away_eco_std else PREDICT_LEAD_MIN
        eff_predict_min_slope = (
            AWAY_ECO_PREDICT_MIN_SLOPE_C_PER_H if is_away_eco_std else PREDICT_MIN_SLOPE_C_PER_H
        )
        eff_min_floor = (
            min(resolved.max_flow_temp, resolved.min_active_flow_temp + AWAY_ECO_FLOOR_BOOST_C)
            if (resolved.boiler_type == "standard_radiator" and occupancy_mode == "away_eco")
            else min(resolved.min_active_flow_temp, resolved.max_flow_temp)
        )
        stall_cap = (
            resolved.max_flow_temp
            if (resolved.boiler_type == "standard_radiator" and occupancy_mode == "away_eco")
            else min(resolved.max_flow_temp, eff_min_floor + 4.0)
        )
        floor_eq_elapsed_sec = (
            _elapsed_sec(now, self._floor_cruise_since)
            if self._floor_cruise_since is not None
            else 0.0
        )
        floor_eq_triggered = False
        arrival_active = occupancy_mode in ("arrival_boost", "commute_preheat")
        driver_mode_hint = ActuatorDriver.resolve_driver_mode(entities, climate_attrs)
        if driver_mode_hint == "flow_temp":
            current_gw_target = safe_float(boiler.flow_setpoint)
        elif driver_mode_hint == "heating_curve":
            current_gw_target = safe_float(boiler.heating_curve)
        else:
            current_gw_target = safe_float(boiler.climate_target_temp)

        # Pre-evaluate stall escalation stage from persisted timer (never resets mid-escalation)
        stall_threshold_min = (
            STALL_ESCALATION_SHORT_CYCLE_MIN if cycles_last_hour >= 4 else STALL_ESCALATION_MIN
        )
        stall_escalation_bias_c = 0.0
        stall_stage_active = 0
        if (
            not self._in_standby
            and not open_loop_failsafe
            and not boiler.dhw_active
            and not post_dhw_recovery
            and resolved.boiler_type == "standard_radiator"
            and schedule_phase == "steady"
            and not arrival_active
            and not approaching_preheat
            and not weighted_from_simulation
            and self._stall_since is not None
            and weighted_temp is not None
        ):
            stall_elapsed_min = _elapsed_sec(now, self._stall_since) / 60.0
            # Keep already-active escalation latched until standby_coast (avoid dropping back to 64°C mud at target)
            if self._stall_escalation_stage >= 1:
                if stall_elapsed_min >= 2.0 * stall_threshold_min and t_in < target_temp - 1e-9:
                    stall_stage_active = 2
                    stall_escalation_bias_c = 4.0
                else:
                    stall_stage_active = self._stall_escalation_stage
                    stall_escalation_bias_c = 4.0 if stall_stage_active >= 2 else 2.0
            elif (
                t_in < target_temp - 0.05 - 1e-9
                and indoor_slope_c_per_h <= STALL_ESCALATION_MAX_SLOPE_C_PER_H + 1e-9
            ):
                if stall_elapsed_min >= 2.0 * stall_threshold_min:
                    stall_stage_active = 2
                    stall_escalation_bias_c = 4.0
                elif stall_elapsed_min >= stall_threshold_min:
                    stall_stage_active = 1
                    stall_escalation_bias_c = 2.0
            stall_escalation_bias_c = min(stall_escalation_bias_c, max(0.0, stall_cap - eff_min_floor))
            if stall_escalation_bias_c <= 0.0:
                stall_stage_active = 0
        stall_escalation_active = stall_stage_active > 0

        sensor_lag_guard = is_sensor_lag_guard_active(
            arrival_boost_active=arrival_active,
            schedule_phase=schedule_phase,
            sensor_lag_minutes=sensor_lag_minutes,
            recent_burn_min=recent_burn_min,
            weighted_temp=weighted_temp,
            target_temp=target_temp,
            approaching_preheat=approaching_preheat,
            indoor_slope_c_per_h=indoor_slope_c_per_h,
            stall_escalation_active=stall_escalation_active,
        )
        est_unreported_rise = min(0.22, recent_burn_min * 0.018) if sensor_lag_guard else 0.0
        was_standby = self._in_standby
        prev_state = self._state
        lag_triggered_standby = False
        predictive_wake = False

        # --- Explicit 5-state transitions ---
        if open_loop_failsafe:
            self._in_standby = False
            self._standby_since = None
            self._standby_reason_kind = "deadband"
            self._stall_since = None
            self._stall_escalation_stage = 0
            next_state: ThermalState = "open_loop_failsafe"
        elif boiler.dhw_active:
            # Freeze PID and defer commands during DHW WITHOUT overwriting _in_standby memory
            self._stall_since = None
            self._stall_escalation_stage = 0
            next_state = "dhw_recover"
        elif post_dhw_recovery:
            # Never let post-DHW recovery erroneously wake standby_coast or early_coast
            keep_standby_after_dhw = (
                (self._in_standby and (weighted_temp is None or t_in > target_temp - wake_margin + 1e-9))
                or (
                    weighted_temp is not None
                    and schedule_phase in ("early_coast", "ramp_down")
                    and (t_in >= floor_t - 0.1 or self._in_standby)
                    and t_in > floor_t - 0.1
                )
                or (
                    weighted_temp is not None
                    and not weighted_from_simulation
                    and t_in >= target_temp + upper_deadband - 1e-9
                )
            )
            if keep_standby_after_dhw:
                self._in_standby = True
                if not was_standby:
                    self._standby_since = now
                    self._standby_reason_kind = "coast" if schedule_phase in ("early_coast", "ramp_down") else "deadband"
                next_state = "standby_coast"
            else:
                self._in_standby = False
                self._standby_since = None
                self._standby_reason_kind = "deadband"
                next_state = "dhw_recover"
        else:
            eq_min_temp = target_temp - min(0.06, wake_margin * 0.6)
            if schedule_phase in ("early_coast", "ramp_down"):
                if (
                    weighted_temp is not None
                    and not weighted_from_simulation
                    and (t_in >= target_temp + 0.1 or (t_in >= floor_t + 0.15 and t_in >= target_temp - 0.5))
                ):
                    self._in_standby = True
                    self._standby_reason_kind = "coast"
                elif weighted_temp is not None and t_in <= floor_t - 0.1:
                    self._in_standby = False
                    self._standby_reason_kind = "deadband"
            else:
                if (arrival_active and (weighted_temp is None or t_in < target_temp - 0.1)) or (
                    schedule_phase == "preheat" and (weighted_temp is None or t_in < target_temp + 0.05 - 1e-9)
                ):
                    self._in_standby = False
                    self._standby_reason_kind = "deadband"
                elif weighted_temp is not None and not weighted_from_simulation and t_in >= target_temp + upper_deadband - 1e-9:
                    self._in_standby = True
                    self._standby_reason_kind = "deadband"
                elif (
                    sensor_lag_guard
                    and weighted_temp is not None
                    and not was_standby
                    and not weighted_from_simulation
                    and not ch_burning
                    and indoor_slope_c_per_h > -PREDICT_MIN_SLOPE_C_PER_H
                    and (t_in + est_unreported_rise) >= target_temp + upper_deadband - 1e-9
                ):
                    self._in_standby = True
                    self._standby_reason_kind = "lag"
                    lag_triggered_standby = True
                elif (
                    resolved.boiler_type == "standard_radiator"
                    and driver_mode_hint == "flow_temp"
                    and schedule_phase == "steady"
                    and not was_standby
                    and not arrival_active
                    and not approaching_preheat
                    and not weighted_from_simulation
                    and weighted_temp is not None
                    and wake_margin >= 0.04
                    and floor_eq_elapsed_sec >= FLOOR_EQUILIBRIUM_MIN * 60.0
                    and (current_gw_target is None or current_gw_target <= eff_min_floor + 1.5)
                    and t_in >= eq_min_temp - 1e-9
                    and eff_primary_temp >= eq_min_temp - 1e-9
                    and indoor_slope_c_per_h >= FLOOR_EQUILIBRIUM_MIN_SLOPE_C_PER_H
                ):
                    self._in_standby = True
                    self._standby_reason_kind = "equilibrium"
                    floor_eq_triggered = True
                elif weighted_temp is not None and t_in <= target_temp - wake_margin + 1e-9:
                    self._in_standby = False
                    self._standby_reason_kind = "deadband"
                elif (
                    schedule_phase == "steady"
                    and self._in_standby
                    and weighted_temp is not None
                    and not weighted_from_simulation
                    and not ch_burning
                    and indoor_slope_c_per_h <= -eff_predict_min_slope
                    and self._standby_since is not None
                    and _elapsed_sec(now, self._standby_since) >= PREDICT_MIN_HOLD_MIN * 60.0
                    and t_in + indoor_slope_c_per_h * (eff_predict_lead_min / 60.0) <= target_temp - wake_margin + 1e-9
                ):
                    self._in_standby = False
                    self._standby_reason_kind = "deadband"
                    predictive_wake = True
                elif (
                    self._last_command_at is None
                    and not self._in_standby
                    and not weighted_from_simulation
                    and weighted_temp is not None
                ):
                    if (
                        driver_mode_hint == "flow_temp"
                        and current_gw_target is not None
                        and current_gw_target <= resolved.standby_flow_temp + 0.5
                        and t_in > target_temp - wake_margin
                    ) or (t_in >= target_temp + upper_deadband - 1e-9 and not ch_burning):
                        self._in_standby = True
                        self._standby_reason_kind = "restore"

            if self._in_standby and not was_standby:
                self._standby_since = now
                self.strategy.decay_positive_integral(0.4)
                self._stall_since = None
                self._stall_escalation_stage = 0
            elif not self._in_standby:
                self._standby_since = None

            if self._in_standby:
                next_state = "standby_coast"
            elif (
                schedule_phase == "preheat"
                or arrival_active
                or (schedule_phase not in ("early_coast", "ramp_down") and (target_temp - t_in) >= 0.45)
            ):
                next_state = "preheat_boost"
                if prev_state != "preheat_boost":
                    self.strategy.clear_negative_integral()
            else:
                next_state = "active_burn"

        self._state = next_state

        # Persistent deficit relaxation timer (preserved across CH combustion bursts!)
        if (
            not self._in_standby
            and not boiler.dhw_active
            and schedule_phase not in ("early_coast", "ramp_down")
            and weighted_temp is not None
            and (target_temp - weighted_temp) >= resolved.deficit_relax_c - 1e-9
        ):
            if self._deficit_since is None and not ch_burning:
                self._deficit_since = now
        else:
            self._deficit_since = None

        deficit_sec = _elapsed_sec(now, self._deficit_since) if self._deficit_since is not None else 0.0
        deficit_min = max(0, int(deficit_sec // 60))
        deficit_relaxed = bool(
            resolved.deficit_relax_minutes > 0 and deficit_sec >= float(resolved.deficit_relax_minutes) * 60.0
        )
        min_effective_delta = 1.0 if deficit_relaxed else 2.0

        # Compute physics strategy output strictly from explicit ThermalState
        lag_freeze_integral = bool(
            weighted_temp is not None
            and weighted_temp < target_temp
            and sensor_lag_guard
            and not stall_escalation_active
        )
        allow_integral = (
            next_state in ("active_burn", "preheat_boost")
            and not lag_freeze_integral
        )
        eff_boost_delta = arrival_boost_delta_c if occupancy_mode == "arrival_boost" else 0.0
        eff_target_for_strategy = (
            min(target_temp, floor_t)
            if schedule_phase in ("early_coast", "ramp_down")
            else target_temp
        )
        breakdown, final_cmd = self.strategy.compute(
            thermal_state=next_state,
            weighted_temp=weighted_temp,
            target_temp=eff_target_for_strategy,
            indoor_slope_c_per_h=indoor_slope_c_per_h,
            outdoor_temp=outdoor_temp,
            forecast_temp_2h=forecast_temp_2h,
            resolved=resolved,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=dt_seconds,
            allow_integral=allow_integral,
            schedule_phase=schedule_phase,
            arrival_boost_delta_c=eff_boost_delta,
            failsafe_max_flow_temp=failsafe_max_flow_temp,
            min_active_floor_override=eff_min_floor if resolved.boiler_type == "standard_radiator" else None,
            stall_escalation_bias_c=stall_escalation_bias_c,
        )

        self._last_desired_flow = breakdown.desired_flow_temp
        # Update stall escalation timer (keep latched through target->upper_deadband until standby_coast;
        # ignore transient burst slope ripples while accumulating stall duration)
        # Check whether the boiler is actually stuck at the low-efficiency floor (gw setpoint or desired)
        gw_pinned_at_floor = (
            driver_mode_hint == "flow_temp"
            and current_gw_target is not None
            and current_gw_target <= eff_min_floor + 1.0 + 1e-9
        )
        stall_eligible = (
            next_state == "active_burn"
            and resolved.boiler_type == "standard_radiator"
            and schedule_phase == "steady"
            and not arrival_active
            and not approaching_preheat
            and not weighted_from_simulation
            and weighted_temp is not None
            and (
                stall_escalation_active
                or (
                    t_in < target_temp - 0.05 - 1e-9
                    and (breakdown.desired_flow_temp <= eff_min_floor + 1.0 + 1e-9 or gw_pinned_at_floor)
                )
            )
        )
        if stall_eligible:
            if self._stall_since is None:
                self._stall_since = now
            self._stall_escalation_stage = stall_stage_active
        else:
            self._stall_since = None
            self._stall_escalation_stage = 0
            stall_escalation_active = False

        floor_cruise_eligible = (
            next_state == "active_burn"
            and resolved.boiler_type == "standard_radiator"
            and driver_mode_hint == "flow_temp"
            and schedule_phase == "steady"
            and not arrival_active
            and not approaching_preheat
            and not weighted_from_simulation
            and not stall_escalation_active
            and weighted_temp is not None
            and breakdown.desired_flow_temp <= eff_min_floor + 1.0 + 1e-9
            and (current_gw_target is None or current_gw_target <= eff_min_floor + 1.5)
            and t_in >= target_temp - wake_margin - 0.08 - 1e-9
        )
        if floor_cruise_eligible:
            if self._floor_cruise_since is None:
                self._floor_cruise_since = now
        else:
            self._floor_cruise_since = None

        # Ensure standby command uses hardware min bound in flow_temp mode
        if next_state == "standby_coast" and breakdown.active_driver_mode == "flow_temp":
            hw_min = safe_float((climate_attrs or {}).get("min_temp"), 20.0)
            assert hw_min is not None
            standby_val = round(max(hw_min, min(resolved.standby_flow_temp, resolved.min_active_flow_temp)) * 2.0) / 2.0
            ActuatorDriver.set_flow_payload(final_cmd, standby_val)
            breakdown.desired_flow_temp = standby_val
            breakdown.recommended_command_value = standby_val

        # Compose human-readable explanation
        if next_state == "open_loop_failsafe":
            reason = f"主力室温传感器异常，已切换室外气候补偿保底供暖（{float(final_cmd.get('value', 0.0)):.1f}°C）"
        elif next_state == "dhw_recover":
            if boiler.dhw_active:
                reason = "生活热水运行中（三通阀优先供给热水），冻结积分并暂缓下发采暖指令"
            else:
                rem = max(0, int((self._post_dhw_recovery_until - now).total_seconds())) if self._post_dhw_recovery_until else 0
                reason = f"生活热水刚结束，柔和恢复采暖（防余热过冲，剩 {max(1, (rem + 59) // 60)} 分钟）"
        elif next_state == "standby_coast":
            val_out = float(final_cmd.get("value", resolved.standby_flow_temp))
            if schedule_phase in ("early_coast", "ramp_down"):
                reason = f"睡前滑行降温中（当前 {t_in:.1f}°C / 保底 {floor_t:.1f}°C），下发待机水温 {val_out:.1f}°C"
            elif lag_triggered_standby or (self._standby_reason_kind == "lag" and sensor_lag_minutes >= SENSOR_LAG_MIN_MINUTES):
                reason = f"主力传感器已 {int(round(sensor_lag_minutes))} 分钟未刷新且近期已供热，提前切待机 {val_out:.1f}°C 防过冲"
            elif self._standby_reason_kind == "lag":
                reason = f"防过冲待机滑行中（当前 {t_in:.1f}°C / 目标 {target_temp:.1f}°C），维持待机水温 {val_out:.1f}°C"
            elif floor_eq_triggered or self._standby_reason_kind == "equilibrium":
                reason = (
                    f"低负荷热平衡巡航达标（加权 {t_in:.1f}°C / 主控室 {eff_primary_temp:.1f}°C ≥ 目标 {target_temp:.1f}°C），"
                    f"主动切待机 {val_out:.1f}°C 节能滑行"
                )
            elif occupancy_mode == "away_eco":
                reason = f"离家温和节能已达标（{t_in:.1f}°C / 目标 {target_temp:.1f}°C），切待机 {val_out:.1f}°C 零耗气休眠"
            else:
                reason = f"当前室温 {t_in:.1f}°C 已达上死区（目标 {target_temp:.1f}°C），切待机 {val_out:.1f}°C 零耗气休眠"
        elif predictive_wake:
            reason = (
                f"斜率预测提前唤醒：室温 {t_in:.1f}°C 正以 {indoor_slope_c_per_h:.2f}°C/h 下降，"
                f"预计 {int(eff_predict_lead_min)} 分钟内触及唤醒线，提前点火防掉温"
            )
        elif next_state == "preheat_boost":
            if schedule_phase == "preheat" or arrival_active:
                reason = f"智能预热快拉中（目标 {target_temp:.1f}°C，建议水温 {breakdown.desired_flow_temp:.1f}°C）"
            else:
                reason = f"大欠温快拉回补中（室温 {t_in:.1f}°C / 目标 {target_temp:.1f}°C，建议水温 {breakdown.desired_flow_temp:.1f}°C）"
        elif stall_escalation_active:
            reason = (
                f"低负荷滞留抬温破局（阶段 {stall_stage_active}，+{stall_escalation_bias_c:.0f}°C → "
                f"{breakdown.desired_flow_temp:.1f}°C）"
            )
        else:
            mode_tag = "高穿透脉冲稳温" if resolved.boiler_type == "standard_radiator" else "冷凝连续低温补偿"
            reason = f"{mode_tag}运行中（目标 {target_temp:.1f}°C，建议 {breakdown.desired_flow_temp:.1f}°C）"

        # --- Command throttling / S.07 / S.08 protection ---
        throttled = False
        cooldown = 0
        lock_remaining = 0
        should_send = True
        new_val = float(final_cmd.get("value", 0.0))
        ref_val = (
            current_gw_target
            if current_gw_target is not None
            else (self._last_command_value if self._last_command_value is not None else new_val)
        )

        if not final_cmd.get("entity_id"):
            should_send = False
            reason = "尚未绑定威能可写控制实体"
        elif ch_burning:
            throttled = True
            should_send = False
            reason = (
                f"锅炉采暖燃烧中，本周期免干扰；熄火后将切至待机水温 {new_val:.1f}°C"
                if self._in_standby
                else f"锅炉采暖燃烧中（当前设定 {ref_val:.1f}°C），本周期免干扰"
            )
        elif boiler.dhw_active:
            throttled = True
            should_send = False
            reason = "生活热水运行中（三通阀优先供给热水），暂缓调整采暖水温"
        elif boiler.gateway_offline:
            throttled = True
            should_send = False
            reason = "威能云端已断线或主控实体不可用，已暂缓下发等待重连"
        elif (
            self._last_command_at is None
            and current_gw_target is not None
            and abs(new_val - current_gw_target) < 0.05
        ):
            throttled = True
            should_send = False
        elif self._last_command_at is not None:
            since_cmd = int(_elapsed_sec(now, self._last_command_at))
            eff_delta = abs(new_val - ref_val)
            is_upward = new_val > ref_val + 0.01
            is_downward = new_val < ref_val - 0.01
            mode_switch = self._last_command_standby is not None and self._last_command_standby != self._in_standby
            post_burn_lock_sec = max(900, resolved.command_min_interval_sec * 3)
            fast_upward_lock_sec = max(300, resolved.command_min_interval_sec)
            since_burn_end = int(_elapsed_sec(now, self._last_burn_ended_at)) if self._last_burn_ended_at else None
            is_hw_anti_cycle = (boiler.burn_status_code in (7, 8)) or boiler.s08_lockout
            is_hw_idle = boiler.burn_status_code == 0
            eff_min_delta = 1.0 if stall_escalation_active else min_effective_delta
            allow_s08_upward = bool(
                is_upward
                and (
                    (eff_delta >= 2.0 and since_cmd >= resolved.command_min_interval_sec)
                    or stall_escalation_active
                    or next_state == "preheat_boost"
                )
            )
            same_as_last = (
                self._last_command_value is not None
                and abs(new_val - self._last_command_value) < 0.05
                and not mode_switch
            )

            if same_as_last and since_cmd < 60:
                throttled = True
                cooldown = max(0, 60 - since_cmd)
                should_send = False
            elif not mode_switch and eff_delta < eff_min_delta:
                throttled = True
                should_send = False
            elif is_hw_idle:
                if mode_switch or (eff_delta >= eff_min_delta and since_cmd >= 60):
                    should_send = True
                else:
                    throttled = True
                    cooldown = max(0, 60 - since_cmd)
                    should_send = False
            elif is_hw_anti_cycle:
                # While active on a standard radiator boiler, don't let transient D-term slam a high-penetration
                # pulse (>=66°C) back down into the 64°C short-cycle trap mid-climb during S.08.
                suppress_mid_climb_drop = (
                    resolved.boiler_type == "standard_radiator"
                    and not self._in_standby
                    and is_downward
                    and new_val <= eff_min_floor + 0.5 + 1e-9
                    and ref_val >= eff_min_floor + 1.5 - 1e-9
                    and t_in < target_temp + upper_deadband - 1e-9
                )
                if self._in_standby or (is_downward and not suppress_mid_climb_drop):
                    should_send = True
                elif suppress_mid_climb_drop:
                    throttled = True
                    cooldown = resolved.command_min_interval_sec
                    should_send = False
                    reason = f"脉冲升温收尾中，保持当前穿透水温 {ref_val:.1f}°C 避免跌回低负荷短循环"
                elif boiler.burn_status_code == 7:
                    throttled = True
                    cooldown = post_burn_lock_sec
                    lock_remaining = cooldown
                    should_send = False
                    reason = "威能熄火水泵后循环（S.07），暂缓上调水温以防打断防短循环"
                elif since_burn_end is not None:
                    req_lock = fast_upward_lock_sec if allow_s08_upward else post_burn_lock_sec
                    if since_burn_end >= req_lock:
                        should_send = True
                    else:
                        throttled = True
                        cooldown = req_lock - since_burn_end
                        lock_remaining = cooldown
                        should_send = False
                        reason = f"威能防短循环期间（S.08，剩 {max(1, (cooldown + 59) // 60)} 分钟），暂缓上调水温"
                else:
                    req_lock = fast_upward_lock_sec if allow_s08_upward else post_burn_lock_sec
                    if since_cmd >= req_lock:
                        should_send = True
                    else:
                        throttled = True
                        cooldown = req_lock - since_cmd
                        lock_remaining = cooldown
                        should_send = False
                        reason = f"威能防短循环期间（S.08，剩 {max(1, (cooldown + 59) // 60)} 分钟），暂缓上调水温"
            elif boiler.burn_status_code is None:
                if (
                    is_upward
                    and not mode_switch
                    and since_burn_end is not None
                    and since_burn_end < (fast_upward_lock_sec if allow_s08_upward else post_burn_lock_sec)
                    and eff_delta < 4.0
                ):
                    req_lock = fast_upward_lock_sec if allow_s08_upward else post_burn_lock_sec
                    throttled = True
                    cooldown = req_lock - since_burn_end
                    lock_remaining = cooldown
                    should_send = False
                    reason = f"防短循环冷却期（剩 {max(1, (cooldown + 59) // 60)} 分钟），暂缓上调水温"
                elif not mode_switch and (eff_delta < eff_min_delta or since_cmd < resolved.command_min_interval_sec):
                    throttled = True
                    cooldown = max(0, resolved.command_min_interval_sec - since_cmd)
                    should_send = False
            elif not mode_switch and (eff_delta < eff_min_delta or since_cmd < resolved.command_min_interval_sec):
                throttled = True
                cooldown = max(0, resolved.command_min_interval_sec - since_cmd)
                should_send = False

            if should_send and deficit_relaxed and not mode_switch and eff_delta < 2.0 and not stall_escalation_active:
                reason = f"室温持续偏低满 {deficit_min} 分钟，放宽节流微调水温至 {new_val:.1f}°C"

        # Never let BLE lag guard block waking up from standby_coast or stall escalation
        is_waking = (
            (self._last_command_standby is True and not self._in_standby)
            or (
                breakdown.active_driver_mode == "flow_temp"
                and ref_val <= resolved.standby_flow_temp + 0.5
                and new_val > resolved.standby_flow_temp + 0.5
            )
        )
        if not self._in_standby and not is_waking and not stall_escalation_active and sensor_lag_guard and should_send and new_val > ref_val + 0.01:
            throttled = True
            should_send = False
            reason = f"主力温度传感器已 {int(round(sensor_lag_minutes))} 分钟未刷新且近期已供热，暂缓上调水温防过冲"

        trv_alert, trv_msg = self._detect_trv_choking(
            now, ch_burning, boiler.dhw_active, boiler.flow_temp, boiler.return_temp,
            breakdown.desired_flow_temp, weighted_temp, target_temp, cycles_last_hour, resolved,
        )
        post_dhw_rem = (
            int(_elapsed_sec(self._post_dhw_recovery_until, now))
            if (post_dhw_recovery and self._post_dhw_recovery_until is not None)
            else 0
        )

        status = ThermalStatus(
            state=next_state,
            burning=ch_burning,
            lock_remaining_sec=lock_remaining,
            cycles_last_hour=cycles_last_hour,
            command_throttled=throttled,
            command_cooldown_sec=cooldown,
            post_dhw_recovery_remaining_sec=post_dhw_rem,
            deficit_relaxed=deficit_relaxed,
            deficit_duration_min=deficit_min,
            sensor_lag_guard_active=sensor_lag_guard,
            sensor_lag_minutes=max(0, int(round(sensor_lag_minutes))),
            predictive_wake_triggered=predictive_wake,
            equilibrium_standby_triggered=(
                next_state == "standby_coast"
                and (floor_eq_triggered or self._standby_reason_kind == "equilibrium")
            ),
            trv_choking_alert=trv_alert,
            trv_alert_message=trv_msg,
            reason=reason,
        )
        return ThermalStepResult(status=status, breakdown=breakdown, should_send=should_send, command=final_cmd)

    def mark_command_sent(self, now: datetime, value: float) -> None:
        self._last_command_at = now
        self._last_command_value = value
        self._last_command_standby = self._in_standby

    def export_state(self) -> Dict[str, Any]:
        def _dt(v: Optional[datetime]) -> Optional[str]:
            return v.isoformat() if v is not None else None

        return {
            "state": self._state,
            "in_standby": self._in_standby,
            "standby_since": _dt(self._standby_since),
            "standby_reason_kind": self._standby_reason_kind,
            "floor_cruise_since": _dt(self._floor_cruise_since),
            "stall_since": _dt(self._stall_since),
            "stall_escalation_stage": self._stall_escalation_stage,
            "last_target_temp": self._last_target_temp,
            "last_desired_flow": self._last_desired_flow,
            "pid_integral": self.strategy.export_integral(),
            "last_burning": self._last_burning,
            "state_changed_at": _dt(self._state_changed_at),
            "last_burn_ended_at": _dt(self._last_burn_ended_at),
            "last_burning_delta_t": self._last_burning_delta_t,
            "last_command_at": _dt(self._last_command_at),
            "last_command_value": self._last_command_value,
            "last_command_standby": self._last_command_standby,
            "last_dhw_active": self._last_dhw_active,
            "last_dhw_ended_at": _dt(self._last_dhw_ended_at),
            "dhw_session_accum_sec": round(self._dhw_session_accum_sec, 2),
            "post_dhw_recovery_until": _dt(self._post_dhw_recovery_until),
            "ignition_timestamps": [ts.isoformat() for ts in self._ignition_timestamps],
            "burn_history": [[ts.isoformat(), round(float(sec), 2)] for ts, sec in self._burn_history],
            "deficit_since": _dt(self._deficit_since),
        }

    def restore_state(self, data: Dict[str, Any], now_utc: datetime) -> None:
        if not isinstance(data, dict):
            return

        def _parse(raw: Any) -> Optional[datetime]:
            if not raw or not isinstance(raw, str):
                return None
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None

        if data.get("pid_integral") is not None:
            self.strategy.restore_integral(data["pid_integral"])
        self._in_standby = bool(data.get("in_standby", False))
        self._standby_since = _parse(data.get("standby_since")) if self._in_standby else None
        if self._in_standby and self._standby_since is None:
            self._standby_since = now_utc
        raw_sb_kind = data.get("standby_reason_kind")
        if raw_sb_kind in ("deadband", "lag", "equilibrium", "coast", "restore"):
            self._standby_reason_kind = raw_sb_kind
        else:
            self._standby_reason_kind = "deadband"
        self._floor_cruise_since = None if self._in_standby else _parse(data.get("floor_cruise_since"))
        self._stall_since = None if self._in_standby else _parse(data.get("stall_since"))
        parsed_stage = safe_float(data.get("stall_escalation_stage"), 0.0)
        self._stall_escalation_stage = (
            max(0, min(2, int(parsed_stage or 0))) if not self._in_standby else 0
        )
        self._last_target_temp = safe_float(data.get("last_target_temp"))
        self._last_desired_flow = safe_float(data.get("last_desired_flow"))
        raw_state = data.get("state")
        if raw_state in ("standby_coast", "preheat_boost", "active_burn", "dhw_recover", "open_loop_failsafe"):
            self._state = raw_state
        if data.get("last_burning") is not None:
            self._last_burning = bool(data["last_burning"])
        self._state_changed_at = _parse(data.get("state_changed_at"))
        self._last_burn_ended_at = _parse(data.get("last_burn_ended_at"))
        self._last_burning_delta_t = safe_float(data.get("last_burning_delta_t"))
        self._last_command_at = _parse(data.get("last_command_at"))
        self._last_command_value = safe_float(data.get("last_command_value"))
        sb_val = data.get("last_command_standby")
        self._last_command_standby = bool(sb_val) if sb_val is not None else None
        self._last_dhw_active = bool(data.get("last_dhw_active", False))
        self._last_dhw_ended_at = _parse(data.get("last_dhw_ended_at"))
        accum_val = safe_float(data.get("dhw_session_accum_sec"), 0.0)
        self._dhw_session_accum_sec = max(0.0, accum_val if accum_val is not None else 0.0)
        rec_until = _parse(data.get("post_dhw_recovery_until"))
        self._post_dhw_recovery_until = rec_until if (rec_until and rec_until > now_utc) else None

        one_hour_ago = now_utc - timedelta(hours=1)
        self._ignition_timestamps.clear()
        for raw_ts in data.get("ignition_timestamps") or []:
            dt = _parse(raw_ts)
            if dt is not None and dt >= one_hour_ago:
                self._ignition_timestamps.append(dt)

        burn_cutoff = now_utc - timedelta(minutes=35)
        self._burn_history.clear()
        for entry in data.get("burn_history") or []:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                dt = _parse(entry[0])
                sec_opt = safe_float(entry[1], 0.0)
                sec = sec_opt if sec_opt is not None else 0.0
                if dt is not None and dt >= burn_cutoff and sec > 0.0:
                    self._burn_history.append((dt, min(120.0, sec)))
        self._deficit_since = _parse(data.get("deficit_since"))
