"""Anti-short-cycling guard and mechanical TRV choking detector."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, Optional, Tuple

from .models import ControllerBreakdown, ControllerParams, GuardStatus

SENSOR_LAG_MIN_MINUTES: float = 12.0
SENSOR_LAG_MAX_HOLD_MINUTES: float = 35.0

# 离家节能死区（v4.1.2）：死区跨越目标（+0.10 停 / -0.05 唤醒）并按室温下降斜率提前唤醒，
# 抵消暖气片复热延迟与蓝牙阶梯上报滞后导致的谷值深探（2026-12-20 遥测闭环回放标定）。
ECO_UPPER_DEADBAND_C: float = 0.10
ECO_WAKE_MARGIN_C: float = 0.05
ECO_PREDICT_LEAD_MIN: float = 15.0
ECO_PREDICT_MIN_SLOPE_C_PER_H: float = 0.30
ECO_PREDICT_MIN_HOLD_MIN: float = 8.0

# 白天居家死区封顶（v4.1.3）：消除与提前泄积分造成的真空死锁区，推动高水温穿透达标后进入 30°C 休眠。
DAY_UPPER_DEADBAND_CAP_C: float = 0.12
DAY_WAKE_MARGIN_CAP_C: float = 0.12


def is_sensor_lag_guard_active(
    *,
    arrival_boost_active: bool,
    schedule_phase: str,
    sensor_lag_minutes: float,
    recent_burn_min: float,
    weighted_temp: Optional[float],
    target_temp: float,
    suppress_lag_hold: bool = False,
    approaching_preheat: bool = False,
) -> bool:
    """Return True when BLE step-reporting lag (12..35 min) should pause upward bumps / positive I / early hold.

    Once primary readings remain unchanged for >35 minutes despite recent heating, the system is in true
    thermal equilibrium (or handed over to IntegrationWatchdog at 45 min) rather than waiting on a delayed
    BLE packet, so neither integral freezing nor synthetic unreported-rise standby triggers should fire.
    """
    if (
        suppress_lag_hold
        or approaching_preheat
        or arrival_boost_active
        or schedule_phase in ("early_coast", "ramp_down", "preheat")
        or sensor_lag_minutes < SENSOR_LAG_MIN_MINUTES
        or sensor_lag_minutes > SENSOR_LAG_MAX_HOLD_MINUTES
        or recent_burn_min < 4.0
        or weighted_temp is None
        or weighted_temp < target_temp - 0.15 - 1e-9
    ):
        return False
    return True


class AntiShortCycleGuard:
    """Protects radiator boilers against frequent ignition cycles and API flooding."""

    POST_DHW_MIN_DURATION_SEC: float = 360.0
    POST_DHW_SESSION_GAP_SEC: float = 900.0
    POST_DHW_RECOVERY_WINDOW_SEC: float = 1800.0

    def __init__(self) -> None:
        self._last_burning: Optional[bool] = None
        self._state_changed_at: Optional[datetime] = None
        self._pending_ignition_at: Optional[datetime] = None
        self._ignition_timestamps: Deque[datetime] = deque(maxlen=60)
        self._flow_history: Deque[Tuple[datetime, float]] = deque(maxlen=40)
        self._last_command_at: Optional[datetime] = None
        self._last_command_value: Optional[float] = None
        self._last_burn_ended_at: Optional[datetime] = None
        self._last_command_deadband: Optional[bool] = None
        self._forced_hold_state: Optional[bool] = None  # True=keep heat, False=keep off
        self._in_deadband_hold: bool = False
        self._in_soft_maintain: bool = False
        self._last_command_soft_maintain: Optional[bool] = None
        self._last_dhw_active: bool = False
        self._last_dhw_ended_at: Optional[datetime] = None
        self._dhw_active_since: Optional[datetime] = None
        self._dhw_session_accum_sec: float = 0.0
        self._post_dhw_recovery_until: Optional[datetime] = None
        self._last_dhw_tick_at: Optional[datetime] = None
        self._last_burning_delta_t: Optional[float] = None
        self._hw_last_start_count: Optional[int] = None
        self._hw_ignition_events: Deque[Tuple[datetime, int]] = deque(maxlen=120)
        self._burn_history: Deque[Tuple[datetime, float]] = deque(maxlen=180)
        self._deficit_since: Optional[datetime] = None
        self._deadband_hold_since: Optional[datetime] = None

    def get_recent_burn_minutes(self, now: datetime, window_minutes: int = 35) -> float:
        """Return total CH combustion duration (minutes) within the recent rolling window."""
        cutoff = now - timedelta(minutes=max(1, int(window_minutes)))
        while self._burn_history and self._burn_history[0][0] < cutoff:
            self._burn_history.popleft()
        total_sec = sum(sec for ts, sec in self._burn_history if ts >= cutoff)
        return round(total_sec / 60.0, 2)

    @property
    def in_deadband_hold(self) -> bool:
        return self._in_deadband_hold

    @property
    def in_soft_maintain(self) -> bool:
        return self._in_soft_maintain

    @staticmethod
    def _set_flow_payload(cmd: Dict[str, Any], value: float) -> None:
        cmd["value"] = value
        if cmd.get("domain") == "climate":
            cmd["payload"] = {"entity_id": cmd["entity_id"], "temperature": value}
        else:
            cmd["payload"] = {"entity_id": cmd["entity_id"], "value": value}

    def export_state(self) -> Dict[str, Any]:
        """Serialize anti-short-cycling & recovery runtime state for warm restarts."""
        def _dt(v: Optional[datetime]) -> Optional[str]:
            return v.isoformat() if v is not None else None

        return {
            "in_deadband_hold": self._in_deadband_hold,
            "last_burning": self._last_burning,
            "state_changed_at": _dt(self._state_changed_at),
            "last_burn_ended_at": _dt(self._last_burn_ended_at),
            "last_dhw_active": self._last_dhw_active,
            "last_dhw_ended_at": _dt(self._last_dhw_ended_at),
            "dhw_session_accum_sec": round(self._dhw_session_accum_sec, 2),
            "post_dhw_recovery_until": _dt(self._post_dhw_recovery_until),
            "last_command_at": _dt(self._last_command_at),
            "last_command_value": self._last_command_value,
            "last_command_deadband": self._last_command_deadband,
            "ignition_timestamps": [ts.isoformat() for ts in self._ignition_timestamps],
            "hw_last_start_count": self._hw_last_start_count,
            "hw_ignition_events": [[ts.isoformat(), int(cnt)] for ts, cnt in self._hw_ignition_events],
            "burn_history": [[ts.isoformat(), round(float(sec), 2)] for ts, sec in self._burn_history],
            "deficit_since": _dt(self._deficit_since),
            "last_burning_delta_t": self._last_burning_delta_t,
            "deadband_hold_since": _dt(self._deadband_hold_since),
            "in_soft_maintain": self._in_soft_maintain,
            "last_command_soft_maintain": self._last_command_soft_maintain,
        }

    def restore_state(self, data: Dict[str, Any], now_utc: datetime) -> None:
        """Restore anti-short-cycling & recovery runtime state from checkpoint."""
        if not isinstance(data, dict):
            return

        def _parse_dt(raw: Any) -> Optional[datetime]:
            if not raw or not isinstance(raw, str):
                return None
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt
            except ValueError:
                return None

        if "in_deadband_hold" in data:
            self._in_deadband_hold = bool(data["in_deadband_hold"])
        self._in_soft_maintain = bool(data.get("in_soft_maintain", False)) and not self._in_deadband_hold
        sm_raw = data.get("last_command_soft_maintain")
        self._last_command_soft_maintain = bool(sm_raw) if sm_raw is not None else None
        self._deadband_hold_since = _parse_dt(data.get("deadband_hold_since")) if self._in_deadband_hold else None
        if self._in_deadband_hold and self._deadband_hold_since is None:
            self._deadband_hold_since = now_utc
        if data.get("last_burning") is not None:
            self._last_burning = bool(data["last_burning"])
        self._state_changed_at = _parse_dt(data.get("state_changed_at"))
        self._last_burn_ended_at = _parse_dt(data.get("last_burn_ended_at"))
        self._last_dhw_active = bool(data.get("last_dhw_active", False))
        self._last_dhw_ended_at = _parse_dt(data.get("last_dhw_ended_at"))
        try:
            self._dhw_session_accum_sec = max(0.0, float(data.get("dhw_session_accum_sec", 0.0)))
        except (TypeError, ValueError):
            self._dhw_session_accum_sec = 0.0
        rec_until = _parse_dt(data.get("post_dhw_recovery_until"))
        self._post_dhw_recovery_until = rec_until if (rec_until and rec_until > now_utc) else None
        self._last_command_at = _parse_dt(data.get("last_command_at"))
        val_raw = data.get("last_command_value")
        self._last_command_value = float(val_raw) if val_raw is not None else None
        db_raw = data.get("last_command_deadband")
        self._last_command_deadband = bool(db_raw) if db_raw is not None else None

        one_hour_ago = now_utc - timedelta(hours=1)
        self._ignition_timestamps.clear()
        for raw_ts in data.get("ignition_timestamps") or []:
            dt = _parse_dt(raw_ts)
            if dt is not None and dt >= one_hour_ago:
                self._ignition_timestamps.append(dt)

        hw_last = data.get("hw_last_start_count")
        self._hw_last_start_count = int(hw_last) if hw_last is not None else None
        self._hw_ignition_events.clear()
        for entry in data.get("hw_ignition_events") or []:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                dt = _parse_dt(entry[0])
                try:
                    cnt = int(entry[1])
                except (TypeError, ValueError):
                    cnt = 0
                if dt is not None and dt >= one_hour_ago and cnt > 0:
                    self._hw_ignition_events.append((dt, cnt))

        burn_cutoff = now_utc - timedelta(minutes=35)
        self._burn_history.clear()
        for entry in data.get("burn_history") or []:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                dt = _parse_dt(entry[0])
                try:
                    sec = float(entry[1])
                except (TypeError, ValueError):
                    sec = 0.0
                if dt is not None and dt >= burn_cutoff and sec > 0.0:
                    self._burn_history.append((dt, min(120.0, sec)))

        self._deficit_since = _parse_dt(data.get("deficit_since"))
        dt_val = data.get("last_burning_delta_t")
        self._last_burning_delta_t = float(dt_val) if dt_val is not None else None

    def reset_command_cooldown(self) -> None:
        """Clear gateway command throttle so mode switch dispatches immediately."""
        self._last_command_at = None
        self._last_command_value = None
        self._last_command_deadband = None

    def update_dhw_state(
        self,
        now: datetime,
        dhw_active: bool,
        min_duration_sec: float = POST_DHW_MIN_DURATION_SEC,
        session_gap_sec: float = POST_DHW_SESSION_GAP_SEC,
        recovery_window_sec: float = POST_DHW_RECOVERY_WINDOW_SEC,
    ) -> None:
        """Track sustained DHW draws (showers) and arm a configurable gentle CH recovery window."""
        active = bool(dhw_active)
        if recovery_window_sec <= 0.0:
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
            if (
                self._last_dhw_ended_at is None
                or (now - self._last_dhw_ended_at).total_seconds() > session_gap_sec
            ):
                self._dhw_session_accum_sec = 0.0
            self._dhw_active_since = now
        elif active and self._last_dhw_active:
            if self._dhw_active_since is not None:
                total_sec = self._dhw_session_accum_sec + max(
                    0.0, (now - self._dhw_active_since).total_seconds()
                )
                if total_sec >= min_duration_sec:
                    self._post_dhw_recovery_until = now + timedelta(seconds=recovery_window_sec)
        elif not active and self._last_dhw_active:
            self._last_dhw_ended_at = now
            if self._dhw_active_since is not None:
                self._dhw_session_accum_sec += max(
                    0.0, (now - self._dhw_active_since).total_seconds()
                )
                self._dhw_active_since = None
            if self._dhw_session_accum_sec >= min_duration_sec:
                self._post_dhw_recovery_until = now + timedelta(seconds=recovery_window_sec)
        elif not active and self._post_dhw_recovery_until is not None and now >= self._post_dhw_recovery_until:
            self._post_dhw_recovery_until = None

        self._last_dhw_active = active
        self._last_dhw_tick_at = now

    def is_post_dhw_recovery(self, now: datetime) -> bool:
        """Return True during the gentle CH recovery window right after a sustained DHW draw."""
        return (
            not self._last_dhw_active
            and self._post_dhw_recovery_until is not None
            and now < self._post_dhw_recovery_until
        )

    def evaluate(
        self,
        now: datetime,
        weighted_temp: Optional[float],
        target_temp: float,
        boiler_burning: bool,
        flow_temp: Optional[float],
        breakdown: ControllerBreakdown,
        command_spec: Dict[str, Any],
        params: ControllerParams,
        schedule_phase: str = "steady",
        boiler_min_flow_temp: Optional[float] = None,
        coast_floor_temp: Optional[float] = None,
        dhw_active: bool = False,
        current_gateway_target: Optional[float] = None,
        boiler_in_s08: bool = False,
        boiler_burn_status_code: Optional[int] = None,
        arrival_boost_active: bool = False,
        return_temp: Optional[float] = None,
        ch_start_count: Optional[int] = None,
        eco_active: bool = False,
        night_schedule_active: bool = False,
        sensor_lag_minutes: float = 0.0,
        dt_seconds: float = 30.0,
        open_loop_failsafe: bool = False,
        weighted_from_simulation: bool = False,
        indoor_slope_c_per_h: Optional[float] = None,
        suppress_lag_hold: bool = False,
        approaching_preheat: bool = False,
        daytime_soft_maintain_enabled: bool = False,
        daytime_overshoot_cut_c: float = 0.30,
        daytime_maintain_flow_drop_c: float = 10.0,
        daytime_maintain_min_flow_c: float = 48.0,
        daytime_maintain_max_flow_c: float = 56.0,
    ) -> Tuple[GuardStatus, bool, Dict[str, Any]]:
        """Decide whether to emit a gateway command and report safety/TRV diagnostics."""
        self.update_dhw_state(
            now,
            dhw_active,
            min_duration_sec=float(params.dhw_recovery_min_duration_min) * 60.0,
            session_gap_sec=float(params.dhw_recovery_session_gap_min) * 60.0,
            recovery_window_sec=float(params.dhw_recovery_window_min) * 60.0,
        )

        # Track actual CH boiler flame transitions (exclude DHW domestic hot water ignitions).
        # Require >=60s sustained burn before committing an ignition, plus >=180s off-gap and
        # >=240s inter-ignition spacing so cloud status flickers never inflate hourly cycle counts.
        ch_burning = bool(boiler_burning and not dhw_active)
        if self._last_burning is None:
            self._last_burning = ch_burning
            self._state_changed_at = now if ch_burning else None
        elif ch_burning != self._last_burning:
            if ch_burning:
                recent_flicker = (
                    self._last_burn_ended_at is not None
                    and (now - self._last_burn_ended_at).total_seconds() < 180.0
                )
                recent_cycle = bool(self._ignition_timestamps) and (
                    (now - self._ignition_timestamps[-1]).total_seconds() < 240.0
                )
                recent_dhw_handoff = (
                    self._last_dhw_ended_at is not None
                    and (now - self._last_dhw_ended_at).total_seconds() < 90.0
                )
                if not recent_flicker and not recent_cycle and not recent_dhw_handoff:
                    self._pending_ignition_at = now
                else:
                    self._pending_ignition_at = None
            else:
                if self._pending_ignition_at is not None:
                    if (now - self._pending_ignition_at).total_seconds() >= 60.0:
                        self._ignition_timestamps.append(self._pending_ignition_at)
                    self._pending_ignition_at = None
                self._last_burn_ended_at = now
            self._last_burning = ch_burning
            self._state_changed_at = now
        elif ch_burning and self._pending_ignition_at is not None:
            if (now - self._pending_ignition_at).total_seconds() >= 60.0:
                self._ignition_timestamps.append(self._pending_ignition_at)
                self._pending_ignition_at = None

        if ch_burning and flow_temp is not None and return_temp is not None:
            self._last_burning_delta_t = round(flow_temp - return_temp, 2)
        if ch_burning:
            self._burn_history.append((now, max(0.0, min(120.0, float(dt_seconds)))))
        recent_burn_min = self.get_recent_burn_minutes(now, window_minutes=35)

        # Prune ignition counts older than 1h.
        # Note: Vaillant eBUS CH_startTimes (d.82) increments in x100 units (once every 100 starts),
        # so 1h cycle counting must rely on debounced CH flame transitions (<45s blip pruning + 90s flicker guard).
        one_hour_ago = now - timedelta(hours=1)
        while self._ignition_timestamps and self._ignition_timestamps[0] < one_hour_ago:
            self._ignition_timestamps.popleft()
        while self._hw_ignition_events and self._hw_ignition_events[0][0] < one_hour_ago:
            self._hw_ignition_events.popleft()

        cycles_last_hour = len(self._ignition_timestamps)
        cycle_count_source = "software"

        # Track flow temperature climb rate for mechanical TRV choking detection
        trv_alert = False
        trv_msg: Optional[str] = None
        burn_elapsed_sec = (
            int((now - self._state_changed_at).total_seconds())
            if (ch_burning and self._state_changed_at)
            else 0
        )
        if flow_temp is not None and not dhw_active:
            self._flow_history.append((now, flow_temp))
            recent = [(ts, f) for ts, f in self._flow_history if ts >= now - timedelta(minutes=3)]
            if (
                len(recent) >= 2
                and ch_burning
                and burn_elapsed_sec >= 180
                and flow_temp > breakdown.desired_flow_temp + 3.0
            ):
                dt_min = max(0.2, (recent[-1][0] - recent[0][0]).total_seconds() / 60.0)
                rise_rate = (recent[-1][1] - recent[0][1]) / dt_min
                if rise_rate >= params.trv_rise_rate_alert_c_per_min and (
                    weighted_temp is not None and weighted_temp < target_temp - 0.3
                ):
                    trv_alert = True
                    trv_msg = (
                        f"检测到水温冲过设定值且骤升（+{rise_rate:.1f}°C/min）但室内偏冷，疑似暖气片机械温控阀"
                        "（TRV）开度过小导致回水憋热停机，建议将主要房间阀门拧至 5 档全开。"
                    )

        effective_delta_t = (
            (flow_temp - return_temp)
            if (ch_burning and flow_temp is not None and return_temp is not None)
            else self._last_burning_delta_t
        )
        if (
            not trv_alert
            and cycles_last_hour >= 5
            and (weighted_temp is not None and weighted_temp < target_temp - 0.3)
            and (effective_delta_t is None or effective_delta_t > 8.5)
        ):
            trv_alert = True
            trv_msg = (
                f"过去 1 小时锅炉点火达 {cycles_last_hour} 次且室温未达标，疑似暖气片水路循环不畅或"
                "机械温控阀关小导致频繁启停。"
            )

        # Desired heating demand with stateful hysteresis (unaffected by transient Vaillant S.08 pauses)
        t_in = weighted_temp if weighted_temp is not None else target_temp
        floor_t = coast_floor_temp if coast_floor_temp is not None else target_temp
        if eco_active:
            upper_deadband = min(params.hysteresis_c, ECO_UPPER_DEADBAND_C)
            wake_margin = min(ECO_WAKE_MARGIN_C, params.hysteresis_c)
        elif night_schedule_active:
            upper_deadband = min(params.hysteresis_c, 0.10)
            wake_margin = min(0.15, params.hysteresis_c)
        else:
            upper_deadband = min(params.hysteresis_c, DAY_UPPER_DEADBAND_CAP_C)
            wake_margin = min(DAY_WAKE_MARGIN_CAP_C, params.hysteresis_c)
        was_in_hold = self._in_deadband_hold
        eco_predictive_wake = False
        night_predictive_wake = False
        day_predictive_wake = False

        sensor_lag_guard = is_sensor_lag_guard_active(
            arrival_boost_active=arrival_boost_active,
            schedule_phase=schedule_phase,
            sensor_lag_minutes=sensor_lag_minutes,
            recent_burn_min=recent_burn_min,
            weighted_temp=weighted_temp,
            target_temp=target_temp,
            suppress_lag_hold=suppress_lag_hold,
            approaching_preheat=approaching_preheat,
        )
        est_unreported_rise = min(0.22, recent_burn_min * 0.018) if sensor_lag_guard else 0.0
        lag_triggered_hold = False
        soft_maintain_scope = bool(
            daytime_soft_maintain_enabled
            and not eco_active
            and not night_schedule_active
            and schedule_phase == "steady"
            and not open_loop_failsafe
            and not arrival_boost_active
        )
        overshoot_cut = max(upper_deadband + 0.05, float(daytime_overshoot_cut_c))

        if open_loop_failsafe:
            # Force-release 30°C deadband lock when all primary sensors are frozen/blind
            self._in_deadband_hold = False
            self._in_soft_maintain = False
        elif schedule_phase in ("early_coast", "ramp_down"):
            self._in_soft_maintain = False
            if not weighted_from_simulation and (
                t_in >= target_temp + 0.1 or (t_in >= floor_t + 0.15 and t_in >= target_temp - 0.5)
            ):
                self._in_deadband_hold = True
            elif t_in <= floor_t - 0.1 or t_in <= target_temp - 0.55:
                self._in_deadband_hold = False
        elif soft_maintain_scope:
            if not weighted_from_simulation and t_in >= target_temp + overshoot_cut - 1e-9:
                # Hard 30°C ceiling only on genuine overshoot (e.g. sunny afternoon)
                self._in_deadband_hold = True
                self._in_soft_maintain = False
            elif self._in_deadband_hold:
                if t_in <= target_temp - wake_margin + 1e-9:
                    self._in_deadband_hold = False
                    self._in_soft_maintain = False
                elif t_in <= target_temp + 0.02 + 1e-9:
                    # Step down from hard 30°C standby into warm maintain instead of letting radiators freeze
                    self._in_deadband_hold = False
                    self._in_soft_maintain = True
            else:
                if not weighted_from_simulation and t_in >= target_temp + upper_deadband - 1e-9:
                    self._in_soft_maintain = True
                elif (
                    sensor_lag_guard
                    and not self._in_soft_maintain
                    and not weighted_from_simulation
                    and not ch_burning
                    and not (
                        indoor_slope_c_per_h is not None
                        and indoor_slope_c_per_h <= -ECO_PREDICT_MIN_SLOPE_C_PER_H
                    )
                    and (t_in + est_unreported_rise) >= target_temp + upper_deadband - 1e-9
                ):
                    self._in_soft_maintain = True
                elif t_in <= target_temp - wake_margin + 1e-9:
                    self._in_soft_maintain = False
        else:
            self._in_soft_maintain = False
            if (arrival_boost_active and t_in < target_temp - 0.1) or (
                schedule_phase == "preheat" and t_in < target_temp + 0.05 - 1e-9
            ):
                self._in_deadband_hold = False
            elif not weighted_from_simulation and t_in >= target_temp + upper_deadband - 1e-9:
                self._in_deadband_hold = True
            elif (
                sensor_lag_guard
                and not was_in_hold
                and not weighted_from_simulation
                and not ch_burning
                and not (
                    indoor_slope_c_per_h is not None
                    and indoor_slope_c_per_h <= -ECO_PREDICT_MIN_SLOPE_C_PER_H
                )
                and (t_in + est_unreported_rise) >= target_temp + upper_deadband - 1e-9
            ):
                self._in_deadband_hold = True
                lag_triggered_hold = True
            elif t_in <= target_temp - wake_margin + 1e-9:
                self._in_deadband_hold = False
            elif (
                schedule_phase == "steady"
                and self._in_deadband_hold
                and not weighted_from_simulation
                and not ch_burning
                and indoor_slope_c_per_h is not None
                and indoor_slope_c_per_h <= -ECO_PREDICT_MIN_SLOPE_C_PER_H
                and self._deadband_hold_since is not None
                and (now - self._deadband_hold_since).total_seconds() >= ECO_PREDICT_MIN_HOLD_MIN * 60.0
                and t_in + indoor_slope_c_per_h * (ECO_PREDICT_LEAD_MIN / 60.0) <= target_temp - wake_margin + 1e-9
            ):
                # Predictive wake: radiators need ~15 min to re-warm, so ignite before the trough
                self._in_deadband_hold = False
                if night_schedule_active:
                    night_predictive_wake = True
                elif eco_active:
                    eco_predictive_wake = True
                else:
                    day_predictive_wake = True
            elif self._last_command_at is None and not self._in_deadband_hold and not weighted_from_simulation:
                if (
                    current_gateway_target is not None
                    and current_gateway_target <= params.standby_flow_temp + 0.5
                    and t_in > target_temp - wake_margin
                ) or (t_in >= target_temp + 0.1 and not ch_burning):
                    self._in_deadband_hold = True

        if self._in_deadband_hold and not was_in_hold:
            self._deadband_hold_since = now
        elif not self._in_deadband_hold:
            self._deadband_hold_since = None

        want_heat = not self._in_deadband_hold
        if (
            want_heat
            and not dhw_active
            and schedule_phase not in ("early_coast", "ramp_down")
            and weighted_temp is not None
            and (target_temp - weighted_temp) >= params.deficit_relax_c - 1e-9
        ):
            if self._deficit_since is None and not ch_burning:
                self._deficit_since = now
        else:
            self._deficit_since = None

        deficit_duration_sec = (now - self._deficit_since).total_seconds() if self._deficit_since is not None else 0.0
        deficit_duration_min = max(0, int(deficit_duration_sec // 60))
        deficit_relaxed = bool(
            params.deficit_relax_minutes > 0 and deficit_duration_sec >= float(params.deficit_relax_minutes) * 60.0
        )
        min_effective_delta = 1.0 if deficit_relaxed else 2.0

        lock_remaining = 0
        guard_state = "burning" if ch_burning else "idle"
        reason = "双闭环预测稳态运行中"
        if eco_predictive_wake:
            reason = (
                f"离家节能预测唤醒：室温 {t_in:.1f}°C 正以 {indoor_slope_c_per_h:.2f}°C/h 下降，"
                f"预计 {int(ECO_PREDICT_LEAD_MIN)} 分钟内跌破 {target_temp - wake_margin:.2f}°C，提前恢复供热"
            )
        elif night_predictive_wake:
            reason = (
                f"夜间休眠预测唤醒：室温 {t_in:.1f}°C 正以 {indoor_slope_c_per_h:.2f}°C/h 下降，"
                f"预计 {int(ECO_PREDICT_LEAD_MIN)} 分钟内跌破 {target_temp - wake_margin:.2f}°C，提前恢复供热"
            )
        elif day_predictive_wake:
            reason = (
                f"白天休眠预测唤醒：室温 {t_in:.1f}°C 正以 {indoor_slope_c_per_h:.2f}°C/h 下降，"
                f"预计 {int(ECO_PREDICT_LEAD_MIN)} 分钟内跌破 {target_temp - wake_margin:.2f}°C，提前恢复供热防锯齿"
            )
        final_command = dict(command_spec)
        soft_maintain_active = bool(want_heat and self._in_soft_maintain)
        soft_maintain_flow_temp: Optional[float] = None

        if not want_heat:
            guard_state = "deadband_hold"
            if breakdown.active_driver_mode == "flow_temp":
                hw_min = boiler_min_flow_temp if boiler_min_flow_temp is not None else 20.0
                standby_val = round(
                    max(hw_min, min(params.standby_flow_temp, params.min_flow_temp)) * 2.0
                ) / 2.0
                self._set_flow_payload(final_command, standby_val)
                if schedule_phase in ("early_coast", "ramp_down"):
                    reason = (
                        f"低温滑行降温中（当前 {t_in:.1f}°C，保底目标 {floor_t:.1f}°C），"
                        f"下发待机水温 {standby_val:.1f}°C 静默省气"
                    )
                elif lag_triggered_hold:
                    reason = (
                        f"主力温度传感器已 {int(round(sensor_lag_minutes))} 分钟未刷新且近期已供热，"
                        f"预估余热已达标，提前下发待机水温 {standby_val:.1f}°C 防过冲"
                    )
                elif eco_active:
                    reason = (
                        f"离家节能已达标（当前 {t_in:.1f}°C / 目标 {target_temp:.1f}°C），"
                        f"下发待机水温 {standby_val:.1f}°C 静默滑行省气"
                    )
                else:
                    reason = (
                        f"当前室温 {t_in:.1f}°C 已进入死区上限（目标 {target_temp:.1f}°C），"
                        f"下发待机水温 {standby_val:.1f}°C 静默保温"
                    )
            elif breakdown.active_driver_mode == "setpoint_offset":
                hold_sp = round(max(12.0, (t_in - 1.0)), 1)
                final_command["payload"] = {"entity_id": final_command["entity_id"], "temperature": hold_sp}
                final_command["value"] = hold_sp
                reason = f"当前室温 {t_in:.1f}°C 已进入死区上限（目标 {target_temp:.1f}°C），维持低负荷保温"
            else:
                reason = f"当前室温 {t_in:.1f}°C 已进入死区上限（目标 {target_temp:.1f}°C），维持低负荷保温"
        elif soft_maintain_active and breakdown.active_driver_mode == "flow_temp":
            hw_min = boiler_min_flow_temp if boiler_min_flow_temp is not None else 20.0
            lo = max(hw_min, float(daytime_maintain_min_flow_c))
            hi = min(params.max_flow_temp, max(lo, float(daytime_maintain_max_flow_c)))
            raw_maintain = breakdown.feedforward_flow_temp - float(daytime_maintain_flow_drop_c)
            maintain_val = round(max(lo, min(hi, raw_maintain)) * 2.0) / 2.0
            soft_maintain_flow_temp = maintain_val
            self._set_flow_payload(final_command, maintain_val)
            reason = (
                f"白天已达标（{t_in:.1f}°C / 目标 {target_temp:.1f}°C），切温和保温水温 {maintain_val:.1f}°C 防锯齿"
                f"（过冲 +{overshoot_cut:.2f}°C 兜底 30°C）"
            )

        # Command throttle / deduplication
        throttled = False
        cooldown = 0
        should_send = True
        new_val = float(final_command.get("value", 0.0))
        ref_val = (
            current_gateway_target
            if current_gateway_target is not None
            else (self._last_command_value if self._last_command_value is not None else new_val)
        )

        if not final_command.get("entity_id"):
            should_send = False
            reason = "尚未绑定威能可写控制实体"
        # 1) Never disturb an active CH combustion cycle under any circumstance
        elif ch_burning:
            throttled = True
            cooldown = 0
            should_send = False
            if self._in_deadband_hold:
                reason = f"锅炉采暖燃烧中，本周期完全不干扰；熄火后将自动切至待机水温 {new_val:.1f}°C"
            else:
                reason = f"锅炉采暖燃烧中（当前设定 {ref_val:.1f}°C），本周期完全不干扰"
        elif dhw_active:
            throttled = True
            cooldown = 0
            should_send = False
            reason = "生活热水运行中（三通阀优先供给生活热水），暂缓调整采暖水温"
        elif (
            self._last_command_at is None
            and current_gateway_target is not None
            and abs(new_val - current_gateway_target) < 0.05
        ):
            throttled = True
            cooldown = 0
            should_send = False
        elif self._last_command_at is not None:
            since_cmd = int((now - self._last_command_at).total_seconds())
            effective_delta = abs(new_val - ref_val)
            is_upward = new_val > ref_val + 0.01
            is_downward = new_val < ref_val - 0.01
            mode_switch = (
                self._last_command_deadband is not None
                and self._last_command_deadband != self._in_deadband_hold
            ) or (
                self._last_command_soft_maintain is not None
                and self._last_command_soft_maintain != self._in_soft_maintain
            )
            post_burn_lock_sec = max(900, params.command_min_interval_sec * 3)
            since_burn_end = (
                int((now - self._last_burn_ended_at).total_seconds())
                if self._last_burn_ended_at is not None
                else None
            )
            is_hw_anti_cycle = (boiler_burn_status_code in (7, 8)) or boiler_in_s08
            is_hw_idle_no_demand = boiler_burn_status_code == 0
            same_as_last_sent = (
                self._last_command_value is not None
                and abs(new_val - self._last_command_value) < 0.05
                and not mode_switch
            )

            # 1B) Deduplicate identical in-flight commands while cloud gateway readback catches up
            # (CommandReconciler handles true cloud packet loss after >=60s)
            if same_as_last_sent and since_cmd < 60:
                throttled = True
                cooldown = max(0, 60 - since_cmd)
                should_send = False
            # 2) Within ±2.0°C (or ±1.0°C when persistent deficit relaxes throttle) -> no adjustment
            elif not mode_switch and effective_delta < min_effective_delta:
                throttled = True
                cooldown = 0
                should_send = False
            # 3A) Vaillant S.00 (pure idle / no heating demand): no anti-short-cycling delay
            elif is_hw_idle_no_demand:
                if mode_switch or (effective_delta >= min_effective_delta and since_cmd >= 60):
                    should_send = True
                else:
                    throttled = True
                    cooldown = max(0, 60 - since_cmd)
                    should_send = False
            # 3B) Vaillant S.07 (pump overrun) / S.08 (d.02 anti-short-cycling lockout)
            elif is_hw_anti_cycle:
                if self._in_deadband_hold or is_downward:
                    should_send = True
                elif boiler_burn_status_code == 7:
                    throttled = True
                    cooldown = post_burn_lock_sec
                    lock_remaining = cooldown
                    should_send = False
                    reason = "威能熄火水泵后循环（S.07），暂缓上调水温以防打断防短循环"
                elif since_burn_end is not None and since_burn_end < post_burn_lock_sec:
                    throttled = True
                    cooldown = post_burn_lock_sec - since_burn_end
                    lock_remaining = cooldown
                    should_send = False
                    reason = f"威能防短循环期间（S.08，剩 {max(1, (cooldown + 59) // 60)} 分钟），暂缓上调水温以防打破停机间隔"
                elif since_burn_end is None and since_cmd < post_burn_lock_sec:
                    throttled = True
                    cooldown = post_burn_lock_sec - since_cmd
                    lock_remaining = cooldown
                    should_send = False
                    reason = f"威能防短循环期间（S.08，剩 {max(1, (cooldown + 59) // 60)} 分钟），暂缓上调水温以防打破停机间隔"
                else:
                    should_send = True
            # 3C) No hardware burn_status_code (Demo / other gateways): fallback quiet window
            elif boiler_burn_status_code is None:
                if (
                    is_upward
                    and not mode_switch
                    and since_burn_end is not None
                    and since_burn_end < post_burn_lock_sec
                    and effective_delta < 4.0
                ):
                    throttled = True
                    cooldown = post_burn_lock_sec - since_burn_end
                    lock_remaining = cooldown
                    should_send = False
                    reason = f"防短循环冷却期（剩 {max(1, (cooldown + 59) // 60)} 分钟），暂缓上调水温以防打破停机间隔"
                elif mode_switch or (effective_delta >= min_effective_delta and since_cmd >= params.command_min_interval_sec):
                    should_send = True
                else:
                    throttled = True
                    cooldown = max(0, params.command_min_interval_sec - since_cmd)
                    should_send = False
            # 3D) Other non-burning transitional states (e.g. S.02 / S.05)
            else:
                if mode_switch or (effective_delta >= min_effective_delta and since_cmd >= params.command_min_interval_sec):
                    should_send = True
                else:
                    throttled = True
                    cooldown = max(0, params.command_min_interval_sec - since_cmd)
                    should_send = False

            if (
                should_send
                and deficit_relaxed
                and not mode_switch
                and effective_delta < 2.0
                and reason == "双闭环预测稳态运行中"
            ):
                reason = f"室温持续偏低满 {deficit_duration_min} 分钟，已放宽节流微调水温至 {new_val:.1f}°C"

        is_waking_from_standby = (
            (self._last_command_deadband is True and not self._in_deadband_hold)
            or (
                breakdown.active_driver_mode == "flow_temp"
                and ref_val <= params.standby_flow_temp + 0.5
                and new_val > params.standby_flow_temp + 0.5
            )
        )
        if (
            not self._in_deadband_hold
            and not is_waking_from_standby
            and sensor_lag_guard
            and should_send
            and new_val > ref_val + 0.01
        ):
            throttled = True
            should_send = False
            reason = (
                f"主力温度传感器已 {int(round(sensor_lag_minutes))} 分钟未刷新且近期已供热，"
                "暂缓上调水温防过冲"
            )

        post_dhw_rem_sec = 0
        if self.is_post_dhw_recovery(now) and self._post_dhw_recovery_until is not None:
            post_dhw_rem_sec = max(0, int((self._post_dhw_recovery_until - now).total_seconds()))

        if (
            open_loop_failsafe
            and want_heat
            and not ch_burning
            and not dhw_active
            and reason == "双闭环预测稳态运行中"
        ):
            reason = f"主力室温传感器异常，已切换室外气候补偿保底供暖（{float(final_command.get('value', 0.0)):.1f}°C）"
        elif (
            want_heat
            and not ch_burning
            and not dhw_active
            and post_dhw_rem_sec > 0
            and reason == "双闭环预测稳态运行中"
        ):
            reason = f"生活热水刚结束，柔和恢复采暖（防余热冲高，剩 {max(1, (post_dhw_rem_sec + 59) // 60)} 分钟）"

        status = GuardStatus(
            state=guard_state,  # type: ignore[arg-type]
            burning=ch_burning,
            lock_remaining_sec=lock_remaining,
            cycles_last_hour=cycles_last_hour,
            cycle_count_source=cycle_count_source,  # type: ignore[arg-type]
            command_throttled=throttled,
            command_cooldown_sec=cooldown,
            post_dhw_recovery_remaining_sec=post_dhw_rem_sec,
            deficit_relaxed=deficit_relaxed,
            deficit_duration_min=deficit_duration_min,
            sensor_lag_guard_active=sensor_lag_guard,
            sensor_lag_minutes=max(0, int(round(sensor_lag_minutes))),
            soft_maintain_active=soft_maintain_active,
            soft_maintain_flow_temp=soft_maintain_flow_temp,
            trv_choking_alert=trv_alert,
            trv_alert_message=trv_msg,
            reason=reason,
        )
        return status, should_send, final_command

    def mark_command_sent(self, now: datetime, value: float) -> None:
        self._last_command_at = now
        self._last_command_value = value
        self._last_command_deadband = self._in_deadband_hold
        self._last_command_soft_maintain = self._in_soft_maintain
