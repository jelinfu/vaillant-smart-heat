"""5 Golden Closed-Loop Replay Benchmarks guarding V5 physics, comfort, and Self-Learning 3.0."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.clock import BEIJING_TZ, VirtualClock
from app.database import Database
from app.learner import SelfLearningEngine
from app.models import HeatingSystemProfile, RoomFanConfig, RoomSensorConfig
from app.replay import ReplayStepInput, ThermalReplayEngine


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
