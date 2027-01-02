"""Deterministic closed-loop thermal replay sandbox & golden regression engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Optional, Tuple

from .boiler_strategy import resolve_control_profile
from .clock import VirtualClock
from .fan_synergy import MultiRoomFanSynergy
from .models import (
    BoilerStatus,
    EntityBinding,
    HeatingSystemProfile,
    OccupancyMode,
    ReplayMetrics,
    ReplayPoint,
    ReplayReport,
    RoomFanConfig,
    RoomReading,
    RoomSensorConfig,
    SchedulePhase,
)
from .numerics import safe_float
from .thermal_fsm import ThermalFSM


@dataclass
class ReplayStepInput:
    """External boundary condition at one 30s simulation tick."""

    ts: datetime
    outdoor_temp: float
    forecast_temp_2h: float
    target_temp: float
    schedule_phase: SchedulePhase = "steady"
    occupancy_mode: OccupancyMode = "occupied_comfort"
    dhw_active: bool = False
    sensor_lag_minutes: float = 0.0
    reported_temp_override: Optional[float] = None


def _profile_label(profile: HeatingSystemProfile) -> str:
    bt = "常规炉高穿透" if profile.boiler_type == "standard_radiator" else "冷凝炉连续"
    pm = {"eco_gentle": "温和省气", "balanced": "均衡恒温", "fast_penetrate": "强劲速暖"}[profile.comfort_preset]
    return f"{bt} · {pm}"


def _build_steps_from_telemetry(
    rows: List[Dict[str, Any]],
    step_sec: int = 30,
) -> Tuple[List[ReplayStepInput], float]:
    """Expand 5-minute historical telemetry rows into 30s ReplayStepInput ticks."""
    if not rows:
        return [], 20.4
    valid_t = [t for r in rows if (t := safe_float(r.get("weighted_temp"))) is not None]
    initial_temp = valid_t[0] if valid_t else 20.4
    steps: List[ReplayStepInput] = []
    for idx, r in enumerate(rows):
        raw_ts = str(r.get("ts") or "")
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        out_t_opt = safe_float(r.get("outdoor_temp"))
        out_t = out_t_opt if out_t_opt is not None else 5.0
        fc_t_opt = safe_float(r.get("forecast_temp_2h"))
        fc_t = fc_t_opt if fc_t_opt is not None else out_t
        tgt_t_opt = safe_float(r.get("target_temp"))
        tgt_t = tgt_t_opt if tgt_t_opt is not None else 20.8
        phase_raw = str(r.get("schedule_phase") or "steady")
        s_phase: SchedulePhase = phase_raw if phase_raw in ("steady", "preheat", "ramp_down", "early_coast", "override") else "steady"  # type: ignore[assignment]
        occ_raw = str(r.get("occupancy_mode") or r.get("commute_state") or "occupied_comfort")
        o_mode: OccupancyMode = occ_raw if occ_raw in ("disabled", "occupied_comfort", "away_eco", "partner_home_hold", "commute_preheat", "arrival_boost") else "occupied_comfort"  # type: ignore[assignment]
        dhw = bool(r.get("dhw_active", False))

        sub_ticks = 10
        if idx + 1 < len(rows):
            try:
                dt_next = datetime.fromisoformat(str(rows[idx + 1]["ts"]).replace("Z", "+00:00"))
                if dt_next.tzinfo is None:
                    dt_next = dt_next.replace(tzinfo=timezone.utc)
                span_sec = max(step_sec, min(900.0, (dt_next - dt).total_seconds()))
                sub_ticks = max(1, int(round(span_sec / step_sec)))
            except ValueError:
                sub_ticks = 10

        for k in range(sub_ticks):
            steps.append(
                ReplayStepInput(
                    ts=dt + timedelta(seconds=k * step_sec),
                    outdoor_temp=out_t,
                    forecast_temp_2h=fc_t,
                    target_temp=tgt_t,
                    schedule_phase=s_phase,
                    occupancy_mode=o_mode,
                    dhw_active=dhw,
                )
            )
    return steps, initial_temp


class ThermalReplayEngine:
    """Simulates closed-loop boiler + radiator + room RC physics on VirtualClock."""

    @staticmethod
    def simulate(
        *,
        steps: List[ReplayStepInput],
        profile: HeatingSystemProfile,
        label: Optional[str] = None,
        initial_indoor_temp: float = 20.4,
        heat_gain: float = 0.036,
        loss_u: float = 0.028,
        boiler_min_output_kw: float = 9.0,
        high_output_boiler: bool = True,
        d02_minutes: float = 35.0,
        ble_lag_minutes: float = 0.0,
        fan_room_cfg: Optional[RoomSensorConfig] = None,
        step_sec: int = 30,
        short_cycle_model: bool = False,
        short_cycle_burn_sec: float = 150.0,
        short_cycle_lock_sec: float = 450.0,
        short_cycle_power_kw: float = 23.52,
        short_cycle_rad_scale: float = 0.55,
    ) -> Tuple[ReplayMetrics, List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Run one deterministic closed-loop simulation; returns metrics, series, and fan logs."""
        if not steps:
            empty = ReplayMetrics(
                label=label or _profile_label(profile),
                in_band_pct=0.0,
                min_deficit_c=0.0,
                max_overshoot_c=0.0,
                standby_ratio_pct=0.0,
                cycles_per_hour=0.0,
                sub_64c_burn_minutes=0.0,
                estimated_gas_kwh=0.0,
            )
            return empty, [], []

        resolved = resolve_control_profile(profile)
        fsm = ThermalFSM(boiler_type=resolved.boiler_type)
        fan_mgr = MultiRoomFanSynergy()
        entities = EntityBinding(climate_entity="climate.sim_vaillant_boiler")
        climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
        clock = VirtualClock(steps[0].ts)

        t_in = initial_indoor_temp
        t_reported = initial_indoor_temp
        last_report_ts = steps[0].ts
        gw_setpoint = resolved.max_flow_temp
        flow_temp = initial_indoor_temp + 2.0
        burning = False
        burn_elapsed_sec = 0.0
        s08_until: Optional[datetime] = None
        last_burn_off_at: Optional[datetime] = None
        prev_t_in = initial_indoor_temp
        slope_est = 0.0

        dt_h = step_sec / 3600.0
        in_band_ticks = 0
        standby_ticks = 0
        ignitions = 0
        sub_64c_sec = 0.0
        gas_kwh = 0.0
        min_deficit = 0.0
        max_overshoot = 0.0
        fan_events: List[Dict[str, Any]] = []
        fan_state_map: Dict[str, Dict[str, Any]] = {}
        if fan_room_cfg and fan_room_cfg.fan.fan_entity:
            fan_state_map[fan_room_cfg.fan.fan_entity] = {
                "entity_id": fan_room_cfg.fan.fan_entity,
                "state": "off",
                "attributes": {"percentage": 0, "percentage_step": 25, "supported_features": 1},
            }

        raw_series: List[Dict[str, Any]] = []
        for idx, inp in enumerate(steps):
            clock.set_utc(inp.ts)
            now_utc = clock.now_utc()
            now_local = clock.now_local()

            # Simulate BLE step-reporting lag if requested
            if inp.reported_temp_override is not None:
                t_reported = inp.reported_temp_override
                eff_lag = inp.sensor_lag_minutes
            elif ble_lag_minutes > 0.0:
                if (now_utc - last_report_ts).total_seconds() >= ble_lag_minutes * 60.0 or abs(t_in - t_reported) >= 0.35:
                    t_reported = round(t_in * 10.0) / 10.0
                    last_report_ts = now_utc
                eff_lag = (now_utc - last_report_ts).total_seconds() / 60.0
            else:
                t_reported = t_in
                eff_lag = inp.sensor_lag_minutes

            s08_active = bool(s08_until is not None and now_utc < s08_until)
            boiler_status = BoilerStatus(
                burning=burning and not inp.dhw_active,
                dhw_active=inp.dhw_active,
                s08_lockout=s08_active,
                burn_status_code=4 if (burning and not inp.dhw_active) else (8 if s08_active else 0),
                flow_temp=round(flow_temp, 1),
                return_temp=round(flow_temp - (8.0 if burning else 1.5), 1),
                flow_setpoint=gw_setpoint,
                pump_running=burning or (last_burn_off_at is not None and (now_utc - last_burn_off_at).total_seconds() < 180.0),
                climate_current_temp=round(t_reported, 2),
                climate_target_temp=gw_setpoint,
            )

            res = fsm.evaluate(
                now=now_utc,
                weighted_temp=t_reported,
                target_temp=inp.target_temp,
                indoor_slope_c_per_h=slope_est,
                outdoor_temp=inp.outdoor_temp,
                forecast_temp_2h=inp.forecast_temp_2h,
                resolved=resolved,
                entities=entities,
                boiler=boiler_status,
                climate_attrs=climate_attrs,
                schedule_phase=inp.schedule_phase,
                occupancy_mode=inp.occupancy_mode,
                sensor_lag_minutes=eff_lag,
                dt_seconds=float(step_sec),
            )
            if res.should_send:
                gw_setpoint = float(res.command["value"])
                fsm.mark_command_sent(now_utc, gw_setpoint)

            # Evaluate unidirectional room fan synergy if provided
            fan_active_boost = 1.0
            if fan_room_cfg is not None:
                rd = RoomReading(
                    id=fan_room_cfg.id,
                    name=fan_room_cfg.name,
                    temp_entity=fan_room_cfg.temp_entity,
                    temperature=round(t_reported, 2),
                    raw_weight=1.0,
                    effective_weight=1.0,
                )
                f_statuses, f_cmds = fan_mgr.evaluate_all(
                    rooms_cfg=[fan_room_cfg],
                    room_readings=[rd],
                    target_temp=inp.target_temp,
                    now_utc=now_utc,
                    now_local=now_local,
                    thermal_state=res.status.state,
                    schedule_phase=inp.schedule_phase,
                    occupancy_mode=inp.occupancy_mode,
                    boiler=boiler_status,
                    resolved=resolved,
                    states_map=fan_state_map,
                    control_mode="active",
                )
                for fc in f_cmds:
                    eid = fc["entity_id"]
                    desired_on = bool(fc["desired_on"])
                    pct = int(fc["target_speed_pct"])
                    fan_state_map[eid]["state"] = "on" if desired_on else "off"
                    fan_state_map[eid]["attributes"]["percentage"] = pct if desired_on else 0
                    fan_mgr.get_unit(fc["room_id"]).mark_dispatched(now_utc, desired_on, pct, bool(fc["is_gear_change"]))
                    fan_events.append({"ts": now_utc.isoformat(), "service": fc["service"], "pct": pct, "reason": fc["reason"]})
                if f_statuses and f_statuses[0].fan_on:
                    fan_active_boost = 1.0 + 0.35 * (f_statuses[0].target_speed_pct / 75.0)

            # --- Physical Vaillant Boiler + 1R1C Radiator Plant Simulation ---
            if inp.dhw_active or gw_setpoint <= 33.0:
                if burning:
                    last_burn_off_at = now_utc
                burning = False
                burn_elapsed_sec = 0.0
                flow_temp += (max(t_in + 1.0, 25.0) - flow_temp) * min(1.0, step_sec / 240.0)
            else:
                # Calibrated short-cycling efficiency decay (model b):
                # At ~64°C on oversized standard boilers, minimum output exceeds radiator dissipation,
                # causing ~2.5 min burn / ~7.5 min S.08 cycles (6 cph, ~6.72 kWh/h, lower effective transfer).
                # Above 66°C the boiler sustains a higher-penetration burn before cleanly entering standby.
                sc_blend = 0.0
                if high_output_boiler and short_cycle_model:
                    if gw_setpoint <= 64.5:
                        sc_blend = 1.0
                    elif gw_setpoint < 66.0:
                        sc_blend = max(0.0, min(1.0, (66.0 - gw_setpoint) / 1.5))

                if burning:
                    burn_elapsed_sec += step_sec
                    if high_output_boiler and gw_setpoint < 64.0:
                        heat_rate_c_per_s = 0.085
                        burn_power_kw = max(boiler_min_output_kw, 12.5)
                        sub_64c_sec += step_sec
                    elif sc_blend > 0.0:
                        heat_rate_c_per_s = 0.032 + sc_blend * (0.085 - 0.032)
                        burn_power_kw = 15.0 + sc_blend * (short_cycle_power_kw - 15.0)
                    else:
                        heat_rate_c_per_s = 0.032 if high_output_boiler else 0.020
                        burn_power_kw = 15.0 if high_output_boiler else 6.0
                    flow_temp += heat_rate_c_per_s * step_sec
                    gas_kwh += burn_power_kw * dt_h
                    sc_trip = bool(sc_blend >= 0.99 and burn_elapsed_sec >= short_cycle_burn_sec - 1e-9)
                    if flow_temp >= gw_setpoint + 2.0 or sc_trip:
                        burning = False
                        burn_elapsed_sec = 0.0
                        last_burn_off_at = now_utc
                        # Vaillant d.02 anti-cycling lock scales inversely with setpoint
                        if high_output_boiler and gw_setpoint < 64.0:
                            lock_sec = max(180.0, d02_minutes * 60.0 * 0.25)
                        elif sc_blend > 0.0:
                            normal_lock = max(300.0, d02_minutes * 60.0 * 0.42)
                            lock_sec = normal_lock + sc_blend * (short_cycle_lock_sec - normal_lock)
                        else:
                            lock_sec = max(300.0, d02_minutes * 60.0 * 0.42)
                        s08_until = now_utc + timedelta(seconds=lock_sec)
                else:
                    flow_temp += (max(t_in + 1.0, 25.0) - flow_temp) * min(1.0, step_sec / 300.0)
                    can_ignite = (s08_until is None or now_utc >= s08_until) and flow_temp <= gw_setpoint - 5.0
                    if can_ignite:
                        burning = True
                        burn_elapsed_sec = 0.0
                        ignitions += 1
                        # Ignition flue purge loss penalty (real efficiency cost of short-cycling)
                        gas_kwh += 0.14

            # 1R1C indoor room temperature evolution
            rad_eff = 1.0 if burning else (0.18 if flow_temp > t_in + 5.0 else 0.0)
            if high_output_boiler and short_cycle_model and gw_setpoint <= 64.5:
                rad_eff *= short_cycle_rad_scale
            gain_rate = heat_gain * fan_active_boost * rad_eff * max(0.0, flow_temp - t_in)
            loss_rate = loss_u * (t_in - inp.outdoor_temp)
            prev_t_in = t_in
            t_in = max(12.0, min(28.0, t_in + (gain_rate - loss_rate) * dt_h))
            inst_slope = (t_in - prev_t_in) / dt_h
            slope_est = 0.75 * slope_est + 0.25 * inst_slope

            diff = t_in - inp.target_temp
            if -0.25 <= diff <= 0.25:
                in_band_ticks += 1
            if res.status.state == "standby_coast":
                standby_ticks += 1
            min_deficit = min(min_deficit, diff)
            max_overshoot = max(max_overshoot, diff)

            raw_series.append(
                {
                    "ts": now_utc.isoformat(),
                    "outdoor_temp": round(inp.outdoor_temp, 1),
                    "target_temp": round(inp.target_temp, 2),
                    "indoor_temp": round(t_in, 2),
                    "flow_setpoint": round(gw_setpoint, 1),
                }
            )

        total_ticks = max(1, len(steps))
        span_h = max(0.1, (len(steps) * step_sec) / 3600.0)
        metrics = ReplayMetrics(
            label=label or _profile_label(profile),
            in_band_pct=round((in_band_ticks / total_ticks) * 100.0, 1),
            min_deficit_c=round(min_deficit, 2),
            max_overshoot_c=round(max_overshoot, 2),
            standby_ratio_pct=round((standby_ticks / total_ticks) * 100.0, 1),
            cycles_per_hour=round(ignitions / span_h, 2),
            sub_64c_burn_minutes=round(sub_64c_sec / 60.0, 1),
            estimated_gas_kwh=round(gas_kwh, 2),
        )
        return metrics, raw_series, fan_events

    @classmethod
    def compare_telemetry(
        cls,
        *,
        rows: List[Dict[str, Any]],
        baseline_profile: HeatingSystemProfile,
        candidate_profile: HeatingSystemProfile,
        heat_gain: float = 0.036,
        loss_u: float = 0.028,
        hours: float = 24.0,
        short_cycle_model: bool = False,
        high_output_boiler: Optional[bool] = None,
    ) -> ReplayReport:
        steps, init_temp = _build_steps_from_telemetry(rows, step_sec=30)
        if not steps:
            # Synthesize a smooth 24h mild-to-cool Beijing winter cycle when DB is empty
            base_dt = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
            for k in range(288):
                ts = base_dt + timedelta(minutes=5 * k)
                hr_f = ((ts.hour + 8) % 24) + ts.minute / 60.0
                out_t = 5.5 + 3.5 * math.sin((hr_f - 9.0) * math.pi / 12.0)
                tgt = 20.8 if 7.0 <= hr_f < 22.0 else 19.8
                steps.append(
                    ReplayStepInput(
                        ts=ts,
                        outdoor_temp=round(out_t, 1),
                        forecast_temp_2h=round(out_t, 1),
                        target_temp=tgt,
                    )
                )
            init_temp = 20.4

        # Keep the physical boiler hardware identical across baseline and candidate runs
        physical_high_out = (
            high_output_boiler
            if high_output_boiler is not None
            else (baseline_profile.boiler_type == "standard_radiator")
        )
        base_m, base_s, _ = cls.simulate(
            steps=steps,
            profile=baseline_profile,
            label=f"当前画像 · {_profile_label(baseline_profile)}",
            initial_indoor_temp=init_temp,
            heat_gain=heat_gain,
            loss_u=loss_u,
            high_output_boiler=physical_high_out,
            short_cycle_model=short_cycle_model,
        )
        cand_m, cand_s, _ = cls.simulate(
            steps=steps,
            profile=candidate_profile,
            label=f"试跑候选 · {_profile_label(candidate_profile)}",
            initial_indoor_temp=init_temp,
            heat_gain=heat_gain,
            loss_u=loss_u,
            high_output_boiler=physical_high_out,
            short_cycle_model=short_cycle_model,
        )

        gas_delta_pct = (
            round(((cand_m.estimated_gas_kwh - base_m.estimated_gas_kwh) / base_m.estimated_gas_kwh) * 100.0, 1)
            if base_m.estimated_gas_kwh > 0.05
            else 0.0
        )

        # Downsample series to <= 96 points for fast, crisp chart rendering
        stride = max(1, len(base_s) // 96)
        series = [
            ReplayPoint(
                ts=base_s[i]["ts"],
                outdoor_temp=base_s[i]["outdoor_temp"],
                target_temp=base_s[i]["target_temp"],
                baseline_indoor_temp=base_s[i]["indoor_temp"],
                candidate_indoor_temp=cand_s[i]["indoor_temp"],
                baseline_flow_setpoint=base_s[i]["flow_setpoint"],
                candidate_flow_setpoint=cand_s[i]["flow_setpoint"],
            )
            for i in range(0, len(base_s), stride)
        ]

        gas_word = f"节气 {abs(gas_delta_pct):.1f}%" if gas_delta_pct < 0 else (f"多耗气 {gas_delta_pct:.1f}%" if gas_delta_pct > 0 else "耗气持平")
        summary = (
            f"回放 {len(rows)} 条历史样本（约 {hours:.0f}h）：候选画像预计 {gas_word}，"
            f"30°C 休眠率 {base_m.standby_ratio_pct:.1f}% → {cand_m.standby_ratio_pct:.1f}%，"
            f"点火频次 {base_m.cycles_per_hour:.2f} → {cand_m.cycles_per_hour:.2f} 次/h，"
            f"<64°C 短循环风险 {cand_m.sub_64c_burn_minutes:.0f} min。"
        )
        return ReplayReport(
            hours=round(len(steps) * 30.0 / 3600.0, 1),
            sample_count=len(rows),
            identified_heat_gain=round(heat_gain, 4),
            identified_loss_u=round(loss_u, 4),
            baseline=base_m,
            candidate=cand_m,
            gas_delta_pct=gas_delta_pct,
            summary=summary,
            series=series,
        )
