"""5 Golden Closed-Loop Replay Benchmarks guarding V5 physics, comfort, and Self-Learning 3.0."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.boiler_strategy import resolve_control_profile
from app.clock import BEIJING_TZ, VirtualClock
from app.database import Database
from app.fan_synergy import MultiRoomFanSynergy
from app.learner import SelfLearningEngine
from app.models import (
    BoilerStatus,
    EntityBinding,
    HeatingSystemProfile,
    ManualOverride,
    OccupancyConfig,
    RoomFanConfig,
    RoomReading,
    RoomSensorConfig,
    ScheduleBlock,
    ShiftEvent,
)
from app.occupancy import OccupancyEngine
from app.replay import ReplayStepInput, ThermalReplayEngine
from app.schedule_engine import evaluate_schedule, resolve_next_bedtime_coast_start
from app.thermal_fsm import ThermalFSM


def test_golden_1_mild_daytime_zero_sub64c_burn_and_healthy_standby():
    """① 8–11°C mild daytime: zero <64°C short-cycling burn minutes, <=3.0 cycles/h, standby engaged."""
    base_utc = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)  # 08:00 BJT
    steps = []
    for k in range(12 * 120):  # 12h at 30s steps
        ts = base_utc + timedelta(seconds=k * 30)
        frac = k / float(12 * 120)
        out_t = 8.0 + 3.0 * (1.0 - abs(2.0 * frac - 1.0))
        steps.append(
            ReplayStepInput(
                ts=ts,
                outdoor_temp=round(out_t, 1),
                forecast_temp_2h=round(out_t, 1),
                target_temp=20.8,
            )
        )

    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    metrics, _, _ = ThermalReplayEngine.simulate(
        steps=steps,
        profile=profile,
        initial_indoor_temp=20.5,
        high_output_boiler=True,
    )
    assert metrics.sub_64c_burn_minutes == 0.0
    assert metrics.cycles_per_hour <= 3.0
    assert metrics.standby_ratio_pct > 15.0
    assert metrics.in_band_pct >= 80.0


def test_golden_2_cold_snap_morning_preheat_with_fan_gear3():
    """② 0.5°C cold snap morning preheat: reaches comfortable target and drives fan 3档 75%."""
    base_bj = datetime(2026, 12, 22, 6, 30, tzinfo=BEIJING_TZ)
    base_utc = base_bj.astimezone(timezone.utc)
    steps = [
        ReplayStepInput(
            ts=base_utc + timedelta(seconds=k * 30),
            outdoor_temp=0.5,
            forecast_temp_2h=1.0,
            target_temp=20.8,
            schedule_phase="preheat" if k < 120 else "steady",
        )
        for k in range(3 * 120)  # 3h
    ]
    fan_room = RoomSensorConfig(
        id="bedroom",
        name="主卧",
        temp_entity="sensor.bedroom_temp",
        default_weight=1.0,
        fan=RoomFanConfig(
            enabled=True,
            fan_entity="fan.bedroom_fan",
            normal_speed_pct=25,
            boost_speed_pct=50,
            high_speed_pct=75,
            allow_occupied_high_speed=True,
            quiet_hours_enabled=True,
            quiet_start="22:00",
            quiet_end="06:00",
        ),
    )
    metrics, series, fan_events = ThermalReplayEngine.simulate(
        steps=steps,
        profile=HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="fast_penetrate"),
        initial_indoor_temp=19.8,
        fan_room_cfg=fan_room,
    )
    assert metrics.sub_64c_burn_minutes == 0.0
    assert any(ev["pct"] == 75 for ev in fan_events), f"Expected 3档 75% fan boost, got {fan_events}"
    assert series[-1]["indoor_temp"] >= 20.55


def test_golden_3_evening_dhw_shower_stops_fan_and_limits_overshoot():
    """③ Evening DHW shower: instant 0s fan stop during bath, controlled post-bath overshoot."""
    base_bj = datetime(2026, 12, 22, 19, 30, tzinfo=BEIJING_TZ)
    base_utc = base_bj.astimezone(timezone.utc)
    steps = []
    for k in range(2 * 120):  # 2h
        dhw = 40 <= k < 64  # 12-minute shower
        steps.append(
            ReplayStepInput(
                ts=base_utc + timedelta(seconds=k * 30),
                outdoor_temp=5.0,
                forecast_temp_2h=4.5,
                target_temp=20.8,
                dhw_active=dhw,
            )
        )
    fan_room = RoomSensorConfig(
        id="living",
        name="客厅",
        temp_entity="sensor.living_temp",
        default_weight=1.0,
        fan=RoomFanConfig(
            enabled=True,
            fan_entity="fan.living_fan",
            quiet_hours_enabled=False,
        ),
    )
    metrics, _, fan_events = ThermalReplayEngine.simulate(
        steps=steps,
        profile=HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced"),
        initial_indoor_temp=20.4,
        fan_room_cfg=fan_room,
    )
    # Must turn fan off on shower onset (pct == 0 / turn_off)
    assert any(ev["service"] == "turn_off" for ev in fan_events)
    assert metrics.max_overshoot_c <= 0.35
    assert metrics.sub_64c_burn_minutes == 0.0


def test_golden_4_ble_20min_lag_anti_overshoot_and_stall_unlock():
    """④ 20-min BLE step-report lag: stays stable with zero <64°C short-cycling."""
    base_utc = datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc)
    steps = [
        ReplayStepInput(
            ts=base_utc + timedelta(seconds=k * 30),
            outdoor_temp=6.0,
            forecast_temp_2h=6.0,
            target_temp=20.8,
        )
        for k in range(6 * 120)
    ]
    metrics, _, _ = ThermalReplayEngine.simulate(
        steps=steps,
        profile=HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced"),
        initial_indoor_temp=20.3,
        ble_lag_minutes=20.0,
    )
    assert metrics.sub_64c_burn_minutes == 0.0
    assert metrics.cycles_per_hour <= 3.0
    assert metrics.max_overshoot_c <= 0.45


def test_golden_5_self_learning_3_invariant_to_guard_reason_and_locks_deadband(tmp_path: Path):
    """⑤ Self-Learning 3.0 produces identical results regardless of Chinese guard_reason text
    and strictly refuses to modify deadbands or Kp/Kd."""
    t0 = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)

    def _build_and_learn(reason_text: str) -> tuple[dict, dict, str]:
        db = Database(tmp_path / f"learn_{abs(hash(reason_text))}.db", clock=VirtualClock(t0 + timedelta(hours=12)))
        for i in range(48):
            ts = t0 + timedelta(minutes=10 * i)
            # Mark a few rows as dhw_recover / early_coast / away_eco via structured columns
            t_state = "dhw_recover" if 10 <= i < 14 else "active_burn"
            s_phase = "early_coast" if 20 <= i < 24 else "steady"
            o_mode = "away_eco" if 30 <= i < 34 else "occupied_comfort"
            # Intentionally bias steady rows cold (-0.45°C) to trigger curve_intercept recommendation
            w_temp = 20.35 if (t_state == "active_burn" and s_phase == "steady" and o_mode == "occupied_comfort") else 22.0
            db.insert_telemetry(
                ts=ts.isoformat(),
                outdoor_temp=4.0,
                forecast_temp_2h=4.0,
                weighted_temp=w_temp,
                target_temp=20.8,
                indoor_slope_c_per_h=-0.05,
                flow_temp=64.0,
                return_temp=55.0,
                boiler_burning=True,
                active_driver_mode="flow_temp",
                recommended_output=64.0,
                applied_output=64.0,
                control_mode="active",
                room_temps={"living": w_temp},
                guard_reason=reason_text,
                data_quality="clean",
                dhw_active=(t_state == "dhw_recover"),
                thermal_state=t_state,
                schedule_phase=s_phase,
                occupancy_mode=o_mode,
            )
        learner = SelfLearningEngine(db=db, clock=VirtualClock(t0 + timedelta(hours=12)))
        profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced", curve_intercept=40.5)
        snap, updated = learner.run_review(profile, hours=24, apply_changes=False)
        # Ensure apply_param_dict ignores deadband/kp/kd injections
        locked = learner.apply_param_dict(
            updated,
            {"curve_intercept": 41.5, "upper_deadband_c": 0.9, "hysteresis_c": 0.8, "kp": 1.0, "kd": 9.9},
        )
        assert locked.curve_intercept == 41.5
        assert locked.expert_overrides.upper_deadband_c is None
        assert locked.expert_overrides.kp is None
        assert locked.expert_overrides.kd is None
        db.close()
        return snap.old_params, snap.new_params, snap.status

    old_a, new_a, st_a = _build_and_learn("完全随意的英文或中文说明 A 浴后滑行")
    old_b, new_b, st_b = _build_and_learn("Completely arbitrary string B 12345")
    assert old_a == old_b
    assert new_a == new_b
    assert st_a == st_b == "pending"
    assert set(new_a.keys()) == {"curve_slope", "curve_intercept", "estimated_warmup_rate_c_per_h"}
    assert new_a["curve_intercept"] > old_a["curve_intercept"]


def _max_continuous_pin_minutes(series: list[dict], ceiling: float = 65.5) -> float:
    cur = 0
    best = 0
    for pt in series:
        sp = float(pt["flow_setpoint"])
        if 33.0 < sp <= ceiling:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 0
    return best * 0.5


def test_golden_6_mild_away_short_cycle_model_b_with_ble_lag():
    """⑥ 模型 b 温和离家 12-26 复现：away_eco 67°C 起步冲顶 + 20m BLE 滞后，零死锁高休眠低启停。"""
    base_utc = datetime(2026, 12, 26, 3, 51, tzinfo=timezone.utc)  # 11:51 BJT
    steps = [
        ReplayStepInput(
            ts=base_utc + timedelta(seconds=k * 30),
            outdoor_temp=9.3,
            forecast_temp_2h=9.3,
            target_temp=19.8,
            occupancy_mode="away_eco",
        )
        for k in range(int(6.5 * 120))
    ]
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    metrics, series, _ = ThermalReplayEngine.simulate(
        steps=steps,
        profile=profile,
        initial_indoor_temp=19.65,
        high_output_boiler=True,
        short_cycle_model=True,
        ble_lag_minutes=20.0,
    )
    assert _max_continuous_pin_minutes(series, ceiling=64.1) <= 60.0
    assert _max_continuous_pin_minutes(series, ceiling=65.5) == 0.0
    assert metrics.standby_ratio_pct >= 35.0
    assert metrics.cycles_per_hour <= 3.0
    assert metrics.sub_64c_burn_minutes == 0.0
    # Aggressive away_eco punches >= 67°C right away and never pins at 64°C
    assert max(pt["flow_setpoint"] for pt in series) >= 67.0
    avg_dt = 19.8 - 9.3
    assert (metrics.estimated_gas_kwh / 6.5) / avg_dt <= 0.45


def test_golden_7_mild_home_short_cycle_model_b_breaks_out():
    """⑦ 模型 b 温和在家 12-24 复现：抬温至 >=66°C 破局并进入 30°C 待机，无长时间 64°C 钉死。"""
    base_utc = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)
    steps = [
        ReplayStepInput(
            ts=base_utc + timedelta(seconds=k * 30),
            outdoor_temp=10.5,
            forecast_temp_2h=10.5,
            target_temp=20.3,
            occupancy_mode="occupied_comfort",
        )
        for k in range(int(6.5 * 120))
    ]
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    metrics, series, _ = ThermalReplayEngine.simulate(
        steps=steps,
        profile=profile,
        initial_indoor_temp=20.15,
        high_output_boiler=True,
        short_cycle_model=True,
    )
    assert max(pt["flow_setpoint"] for pt in series) >= 66.0
    assert _max_continuous_pin_minutes(series, ceiling=64.1) <= 60.0
    assert _max_continuous_pin_minutes(series, ceiling=65.5) <= 60.0
    assert metrics.standby_ratio_pct >= 35.0
    assert metrics.cycles_per_hour <= 3.0
    assert metrics.in_band_pct >= 85.0
    assert metrics.sub_64c_burn_minutes == 0.0


def test_golden_8_sunny_transitional_prevents_windup_and_overshoot():
    """⑧ 晴暖过渡季 13–16°C 防 Windup 与防过冲：高待机率、无 303m 钉死、过冲 <=0.40°C。"""
    base_utc = datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc)
    steps = [
        ReplayStepInput(
            ts=base_utc + timedelta(seconds=k * 30),
            outdoor_temp=round(13.0 + 3.0 * (1.0 - abs(2.0 * (k / (24.0 * 120.0)) - 1.0)), 1),
            forecast_temp_2h=round(13.0 + 3.0 * (1.0 - abs(2.0 * (k / (24.0 * 120.0)) - 1.0)), 1),
            target_temp=20.3,
            occupancy_mode="occupied_comfort",
        )
        for k in range(24 * 120)
    ]
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    metrics, series, _ = ThermalReplayEngine.simulate(
        steps=steps,
        profile=profile,
        initial_indoor_temp=20.2,
        high_output_boiler=True,
        short_cycle_model=True,
    )
    assert _max_continuous_pin_minutes(series, ceiling=64.1) <= 60.0
    assert _max_continuous_pin_minutes(series, ceiling=65.5) <= 60.0
    assert metrics.standby_ratio_pct >= 65.0
    assert metrics.max_overshoot_c <= 0.40
    assert metrics.cycles_per_hour <= 3.0

    # Verify standby entry decays positive integral (0.4x) directly on ThermalFSM
    resolved = resolve_control_profile(profile)
    fsm = ThermalFSM(boiler_type=resolved.boiler_type)
    fsm.strategy.restore_integral(1.0)
    i_before = fsm.strategy.export_integral()
    fsm.evaluate(
        now=base_utc,
        weighted_temp=20.5,
        target_temp=20.3,
        indoor_slope_c_per_h=0.1,
        outdoor_temp=15.0,
        forecast_temp_2h=15.0,
        resolved=resolved,
        entities=EntityBinding(climate_entity="climate.sim"),
        boiler=BoilerStatus(burning=False, flow_temp=48.0, flow_setpoint=64.0),
        climate_attrs={"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5},
    )
    assert fsm.state == "standby_coast"
    assert fsm.strategy.export_integral() < i_before * 0.5


def test_golden_9_s08_short_cycle_upward_escape_not_starved():
    """⑨ 10 min 短循环 + S.08 上调逃逸：S.07 仍拦截，S.08 熄火满 5 min 后 +2°C 破局指令放行。"""
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    resolved = resolve_control_profile(profile)
    fsm = ThermalFSM(boiler_type=resolved.boiler_type)
    ents = EntityBinding(climate_entity="climate.sim")
    attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    t0 = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)

    # Seed initial 64°C command at t=0
    fsm.evaluate(
        now=t0, weighted_temp=19.9, target_temp=20.3, indoor_slope_c_per_h=0.0,
        outdoor_temp=9.5, forecast_temp_2h=9.5, resolved=resolved, entities=ents,
        boiler=BoilerStatus(burning=False, burn_status_code=0, flow_temp=50.0, flow_setpoint=64.0),
        climate_attrs=attrs,
    )
    fsm.mark_command_sent(t0, 64.0)

    # Run 4 short cycles (4->7->8->4) so cycles_last_hour >= 4 and stall timer > 30 min
    for cyc in range(4):
        c_start = t0 + timedelta(minutes=10 * cyc + 1)
        # Burning 2.5 min
        for s in (0, 60, 120):
            fsm.evaluate(
                now=c_start + timedelta(seconds=s), weighted_temp=19.9, target_temp=20.3,
                indoor_slope_c_per_h=0.0, outdoor_temp=9.5, forecast_temp_2h=9.5,
                resolved=resolved, entities=ents,
                boiler=BoilerStatus(burning=True, burn_status_code=4, flow_temp=65.0, flow_setpoint=64.0),
                climate_attrs=attrs, dt_seconds=60.0,
            )
        # S.07 pump overrun (must block upward command)
        r_s07 = fsm.evaluate(
            now=c_start + timedelta(seconds=180), weighted_temp=19.9, target_temp=20.3,
            indoor_slope_c_per_h=0.0, outdoor_temp=9.5, forecast_temp_2h=9.5,
            resolved=resolved, entities=ents,
            boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=62.0, flow_setpoint=64.0),
            climate_attrs=attrs, dt_seconds=60.0,
        )
        assert r_s07.should_send is False
        # S.08 lockout just after burn end (2 min after burn end -> blocked)
        r_s08_early = fsm.evaluate(
            now=c_start + timedelta(seconds=300), weighted_temp=19.9, target_temp=20.3,
            indoor_slope_c_per_h=0.0, outdoor_temp=9.5, forecast_temp_2h=9.5,
            resolved=resolved, entities=ents,
            boiler=BoilerStatus(burning=False, burn_status_code=8, s08_lockout=True, flow_temp=58.0, flow_setpoint=64.0),
            climate_attrs=attrs, dt_seconds=60.0,
        )
        if cyc < 3:
            assert r_s08_early.should_send is False

    # Now at 6 min after burn end on cycle 4 (>= 5 min): S.08 MUST allow upward breakout command!
    t_escape = t0 + timedelta(minutes=31, seconds=480)
    r_esc = fsm.evaluate(
        now=t_escape, weighted_temp=19.9, target_temp=20.3,
        indoor_slope_c_per_h=0.0, outdoor_temp=9.5, forecast_temp_2h=9.5,
        resolved=resolved, entities=ents,
        boiler=BoilerStatus(burning=False, burn_status_code=8, s08_lockout=True, flow_temp=54.0, flow_setpoint=64.0),
        climate_attrs=attrs, dt_seconds=60.0,
    )
    assert r_esc.should_send is True
    assert float(r_esc.command["value"]) >= 66.0


def test_golden_10_dhw_during_standby_or_early_coast_never_wakes_64c():
    """⑩ 待机/睡前滑行期发生 12 min DHW，浴后 30 min 保持 standby_coast (30°C) 零误发 64°C。"""
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    resolved = resolve_control_profile(profile)
    ents = EntityBinding(climate_entity="climate.sim")
    attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    t0 = datetime(2026, 12, 26, 13, 0, tzinfo=timezone.utc)

    for phase, tgt, t_in, floor_t in (
        ("steady", 20.3, 20.45, None),
        ("early_coast", 20.3, 20.0, 19.8),
    ):
        fsm = ThermalFSM(boiler_type=resolved.boiler_type)
        # Enter standby_coast cleanly
        r0 = fsm.evaluate(
            now=t0, weighted_temp=t_in, target_temp=tgt, indoor_slope_c_per_h=-0.05,
            outdoor_temp=6.0, forecast_temp_2h=6.0, resolved=resolved, entities=ents,
            boiler=BoilerStatus(burning=False, flow_temp=42.0, flow_setpoint=30.0),
            climate_attrs=attrs, schedule_phase=phase, coast_floor_temp=floor_t,
        )
        assert r0.status.state == "standby_coast"
        fsm.mark_command_sent(t0, 30.0)

        # 12 min DHW shower
        for m in range(1, 13):
            r_dhw = fsm.evaluate(
                now=t0 + timedelta(minutes=m), weighted_temp=t_in, target_temp=tgt,
                indoor_slope_c_per_h=-0.05, outdoor_temp=6.0, forecast_temp_2h=6.0,
                resolved=resolved, entities=ents,
                boiler=BoilerStatus(burning=False, dhw_active=True, flow_temp=60.0, flow_setpoint=30.0),
                climate_attrs=attrs, schedule_phase=phase, coast_floor_temp=floor_t,
            )
            assert r_dhw.should_send is False

        # 30 min post-DHW window while still above wake margin: ZERO 64°C wake commands!
        cur_t = t_in if phase == "early_coast" else 20.28
        for m in range(13, 44):
            r_post = fsm.evaluate(
                now=t0 + timedelta(minutes=m), weighted_temp=cur_t, target_temp=tgt,
                indoor_slope_c_per_h=-0.05, outdoor_temp=6.0, forecast_temp_2h=6.0,
                resolved=resolved, entities=ents,
                boiler=BoilerStatus(burning=False, dhw_active=False, flow_temp=48.0, flow_setpoint=30.0),
                climate_attrs=attrs, schedule_phase=phase, coast_floor_temp=floor_t,
            )
            assert r_post.status.state == "standby_coast"
            assert float(r_post.command["value"]) == 30.0
            assert not (r_post.should_send and float(r_post.command["value"]) >= 64.0)


def test_golden_11_commute_preheat_latch_restart_restore_away_override_and_fan_guard():
    """⑪ 归家预热锁存 + 重启恢复 arrival_boost + away_eco 覆盖 preheat + 晨间预热锁存 + 跨午夜排程 + 风扇暖室静音。"""
    now_bj = datetime(2026, 12, 26, 17, 0, tzinfo=BEIJING_TZ)
    now_utc = now_bj.astimezone(timezone.utc)
    shift = ShiftEvent(
        summary="白班",
        depart_home_iso=(now_bj - timedelta(hours=8)).isoformat(),
        start_iso=(now_bj - timedelta(hours=7)).isoformat(),
        end_iso=(now_bj + timedelta(minutes=25)).isoformat(),
        arrival_home_iso=(now_bj + timedelta(minutes=60)).isoformat(),
    )
    cfg = OccupancyConfig(enabled=True, away_mode_scope="any_away", eco_target_temp=19.8, home_occupancy_entities=["person.a"])
    occ = OccupancyEngine()
    away_states = {"person.a": {"state": "not_home"}}
    home_states = {"person.a": {"state": "home"}}

    # 1) Cold indoor temp triggers commute_preheat (req_preheat_min >= 60m)
    d1 = occ.evaluate(
        now_utc=now_utc, base_target=20.3, base_phase="steady", base_detail="",
        current_temp=19.4, outdoor_temp=5.0, warmup_rate_c_per_h=1.0,
        cfg=cfg, shifts=[shift], states_map=away_states,
        last_sync_at=now_utc.isoformat(), sync_error=None, override_active=False,
    )
    assert d1.status.mode == "commute_preheat"

    # 2) Temp warms up rapidly (shrinking req_preheat_min below mins_to_arrival) -> latch holds commute_preheat!
    d2 = occ.evaluate(
        now_utc=now_utc + timedelta(minutes=2), base_target=20.3, base_phase="steady", base_detail="",
        current_temp=20.1, outdoor_temp=5.0, warmup_rate_c_per_h=1.0,
        cfg=cfg, shifts=[shift], states_map=away_states,
        last_sync_at=now_utc.isoformat(), sync_error=None, override_active=False,
    )
    assert d2.status.mode == "commute_preheat"

    # 3) away_eco overrides base_phase == "preheat"
    occ_away = OccupancyEngine()
    d_away_pre = occ_away.evaluate(
        now_utc=now_utc, base_target=20.3, base_phase="preheat", base_detail="晨间预热",
        current_temp=19.6, outdoor_temp=5.0, warmup_rate_c_per_h=1.2,
        cfg=cfg, shifts=[], states_map=away_states,
        last_sync_at=now_utc.isoformat(), sync_error=None, override_active=False,
    )
    assert d_away_pre.status.mode == "away_eco"
    assert d_away_pre.effective_phase == "steady"

    # 4) Restart persistence roundtrip in away_eco restores arrival_boost & trigger_arrival_wake on return
    saved_occ = occ_away.export_state()
    occ_restored = OccupancyEngine()
    occ_restored.restore_state(saved_occ, now_utc + timedelta(minutes=5))
    d_back = occ_restored.evaluate(
        now_utc=now_utc + timedelta(minutes=5), base_target=20.3, base_phase="steady", base_detail="",
        current_temp=19.6, outdoor_temp=5.0, warmup_rate_c_per_h=1.2,
        cfg=cfg, shifts=[], states_map=home_states,
        last_sync_at=now_utc.isoformat(), sync_error=None, override_active=False,
    )
    assert d_back.status.mode == "arrival_boost"
    assert d_back.trigger_arrival_wake is True

    # 5) Morning schedule preheat_latch prevents regression when indoor temp rises
    blocks = [
        ScheduleBlock(id="night", name="夜间", days=[0, 1, 2, 3, 4], start_time="22:00", end_time="07:00", target_temp=19.8, room_weights={"living": 1.0}, early_coast_minutes=20),
        ScheduleBlock(id="day", name="白天", days=[0, 1, 2, 3, 4], start_time="07:00", end_time="22:00", target_temp=21.0, room_weights={"living": 1.0}, preheat_enabled=True, max_preheat_minutes=90),
    ]
    latch: dict = {}
    t_pre = datetime(2026, 12, 22, 6, 10, tzinfo=BEIJING_TZ)  # Tuesday 06:10 BJT (Monday night block)
    s1 = evaluate_schedule(now_local=t_pre, now_utc=t_pre.astimezone(timezone.utc), schedules=blocks, override=ManualOverride(active=False), current_temp=19.6, outdoor_temp=2.0, warmup_rate_c_per_h=1.2, preheat_latch=latch)
    assert s1.phase == "preheat"
    s2 = evaluate_schedule(now_local=t_pre + timedelta(minutes=2), now_utc=(t_pre + timedelta(minutes=2)).astimezone(timezone.utc), schedules=blocks, override=ManualOverride(active=False), current_temp=20.6, outdoor_temp=2.0, warmup_rate_c_per_h=1.2, preheat_latch=latch)
    assert s2.phase == "preheat"
    assert s2.target_temp >= s1.target_temp

    # 6) 00:00-07:00 night block resolved by resolve_next_bedtime_coast_start
    mid_blocks = [ScheduleBlock(id="mn", name="凌晨夜间", days=[0, 1, 2, 3, 4, 5, 6], start_time="00:00", end_time="07:00", target_temp=19.8, early_coast_minutes=25)]
    coast_dt = resolve_next_bedtime_coast_start(datetime(2026, 12, 22, 18, 0, tzinfo=BEIJING_TZ), mid_blocks)
    assert coast_dt is not None
    assert coast_dt.hour == 23 and coast_dt.minute == 35

    # 7) Fan synergy keeps warm room silent (normal speed) even during preheat_boost
    fan_mgr = MultiRoomFanSynergy()
    warm_room = RoomSensorConfig(
        id="study", name="书房", temp_entity="sensor.study_temp", default_weight=0.5,
        fan=RoomFanConfig(enabled=True, fan_entity="fan.study_fan", normal_speed_pct=25, boost_speed_pct=50, high_speed_pct=75, allow_occupied_high_speed=True, quiet_hours_enabled=False),
    )
    f_sts, _ = fan_mgr.evaluate_all(
        rooms_cfg=[warm_room],
        room_readings=[RoomReading(id="study", name="书房", temp_entity="sensor.study_temp", temperature=20.4, raw_weight=0.5, effective_weight=0.5)],
        target_temp=20.3, now_utc=now_utc, now_local=now_bj,
        thermal_state="preheat_boost", schedule_phase="preheat", occupancy_mode="commute_preheat",
        boiler=BoilerStatus(burning=True, pump_running=True, flow_temp=62.0),
        resolved=resolve_control_profile(HeatingSystemProfile()),
        states_map={"fan.study_fan": {"entity_id": "fan.study_fan", "state": "off", "attributes": {"percentage": 0, "percentage_step": 25}}},
        control_mode="active",
    )
    assert f_sts[0].target_speed_pct == 25


def test_golden_12_condensing_and_extreme_cold_no_regression():
    """⑫ 冷凝炉 10°C + 极寒 -5°C 对照回归：零负面回归，冷凝炉 norm<=0.32，极寒 sub_64c=0。"""
    base_utc = datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc)
    # Condensing 10°C
    cond_steps = [
        ReplayStepInput(ts=base_utc + timedelta(seconds=k * 30), outdoor_temp=10.0, forecast_temp_2h=10.0, target_temp=20.3)
        for k in range(int(6.5 * 120))
    ]
    cond_m, _, _ = ThermalReplayEngine.simulate(
        steps=cond_steps,
        profile=HeatingSystemProfile(boiler_type="condensing_modulating", comfort_preset="balanced"),
        initial_indoor_temp=20.2,
        high_output_boiler=False,
    )
    assert (cond_m.estimated_gas_kwh / 6.5) / (20.3 - 10.0) <= 0.32
    assert cond_m.in_band_pct >= 90.0

    # Extreme cold -5..0°C
    cold_steps = [
        ReplayStepInput(
            ts=base_utc + timedelta(seconds=k * 30),
            outdoor_temp=round(-5.0 + 5.0 * (1.0 - abs(2.0 * (k / (24.0 * 120.0)) - 1.0)), 1),
            forecast_temp_2h=round(-5.0 + 5.0 * (1.0 - abs(2.0 * (k / (24.0 * 120.0)) - 1.0)), 1),
            target_temp=20.3 if 7 <= (k / 120.0) < 22 else 19.8,
        )
        for k in range(24 * 120)
    ]
    cold_m, _, _ = ThermalReplayEngine.simulate(
        steps=cold_steps,
        profile=HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced"),
        initial_indoor_temp=20.1,
        high_output_boiler=True,
    )
    assert cold_m.sub_64c_burn_minutes == 0.0
    assert cold_m.cycles_per_hour <= 3.0
    assert cold_m.in_band_pct >= 80.0
