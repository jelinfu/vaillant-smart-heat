"""Dual physics boiler strategies, preset profile resolver, and Mode A/B/C actuator driver."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
import math

from .models import (
    BoilerStatus,
    EntityBinding,
    HeatingSystemProfile,
    ResolvedControlProfile,
    ResolvedDriverMode,
    SchedulePhase,
    StrategyBreakdown,
    ThermalState,
)
from .numerics import safe_float


def is_flow_temp_climate_attrs(climate_attrs: Optional[Dict[str, Any]]) -> bool:
    """Return True when a climate entity directly sets boiler flow water temperature (e.g. 30..75°C)."""
    if not climate_attrs:
        return False
    max_t = safe_float(climate_attrs.get("max_temp"))
    if max_t is None:
        return False
    min_t = safe_float(climate_attrs.get("min_temp"), 20.0)
    assert min_t is not None
    return max_t >= 55.0 and min_t >= 20.0


def resolve_control_profile(profile: HeatingSystemProfile) -> ResolvedControlProfile:
    """Resolve intent-driven boiler_type + comfort_preset + explicit expert_overrides.

    Zero hidden caps: any field explicitly provided in expert_overrides wins verbatim.
    """
    if profile.boiler_type == "standard_radiator":
        base: Dict[str, Any] = {
            "max_flow_temp": 70.0,
            "min_active_flow_temp": 64.0,
            "standby_flow_temp": 30.0,
            "forecast_weight": 0.15,
            "command_min_interval_sec": 300,
            "fan_on_flow_temp": 46.0,
            "fan_off_flow_temp": 38.0,
            "fan_low_flow_confirm_sec": 150,
        }
        preset_map = {
            "eco_gentle": {
                "upper_deadband_c": 0.10,
                "wake_margin_c": 0.12,
                "kp": 3.0,
                "ki": 0.70,
                "kd": 3.0,
            },
            "balanced": {
                "upper_deadband_c": 0.12,
                "wake_margin_c": 0.10,
                "kp": 3.4,
                "ki": 0.85,
                "kd": 2.8,
            },
            "fast_penetrate": {
                "upper_deadband_c": 0.15,
                "wake_margin_c": 0.08,
                "kp": 4.0,
                "ki": 1.05,
                "kd": 2.4,
                "min_active_flow_temp": 66.0,
            },
        }
    else:
        base = {
            "max_flow_temp": 58.0,
            "min_active_flow_temp": 38.0,
            "standby_flow_temp": 30.0,
            "forecast_weight": 0.25,
            "command_min_interval_sec": 240,
            "fan_on_flow_temp": 40.0,
            "fan_off_flow_temp": 35.0,
            "fan_low_flow_confirm_sec": 120,
        }
        preset_map = {
            "eco_gentle": {
                "upper_deadband_c": 0.15,
                "wake_margin_c": 0.12,
                "kp": 2.6,
                "ki": 0.45,
                "kd": 2.5,
            },
            "balanced": {
                "upper_deadband_c": 0.18,
                "wake_margin_c": 0.10,
                "kp": 3.0,
                "ki": 0.60,
                "kd": 2.2,
            },
            "fast_penetrate": {
                "upper_deadband_c": 0.20,
                "wake_margin_c": 0.08,
                "kp": 3.5,
                "ki": 0.75,
                "kd": 2.0,
            },
        }

    base.update(preset_map[profile.comfort_preset])
    shared_defaults: Dict[str, Any] = {
        "open_window_drop_c": 1.5,
        "open_window_window_min": 10,
        "max_step_jump_c": 1.5,
        "trv_rise_rate_alert_c_per_min": 2.5,
        "sensor_stale_minutes": 120,
        "dhw_recovery_min_duration_min": 6,
        "dhw_recovery_session_gap_min": 15,
        "dhw_recovery_window_min": 30,
        "deficit_relax_c": 0.3,
        "deficit_relax_minutes": 30,
        "state_restore_window_minutes": 120,
    }
    base.update(shared_defaults)

    overridden: List[str] = []
    ov = profile.expert_overrides
    for field_name in type(ov).model_fields.keys():
        val = getattr(ov, field_name)
        if val is not None:
            base[field_name] = val
            overridden.append(field_name)

    if base["min_active_flow_temp"] > base["max_flow_temp"]:
        base["min_active_flow_temp"] = base["max_flow_temp"]
    if base["fan_off_flow_temp"] >= base["fan_on_flow_temp"]:
        base["fan_off_flow_temp"] = max(30.0, base["fan_on_flow_temp"] - 2.0)

    return ResolvedControlProfile(
        boiler_type=profile.boiler_type,
        comfort_preset=profile.comfort_preset,
        curve_slope=profile.curve_slope,
        curve_intercept=profile.curve_intercept,
        estimated_warmup_rate_c_per_h=profile.estimated_warmup_rate_c_per_h,
        gas_calibration_factor=profile.gas_calibration_factor,
        dhw_gas_calibration_factor=profile.dhw_gas_calibration_factor,
        retention_days=profile.retention_days,
        overridden_fields=overridden,
        **base,
    )


class ActuatorDriver:
    """Translates desired flow water temperature into Mode A/B/C Home Assistant service payloads."""

    @staticmethod
    def resolve_driver_mode(
        entities: EntityBinding,
        climate_attrs: Optional[Dict[str, Any]] = None,
    ) -> ResolvedDriverMode:
        if entities.driver_mode != "auto":
            return entities.driver_mode
        if entities.flow_temp_number:
            return "flow_temp"
        if entities.climate_entity and is_flow_temp_climate_attrs(climate_attrs):
            return "flow_temp"
        if entities.heating_curve_number and entities.climate_entity:
            return "heating_curve"
        return "setpoint_offset"

    @staticmethod
    def set_flow_payload(cmd: Dict[str, Any], value: float) -> None:
        cmd["value"] = value
        if cmd.get("domain") == "climate":
            cmd["payload"] = {"entity_id": cmd["entity_id"], "temperature": value}
        else:
            cmd["payload"] = {"entity_id": cmd["entity_id"], "value": value}

    @classmethod
    def build_command(
        cls,
        *,
        entities: EntityBinding,
        boiler: BoilerStatus,
        resolved: ResolvedControlProfile,
        desired_flow: float,
        feedforward: float,
        t_in: float,
        error: float,
        climate_attrs: Optional[Dict[str, Any]] = None,
    ) -> Tuple[ResolvedDriverMode, float, str, str, Optional[str], Dict[str, Any]]:
        driver_mode = cls.resolve_driver_mode(entities, climate_attrs)
        if driver_mode == "flow_temp" and entities.flow_temp_number:
            cmd_val = round(desired_flow * 2.0) / 2.0
            payload = {"entity_id": entities.flow_temp_number, "value": cmd_val}
            return (
                "flow_temp",
                cmd_val,
                "°C 出水",
                "number.set_value",
                entities.flow_temp_number,
                {"domain": "number", "service": "set_value", "entity_id": entities.flow_temp_number, "payload": payload, "value": cmd_val},
            )
        if driver_mode == "flow_temp" and entities.climate_entity:
            min_t = safe_float((climate_attrs or {}).get("min_temp"), 30.0)
            max_t = safe_float((climate_attrs or {}).get("max_temp"), 75.0)
            step = safe_float((climate_attrs or {}).get("target_temp_step"), 0.5)
            assert min_t is not None and max_t is not None and step is not None
            if step <= 0.0:
                step = 0.5
            clamped = max(min_t, min(max_t, desired_flow))
            cmd_val = round(round(clamped / step) * step, 1)
            payload = {"entity_id": entities.climate_entity, "temperature": cmd_val}
            return (
                "flow_temp",
                cmd_val,
                "°C 采暖出水",
                "climate.set_temperature",
                entities.climate_entity,
                {"domain": "climate", "service": "set_temperature", "entity_id": entities.climate_entity, "payload": payload, "value": cmd_val},
            )
        if driver_mode == "heating_curve" and entities.heating_curve_number:
            ratio = desired_flow / max(1.0, feedforward)
            curve_val = max(0.4, min(2.8, round(resolved.curve_slope * ratio, 2)))
            payload = {"entity_id": entities.heating_curve_number, "value": curve_val}
            return (
                "heating_curve",
                curve_val,
                "曲线斜率",
                "number.set_value",
                entities.heating_curve_number,
                {"domain": "number", "service": "set_value", "entity_id": entities.heating_curve_number, "payload": payload, "value": curve_val},
            )

        # Mode C: virtual setpoint offset relative to panel sensor
        panel_cand = safe_float(boiler.climate_current_temp)
        panel_temp = panel_cand if panel_cand is not None else t_in
        flow_span = max(1.0, resolved.max_flow_temp - resolved.standby_flow_temp)
        bias = ((desired_flow - feedforward) / flow_span) * 3.0
        min_t = safe_float((climate_attrs or {}).get("min_temp"), 12.0)
        max_t = safe_float((climate_attrs or {}).get("max_temp"), 30.0)
        assert min_t is not None and max_t is not None
        cmd_val = round(max(min_t, min(max_t, panel_temp + error + bias)) * 2.0) / 2.0
        payload = {"entity_id": entities.climate_entity, "temperature": cmd_val}
        return (
            "setpoint_offset",
            cmd_val,
            "°C 虚拟设定",
            "climate.set_temperature",
            entities.climate_entity,
            {"domain": "climate", "service": "set_temperature", "entity_id": entities.climate_entity, "payload": payload, "value": cmd_val},
        )


class BaseBoilerStrategy:
    """Shared physics feedforward, conditional PID integral, and RC trend prediction."""

    MAX_I_TERM_C: float = 11.5
    MIN_I_TERM_C: float = -9.5

    def __init__(self) -> None:
        self._integral: float = 0.0

    def reset_integral(self) -> None:
        self._integral = 0.0

    def export_integral(self) -> float:
        if not math.isfinite(self._integral):
            self._integral = 0.0
        return round(float(self._integral), 6)

    def restore_integral(self, value: float) -> None:
        parsed = safe_float(value, 0.0)
        assert parsed is not None
        self._integral = max(-3.5, min(4.2, parsed))

    def decay_positive_integral(self, factor: float = 0.4) -> None:
        if not math.isfinite(self._integral):
            self._integral = 0.0
            return
        parsed_factor = safe_float(factor, 0.4)
        assert parsed_factor is not None
        if self._integral > 0.0:
            self._integral *= max(0.0, min(1.0, parsed_factor))

    def clear_positive_integral(self) -> None:
        if self._integral > 0.0:
            self._integral = 0.0

    def clear_negative_integral(self) -> None:
        if self._integral < 0.0:
            self._integral = 0.0

    def _clamp_active_flow(
        self,
        raw_flow: float,
        resolved: ResolvedControlProfile,
        floor_override: Optional[float] = None,
    ) -> float:
        floor_t = (
            min(resolved.max_flow_temp, float(floor_override))
            if floor_override is not None
            else min(resolved.min_active_flow_temp, resolved.max_flow_temp)
        )
        return max(floor_t, min(resolved.max_flow_temp, raw_flow))

    def _compute_control_base(
        self,
        feedforward: float,
        resolved: ResolvedControlProfile,
        floor_override: Optional[float] = None,
    ) -> float:
        return feedforward

    def _compute_feedforward(
        self,
        target_temp: float,
        t_out_eff: float,
        resolved: ResolvedControlProfile,
    ) -> float:
        return resolved.curve_intercept + resolved.curve_slope * max(0.0, target_temp - t_out_eff) * 1.45

    def compute(
        self,
        *,
        thermal_state: ThermalState,
        weighted_temp: Optional[float],
        target_temp: float,
        indoor_slope_c_per_h: float,
        outdoor_temp: Optional[float],
        forecast_temp_2h: Optional[float],
        resolved: ResolvedControlProfile,
        entities: EntityBinding,
        boiler: BoilerStatus,
        climate_attrs: Optional[Dict[str, Any]] = None,
        dt_seconds: float = 30.0,
        allow_integral: bool = True,
        schedule_phase: SchedulePhase = "steady",
        arrival_boost_delta_c: float = 0.0,
        failsafe_max_flow_temp: float = 55.0,
        min_active_floor_override: Optional[float] = None,
        stall_escalation_bias_c: float = 0.0,
    ) -> Tuple[StrategyBreakdown, Dict[str, Any]]:
        if not math.isfinite(self._integral):
            self._integral = 0.0

        safe_target = safe_float(target_temp, 20.5)
        assert safe_target is not None
        target_temp = safe_target
        weighted_temp = safe_float(weighted_temp)
        safe_slope = safe_float(indoor_slope_c_per_h, 0.0)
        assert safe_slope is not None
        indoor_slope_c_per_h = safe_slope
        safe_dt = safe_float(dt_seconds, 30.0)
        assert safe_dt is not None
        dt_seconds = max(0.0, safe_dt)
        safe_boost = safe_float(arrival_boost_delta_c, 0.0)
        assert safe_boost is not None
        arrival_boost_delta_c = max(0.0, safe_boost)
        safe_fs_max = safe_float(failsafe_max_flow_temp, 55.0)
        assert safe_fs_max is not None
        failsafe_max_flow_temp = safe_fs_max
        min_active_floor_override = safe_float(min_active_floor_override)
        safe_esc = safe_float(stall_escalation_bias_c, 0.0)
        assert safe_esc is not None
        stall_escalation_bias_c = max(0.0, safe_esc)

        t_out_opt = safe_float(outdoor_temp)
        t_out = t_out_opt if t_out_opt is not None else 5.0
        t_fc_opt = safe_float(forecast_temp_2h)
        t_fc = t_fc_opt if t_fc_opt is not None else t_out
        w_f = resolved.forecast_weight
        t_out_eff = (1.0 - w_f) * t_out + w_f * t_fc
        feedforward = self._compute_feedforward(target_temp, t_out_eff, resolved)
        eff_min_floor = (
            min(resolved.max_flow_temp, min_active_floor_override)
            if min_active_floor_override is not None
            else min(resolved.min_active_flow_temp, resolved.max_flow_temp)
        )
        control_base = self._compute_control_base(feedforward, resolved, floor_override=eff_min_floor)
        panel_t = safe_float(boiler.climate_current_temp)
        t_in = weighted_temp if weighted_temp is not None else (panel_t if panel_t is not None else target_temp)
        error = target_temp - t_in
        is_coasting = schedule_phase in ("early_coast", "ramp_down")

        if thermal_state == "open_loop_failsafe":
            p_term = 0.0
            i_term = 0.0
            d_term = 0.0
            safe_lo = min(resolved.min_active_flow_temp, 44.0)
            safe_hi = max(safe_lo, min(resolved.max_flow_temp, float(failsafe_max_flow_temp)))
            desired_flow = max(safe_lo, min(safe_hi, feedforward - 1.5))
        elif thermal_state == "standby_coast":
            p_term = 0.0
            i_term = round(resolved.ki * self._integral * 6.0, 2)
            d_term = 0.0
            desired_flow = resolved.standby_flow_temp
        else:
            is_dhw_recover = thermal_state == "dhw_recover"
            is_preheat = thermal_state == "preheat_boost" or schedule_phase == "preheat"
            boost_term = (
                min(14.0, (error - 0.6) * 7.5)
                if (error > 0.6 and not is_coasting and not is_dhw_recover)
                else 0.0
            )
            if is_preheat and not is_dhw_recover and not is_coasting:
                boost_term += max(0.0, float(arrival_boost_delta_c))
            p_term = resolved.kp * error + boost_term

            eff_slope = max(0.0, indoor_slope_c_per_h) if (is_coasting or is_dhw_recover) else indoor_slope_c_per_h
            d_scale = max(0.2, 1.0 - ((error - 0.5) / 0.7) * 0.8) if (eff_slope > 0.0 and error > 0.5) else 1.0
            d_term = resolved.kd * eff_slope * d_scale
            if d_term < 0.0:
                gate = max(0.0, min(1.0, (error + 0.1) / 0.4))
                boost_cap = (1.0 + max(0.0, error - 0.5) * 6.0) * gate
                d_term = -min(-d_term, boost_cap)

            dt_h = dt_seconds / 3600.0
            if is_coasting and self._integral > 0.0:
                self._integral = 0.0

            esc_bias = max(0.0, float(stall_escalation_bias_c)) if (not is_dhw_recover and not is_coasting) else 0.0
            pre_i = resolved.ki * self._integral * 6.0
            pre_raw = control_base + p_term + pre_i - d_term + esc_bias
            sat_high = pre_raw >= resolved.max_flow_temp - 0.05
            sat_low = pre_raw <= eff_min_floor + 0.05

            if allow_integral and not is_dhw_recover:
                if sat_high and error > 0.0:
                    if self._integral < 0.0:
                        self._integral = min(0.0, self._integral + error * dt_h)
                elif sat_low and error < 0.0:
                    if self._integral > 0.0:
                        self._integral = max(0.0, self._integral + error * dt_h)
                elif error > 1.0 and not is_coasting:
                    if self._integral < 0.0:
                        self._integral = min(0.0, self._integral + error * dt_h)
                elif error > 0.6 and not is_coasting:
                    self._integral += 0.5 * error * dt_h
                elif self._integral > 0.0 and error <= 0.0 and indoor_slope_c_per_h > 0.05 and not is_coasting:
                    bleed = min(self._integral, (0.6 + indoor_slope_c_per_h * 1.5) * dt_h)
                    self._integral -= bleed
                else:
                    self._integral += error * dt_h

            if resolved.ki > 0.0:
                max_int = min(4.2, self.MAX_I_TERM_C / (resolved.ki * 6.0))
                min_int = max(-3.5, self.MIN_I_TERM_C / (resolved.ki * 6.0))
            else:
                max_int, min_int = 4.2, -3.5
            self._integral = max(min_int, min(max_int, self._integral))

            i_term = resolved.ki * self._integral * 6.0
            raw_flow = control_base + p_term + i_term - d_term + esc_bias
            desired_flow = self._clamp_active_flow(raw_flow, resolved, floor_override=eff_min_floor)

            if is_dhw_recover:
                cap_raw = (feedforward - 2.0) if (schedule_phase != "preheat" and error <= 0.6) else (feedforward + 1.0)
                rec_cap = self._clamp_active_flow(cap_raw, resolved, floor_override=resolved.min_active_flow_temp)
                desired_flow = min(desired_flow, rec_cap)

        # Thermodynamic 30-min forward prediction
        if thermal_state != "standby_coast":
            boiler_ft = safe_float(boiler.flow_temp)
            eff_flow = boiler_ft if (boiler.burning and boiler_ft is not None) else desired_flow
            raw_thermal_slope = 0.042 * max(0.0, eff_flow - t_in) - 0.028 * max(0.0, t_in - t_out_eff)
            if not boiler.burning:
                raw_thermal_slope *= 0.7
            raw_thermal_slope = max(-1.5, min(resolved.estimated_warmup_rate_c_per_h * 1.3, raw_thermal_slope))
        else:
            raw_thermal_slope = -0.028 * max(0.0, t_in - t_out_eff)

        pred_slope = (0.55 * indoor_slope_c_per_h + 0.45 * raw_thermal_slope) if abs(indoor_slope_c_per_h) >= 0.05 else raw_thermal_slope
        trend_30m = round(t_in + pred_slope * 0.5, 2)
        if thermal_state != "standby_coast" and t_in < target_temp:
            trend_30m = min(round(target_temp + 0.4, 2), trend_30m)

        driver_mode, cmd_val, cmd_unit, svc, target_eid, cmd_spec = ActuatorDriver.build_command(
            entities=entities,
            boiler=boiler,
            resolved=resolved,
            desired_flow=desired_flow,
            feedforward=feedforward,
            t_in=t_in,
            error=error,
            climate_attrs=climate_attrs,
        )
        if thermal_state == "standby_coast" and driver_mode == "setpoint_offset":
            hold_sp = round(max(12.0, t_in - 1.0), 1)
            cmd_val = hold_sp
            cmd_spec["value"] = hold_sp
            cmd_spec["payload"] = {"entity_id": cmd_spec["entity_id"], "temperature": hold_sp}

        breakdown = StrategyBreakdown(
            boiler_type=resolved.boiler_type,
            active_driver_mode=driver_mode,
            feedforward_flow_temp=round(feedforward, 1),
            p_term=round(p_term, 2),
            i_term=round(i_term, 2),
            d_term=round(d_term, 2),
            min_active_floor_temp=round(eff_min_floor, 1),
            desired_flow_temp=round(desired_flow, 1),
            recommended_command_value=round(cmd_val, 2),
            recommended_command_unit=cmd_unit,
            recommended_service=svc,
            recommended_entity=target_eid,
            trend_prediction_30m=trend_30m,
            effective_outdoor_temp=round(t_out_eff, 1),
        )
        return breakdown, cmd_spec


class StandardRadiatorStrategy(BaseBoilerStrategy):
    """High-penetration pulse strategy for high-min-output non-condensing boilers + radiators.

    Enforces desired active flow >= resolved.min_active_flow_temp (default 64°C) to permanently
    eliminate the <64°C warm-water short-cycling trap; mild-weather modulation uses 30°C standby duty cycle.
    """

    def _compute_control_base(
        self,
        feedforward: float,
        resolved: ResolvedControlProfile,
        floor_override: Optional[float] = None,
    ) -> float:
        floor_t = (
            min(resolved.max_flow_temp, float(floor_override))
            if floor_override is not None
            else min(resolved.min_active_flow_temp, resolved.max_flow_temp)
        )
        # Anchor PID baseline to the active floor while preserving raw feedforward for telemetry/learning
        return max(floor_t, feedforward)

    def _clamp_active_flow(
        self,
        raw_flow: float,
        resolved: ResolvedControlProfile,
        floor_override: Optional[float] = None,
    ) -> float:
        floor_t = (
            min(resolved.max_flow_temp, float(floor_override))
            if floor_override is not None
            else min(resolved.min_active_flow_temp, resolved.max_flow_temp)
        )
        return max(floor_t, min(resolved.max_flow_temp, raw_flow))


class CondensingModulatingStrategy(BaseBoilerStrategy):
    """Low-temperature continuous modulation strategy for wide-turndown condensing boilers."""

    def _compute_feedforward(
        self,
        target_temp: float,
        t_out_eff: float,
        resolved: ResolvedControlProfile,
    ) -> float:
        # Condensing boilers maximize latent heat recovery with lower return water curves
        base_ff = resolved.curve_intercept + resolved.curve_slope * max(0.0, target_temp - t_out_eff) * 1.15 - 6.0
        return max(resolved.min_active_flow_temp, min(resolved.max_flow_temp, base_ff))


def build_boiler_strategy(boiler_type: str) -> BaseBoilerStrategy:
    """Factory returning the isolated physics strategy matching boiler_type."""
    if boiler_type == "condensing_modulating":
        return CondensingModulatingStrategy()
    return StandardRadiatorStrategy()
