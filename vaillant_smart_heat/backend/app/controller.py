"""Dual-loop indoor/outdoor predictive heating controller for Vaillant boilers."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from .models import (
    BoilerStatus,
    ControllerBreakdown,
    ControllerParams,
    EntityBinding,
    ResolvedDriverMode,
)


def is_flow_temp_climate_attrs(climate_attrs: Optional[Dict[str, Any]]) -> bool:
    """Return True when a climate entity directly sets boiler flow water temperature (e.g. 30..75°C)."""
    if not climate_attrs:
        return False
    try:
        max_t = float(climate_attrs.get("max_temp"))
    except (TypeError, ValueError):
        return False
    try:
        min_t = float(climate_attrs.get("min_temp")) if climate_attrs.get("min_temp") is not None else 20.0
    except (TypeError, ValueError):
        min_t = 20.0
    return max_t >= 55.0 and min_t >= 20.0


class DualLoopController:
    """Outdoor climate feedforward + weighted indoor PID + thermal slope damping."""

    MAX_I_TERM_C: float = 11.5
    MIN_I_TERM_C: float = -9.5

    def __init__(self) -> None:
        self._integral: float = 0.0

    def reset_integral(self) -> None:
        self._integral = 0.0

    def export_integral(self) -> float:
        """Return bounded PID integral state for warm-restart checkpointing."""
        return round(float(self._integral), 6)

    def restore_integral(self, value: float) -> None:
        """Restore bounded PID integral state across add-on restarts."""
        self._integral = max(-3.5, min(4.2, float(value)))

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

    def compute(
        self,
        weighted_temp: Optional[float],
        target_temp: float,
        indoor_slope_c_per_h: float,
        outdoor_temp: Optional[float],
        forecast_temp_2h: Optional[float],
        params: ControllerParams,
        entities: EntityBinding,
        boiler: BoilerStatus,
        climate_attrs: Optional[Dict[str, Any]] = None,
        dt_seconds: float = 30.0,
        allow_integral: bool = True,
        schedule_phase: str = "steady",
        post_dhw_recovery: bool = False,
        open_loop_failsafe: bool = False,
        failsafe_max_flow_temp: float = 55.0,
        pulse_boost_c: float = 0.0,
        fan_assisting: bool = False,
        flow_offset_c: float = 0.0,
        soft_maintain_active: bool = False,
    ) -> Tuple[ControllerBreakdown, Dict[str, Any]]:
        """Compute desired flow temperature and driver-specific HA service payload."""
        t_out = outdoor_temp if outdoor_temp is not None else 5.0
        t_fc = forecast_temp_2h if forecast_temp_2h is not None else t_out
        w_f = params.forecast_weight
        t_out_eff = (1.0 - w_f) * t_out + w_f * t_fc

        # Outdoor feedforward baseline calibrated for radiator systems
        feedforward = params.curve_intercept + params.curve_slope * max(0.0, target_temp - t_out_eff) * 1.45

        t_in = weighted_temp if weighted_temp is not None else (boiler.climate_current_temp or target_temp)
        error = target_temp - t_in
        is_coasting = schedule_phase in ("early_coast", "ramp_down")

        if open_loop_failsafe:
            # Open-loop weather compensation fail-safe: zero indoor PID terms, bounded conservative curve
            p_term = 0.0
            i_term = 0.0
            d_term = 0.0
            safe_cap = max(params.min_flow_temp, min(params.max_flow_temp, float(failsafe_max_flow_temp)))
            desired_flow = max(params.min_flow_temp, min(safe_cap, feedforward - 1.5))
        else:
            # Large-deficit radiator boost: accelerate warm-up when room is far below target (>0.6°C)
            boost_term = (
                min(14.0, (error - 0.6) * 7.5)
                if (error > 0.6 and not is_coasting and not post_dhw_recovery)
                else 0.0
            )
            raw_offset = float(flow_offset_c)
            if raw_offset != 0.0:
                if is_coasting or post_dhw_recovery:
                    offset_term = min(0.0, raw_offset)
                else:
                    offset_term = raw_offset
            else:
                offset_term = (
                    max(0.0, float(pulse_boost_c))
                    if (not is_coasting and not post_dhw_recovery)
                    else 0.0
                )
            p_term = params.kp * error + boost_term
            # Ignore apparent negative slope during bedtime weight transitions or post-DHW recovery
            eff_slope = max(0.0, indoor_slope_c_per_h) if (is_coasting or post_dhw_recovery) else indoor_slope_c_per_h
            # Derivative damping opposes rapid temperature rise when approaching target;
            # attenuate positive-slope braking during large-deficit warm-up so boiler won't cut out early
            if eff_slope > 0.0 and error > 0.5:
                d_scale = max(0.2, 1.0 - ((error - 0.5) / 0.7) * 0.8)
            else:
                d_scale = 1.0
            # Beta fan synergy: steeper forced-convection slope while still below target must not brake early
            if eff_slope > 0.0 and error >= 0.08 and (fan_assisting or offset_term > 0.0):
                d_scale = max(0.2, d_scale * 0.5)
            d_term = params.kd * eff_slope * d_scale
            if d_term < 0.0:
                # Natural cooling (e.g. standby / dead-band coast) must not "charge up" the next ignition:
                # cap the reverse-D flow boost so the re-start water temperature stays near feedforward.
                # Cap grows only when the room is genuinely below target (error > 0.5°C) and fades to zero
                # when the room is still at/above target.
                gate = max(0.0, min(1.0, (error + 0.1) / 0.4))
                boost_cap = (1.0 + max(0.0, error - 0.5) * 6.0) * gate
                d_term = -min(-d_term, boost_cap)

            # Anti-windup conditional integral update with output-saturation clamping & equilibrium bleed
            dt_h = dt_seconds / 3600.0
            if is_coasting and self._integral > 0.0:
                self._integral = 0.0
            pre_i_term = params.ki * self._integral * 6.0
            pre_raw_flow = feedforward + offset_term + p_term + pre_i_term - d_term
            saturated_high = pre_raw_flow >= params.max_flow_temp - 0.05
            saturated_low = pre_raw_flow <= params.min_flow_temp + 0.05
            if allow_integral:
                if soft_maintain_active:
                    # Daytime warm maintain: freeze positive windup and gently bleed excess integral
                    if self._integral > 0.0:
                        self._integral = max(0.0, self._integral - 0.8 * dt_h)
                elif saturated_high and error > 0.0:
                    # Output already pegged at max_flow_temp: freeze positive integral windup,
                    # but allow any negative integral carryover to unwind back to 0.0
                    if self._integral < 0.0:
                        self._integral = min(0.0, self._integral + error * dt_h)
                elif saturated_low and error < 0.0:
                    # Output already pegged at min_flow_temp: freeze negative integral to prevent windup
                    pass
                elif error > 1.0 and not is_coasting:
                    # Freeze integral accumulation during large-deficit cold start (handled by boost_term >= 3°C)
                    pass
                elif error > 0.6 and not is_coasting:
                    # Attenuated integral accumulation for moderate deficits (0.6..1.0°C) where boost_term is still small
                    self._integral += 0.5 * error * dt_h
                elif self._integral > 0.0 and error <= 0.0 and indoor_slope_c_per_h > 0.05 and not is_coasting:
                    # Room reached target and is still warming: smoothly bleed excess integral
                    bleed = min(self._integral, (0.6 + indoor_slope_c_per_h * 1.5) * dt_h)
                    self._integral -= bleed
                else:
                    self._integral += error * dt_h

            if params.ki > 0.0:
                max_int = min(4.2, self.MAX_I_TERM_C / (params.ki * 6.0))
                min_int = max(-3.5, self.MIN_I_TERM_C / (params.ki * 6.0))
            else:
                max_int, min_int = 4.2, -3.5
            self._integral = max(min_int, min(max_int, self._integral))

            i_term = params.ki * self._integral * 6.0
            raw_flow = feedforward + offset_term + p_term + i_term - d_term
            desired_flow = max(params.min_flow_temp, min(params.max_flow_temp, raw_flow))
            if schedule_phase == "preheat" and error >= 0.30:
                taper = min(1.0, (error - 0.30) / 0.20)
                low_floor = max(params.min_flow_temp, min(params.max_flow_temp, max(params.min_flow_temp + 2.0, 46.0)))
                high_floor = max(params.min_flow_temp, min(params.max_flow_temp, max(params.min_flow_temp + 6.0, 50.0)))
                preheat_floor = low_floor + taper * (high_floor - low_floor)
                desired_flow = max(desired_flow, preheat_floor)
            elif not is_coasting and error >= 0.45:
                taper = min(1.0, (error - 0.45) / 0.25)
                low_floor = max(params.min_flow_temp, min(params.max_flow_temp, max(params.min_flow_temp + 2.0, 46.0)))
                high_floor = max(params.min_flow_temp, min(params.max_flow_temp, max(params.min_flow_temp + 4.5, 48.5)))
                steady_floor = low_floor + taper * (high_floor - low_floor)
                desired_flow = max(desired_flow, steady_floor)

            if post_dhw_recovery:
                if schedule_phase != "preheat" and error <= 0.6:
                    recovery_cap = max(params.min_flow_temp, feedforward - 2.0)
                else:
                    recovery_cap = max(params.min_flow_temp, feedforward + 1.0)
                desired_flow = max(params.min_flow_temp, min(params.max_flow_temp, min(desired_flow, recovery_cap)))

        # Thermodynamic 30-minute forward prediction combining measured slope + RC expectation
        if error > -params.hysteresis_c:
            eff_flow = boiler.flow_temp if (boiler.burning and boiler.flow_temp) else desired_flow
            raw_thermal_slope = 0.042 * max(0.0, eff_flow - t_in) - 0.028 * max(0.0, t_in - t_out_eff)
            if not boiler.burning:
                raw_thermal_slope *= 0.7
            raw_thermal_slope = max(-1.5, min(params.estimated_warmup_rate_c_per_h * 1.3, raw_thermal_slope))
        else:
            raw_thermal_slope = -0.028 * max(0.0, t_in - t_out_eff)

        if abs(indoor_slope_c_per_h) >= 0.05:
            pred_slope = 0.55 * indoor_slope_c_per_h + 0.45 * raw_thermal_slope
        else:
            pred_slope = raw_thermal_slope

        trend_30m = round(t_in + pred_slope * 0.5, 2)
        if error > -params.hysteresis_c and t_in < target_temp:
            trend_30m = min(round(target_temp + 0.4, 2), trend_30m)

        driver_mode = self.resolve_driver_mode(entities, climate_attrs)
        service_domain = "climate"
        service_name = "set_temperature"
        target_entity = entities.climate_entity
        cmd_value = target_temp
        cmd_unit = "°C"
        payload: Dict[str, Any] = {}

        if driver_mode == "flow_temp" and entities.flow_temp_number:
            service_domain = "number"
            service_name = "set_value"
            target_entity = entities.flow_temp_number
            cmd_value = round(desired_flow * 2.0) / 2.0
            cmd_unit = "°C 出水"
            payload = {"entity_id": target_entity, "value": cmd_value}

        elif driver_mode == "flow_temp" and entities.climate_entity:
            # Vaillant Plus / familyCONNECT exposes boiler flow temperature via climate.set_temperature
            min_t = float((climate_attrs or {}).get("min_temp", 30.0))
            max_t = float((climate_attrs or {}).get("max_temp", 75.0))
            step = float((climate_attrs or {}).get("target_temp_step", 0.5) or 0.5)
            clamped = max(min_t, min(max_t, desired_flow))
            cmd_value = round(round(clamped / step) * step, 1)
            service_domain = "climate"
            service_name = "set_temperature"
            target_entity = entities.climate_entity
            cmd_unit = "°C 采暖出水"
            payload = {"entity_id": target_entity, "temperature": cmd_value}

        elif driver_mode == "heating_curve" and entities.heating_curve_number:
            # Map desired flow adjustment into heating curve slope adjustment (bounded 0.4..2.8)
            base_flow = max(1.0, feedforward)
            ratio = desired_flow / base_flow
            curve_val = max(0.4, min(2.8, round(params.curve_slope * ratio, 2)))
            service_domain = "number"
            service_name = "set_value"
            target_entity = entities.heating_curve_number
            cmd_value = curve_val
            cmd_unit = "曲线斜率"
            payload = {"entity_id": target_entity, "value": cmd_value}

        else:
            # Mode C: Virtual setpoint offset relative to Vaillant's own panel sensor
            driver_mode = "setpoint_offset"
            panel_temp = boiler.climate_current_temp if boiler.climate_current_temp is not None else t_in
            flow_span = max(1.0, params.max_flow_temp - params.min_flow_temp)
            heat_demand_bias = ((desired_flow - feedforward) / flow_span) * 3.0
            raw_setpoint = panel_temp + error + heat_demand_bias
            min_t = float((climate_attrs or {}).get("min_temp", 12.0))
            max_t = float((climate_attrs or {}).get("max_temp", 30.0))
            cmd_value = round(max(min_t, min(max_t, raw_setpoint)) * 2.0) / 2.0
            cmd_unit = "°C 虚拟设定"
            service_domain = "climate"
            service_name = "set_temperature"
            target_entity = entities.climate_entity
            payload = {"entity_id": target_entity, "temperature": cmd_value}

        breakdown = ControllerBreakdown(
            active_driver_mode=driver_mode,
            feedforward_flow_temp=round(feedforward, 1),
            p_term=round(p_term, 2),
            i_term=round(i_term, 2),
            d_term=round(d_term, 2),
            desired_flow_temp=round(desired_flow, 1),
            recommended_command_value=round(cmd_value, 2),
            recommended_command_unit=cmd_unit,
            recommended_service=f"{service_domain}.{service_name}",
            recommended_entity=target_entity,
            trend_prediction_30m=trend_30m,
            effective_outdoor_temp=round(t_out_eff, 1),
        )
        command_spec = {
            "domain": service_domain,
            "service": service_name,
            "entity_id": target_entity,
            "payload": payload,
            "value": cmd_value,
        }
        return breakdown, command_spec
