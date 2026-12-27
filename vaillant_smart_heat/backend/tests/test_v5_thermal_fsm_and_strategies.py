"""Tests for unified 5-state ThermalFSM, dual boiler physics strategies, and zero hidden caps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.boiler_strategy import build_boiler_strategy, resolve_control_profile
from app.models import (
    BoilerStatus,
    EntityBinding,
    ExpertOverrides,
    HeatingSystemProfile,
)
from app.thermal_fsm import ThermalFSM, is_sensor_lag_guard_active

CLIMATE_ATTRS = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
ENTITIES = EntityBinding(climate_entity="climate.vaillant_boiler")


def test_resolve_control_profile_honors_expert_overrides_without_hidden_caps():
    profile = HeatingSystemProfile(
        boiler_type="standard_radiator",
        comfort_preset="balanced",
        expert_overrides=ExpertOverrides(
            upper_deadband_c=0.45,
            wake_margin_c=0.25,
            min_active_flow_temp=58.0,
            max_flow_temp=72.0,
            kp=6.0,
        ),
    )
    resolved = resolve_control_profile(profile)
    # Zero hidden caps: user overrides pass through verbatim
    assert resolved.upper_deadband_c == 0.45
    assert resolved.wake_margin_c == 0.25
    assert resolved.min_active_flow_temp == 58.0
    assert resolved.max_flow_temp == 72.0
    assert resolved.kp == 6.0
    assert set(resolved.overridden_fields) == {
        "upper_deadband_c",
        "wake_margin_c",
        "min_active_flow_temp",
        "max_flow_temp",
        "kp",
    }


def test_standard_radiator_never_commands_below_64c_while_active():
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    resolved = resolve_control_profile(profile)
    strat = build_boiler_strategy(resolved.boiler_type)
    boiler = BoilerStatus(burning=True, flow_temp=55.0, return_temp=48.0, flow_setpoint=64.0)

    # Mild outdoor 13°C where raw feedforward would be well below 64°C
    bd, cmd = strat.compute(
        thermal_state="active_burn",
        weighted_temp=20.75,
        target_temp=20.8,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=13.0,
        forecast_temp_2h=13.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=boiler,
        climate_attrs=CLIMATE_ATTRS,
        dt_seconds=30.0,
        allow_integral=True,
    )
    assert bd.min_active_floor_temp == 64.0
    assert bd.desired_flow_temp >= 64.0
    assert cmd["value"] >= 64.0


def test_condensing_modulating_allows_low_temp_continuous_modulation():
    profile = HeatingSystemProfile(
        boiler_type="condensing_modulating",
        comfort_preset="eco_gentle",
        curve_intercept=35.0,
        curve_slope=0.75,
    )
    resolved = resolve_control_profile(profile)
    strat = build_boiler_strategy(resolved.boiler_type)
    boiler = BoilerStatus(burning=True, flow_temp=42.0, return_temp=36.0, flow_setpoint=42.0)

    bd, cmd = strat.compute(
        thermal_state="active_burn",
        weighted_temp=20.75,
        target_temp=20.8,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=10.0,
        forecast_temp_2h=10.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=boiler,
        climate_attrs=CLIMATE_ATTRS,
        dt_seconds=30.0,
        allow_integral=True,
    )
    assert 38.0 <= bd.desired_flow_temp <= 58.0
    assert 38.0 <= cmd["value"] <= 58.0


def test_thermal_fsm_all_five_states_and_predictive_wake():
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    resolved = resolve_control_profile(profile)
    fsm = ThermalFSM(boiler_type=resolved.boiler_type)
    t0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)

    # 1. Active burn below target
    r1 = fsm.evaluate(
        now=t0,
        weighted_temp=20.5,
        target_temp=20.8,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=8.0,
        forecast_temp_2h=8.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=True, flow_temp=60.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    assert r1.status.state == "active_burn"
    assert r1.command["value"] >= 64.0

    # 2. Preheat boost phase
    r2 = fsm.evaluate(
        now=t0 + timedelta(seconds=30),
        weighted_temp=20.1,
        target_temp=20.8,
        indoor_slope_c_per_h=0.2,
        outdoor_temp=2.0,
        forecast_temp_2h=2.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=True, flow_temp=50.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="preheat",
    )
    assert r2.status.state == "preheat_boost"
    assert r2.command["value"] >= 64.0

    # 3. Upper deadband -> standby_coast (30°C zero-gas standby)
    r3 = fsm.evaluate(
        now=t0 + timedelta(minutes=2),
        weighted_temp=20.95,
        target_temp=20.8,
        indoor_slope_c_per_h=0.1,
        outdoor_temp=8.0,
        forecast_temp_2h=8.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=50.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    assert r3.status.state == "standby_coast"
    assert r3.command["value"] == 30.0

    # 4. Predictive wake: hold >= 8 min, inside wake band with falling slope <= -0.30°C/h
    t_wake = t0 + timedelta(minutes=11)
    r4 = fsm.evaluate(
        now=t_wake,
        weighted_temp=20.80,  # 20.80 + (-0.45)*0.25 = 20.6875 <= 20.70 while still above wake line
        target_temp=20.8,
        indoor_slope_c_per_h=-0.45,
        outdoor_temp=6.0,
        forecast_temp_2h=5.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=34.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    assert r4.status.state == "active_burn"
    assert r4.status.predictive_wake_triggered is True
    assert r4.command["value"] >= 64.0

    # 5. DHW shower session -> dhw_recover
    t_dhw = t_wake + timedelta(minutes=1)
    fsm.evaluate(
        now=t_dhw,
        weighted_temp=20.5,
        target_temp=20.8,
        indoor_slope_c_per_h=-0.2,
        outdoor_temp=6.0,
        forecast_temp_2h=6.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, dhw_active=True, flow_temp=55.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    r_dhw_end = fsm.evaluate(
        now=t_dhw + timedelta(minutes=8),
        weighted_temp=20.4,
        target_temp=20.8,
        indoor_slope_c_per_h=-0.2,
        outdoor_temp=6.0,
        forecast_temp_2h=6.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, dhw_active=False, flow_temp=52.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    assert r_dhw_end.status.state == "dhw_recover"

    # 6. Open-loop failsafe
    r_fs = fsm.evaluate(
        now=t_dhw + timedelta(minutes=10),
        weighted_temp=20.0,
        target_temp=20.8,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=4.0,
        forecast_temp_2h=4.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=35.0, flow_setpoint=55.0),
        climate_attrs=CLIMATE_ATTRS,
        open_loop_failsafe=True,
        failsafe_max_flow_temp=55.0,
    )
    assert r_fs.status.state == "open_loop_failsafe"
    assert r_fs.command["value"] <= 55.0


def test_thermal_fsm_export_and_restore_roundtrip():
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    resolved = resolve_control_profile(profile)
    t0 = datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)
    fsm1 = ThermalFSM(boiler_type="standard_radiator")
    fsm1.evaluate(
        now=t0,
        weighted_temp=21.0,
        target_temp=20.8,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=8.0,
        forecast_temp_2h=8.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    fsm1.mark_command_sent(t0, 30.0)
    assert fsm1.state == "standby_coast"

    payload = fsm1.export_state()
    fsm2 = ThermalFSM(boiler_type="standard_radiator")
    fsm2.restore_state(payload, t0 + timedelta(minutes=5))
    assert fsm2.state == "standby_coast"


def test_floor_equilibrium_standby_triggers_after_60m_and_holds_above_wake_line():
    profile = HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    resolved = resolve_control_profile(profile)
    fsm = ThermalFSM(boiler_type=resolved.boiler_type)
    t0 = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)  # 12:00 BJT mild afternoon

    # Burn at 64°C floor for 59 min with living room at target (20.3°C) and weighted at 20.25°C
    r_mid = None
    for minute in range(0, 60):
        ts = t0 + timedelta(minutes=minute)
        # At 30m insert a brief 0.1°C BLE quantization dip (20.16°C) and active burning burst
        w_temp = 20.16 if minute == 30 else 20.25
        p_temp = 20.2 if minute == 30 else 20.3
        burning = 28 <= minute <= 35
        r_mid = fsm.evaluate(
            now=ts,
            weighted_temp=w_temp,
            target_temp=20.3,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=10.5,
            forecast_temp_2h=10.5,
            resolved=resolved,
            entities=ENTITIES,
            boiler=BoilerStatus(burning=burning, flow_temp=60.0 if burning else 48.0, flow_setpoint=64.0),
            climate_attrs=CLIMATE_ATTRS,
            schedule_phase="steady",
            primary_room_temp=p_temp,
            dt_seconds=60.0,
        )
        assert r_mid.status.state == "active_burn"
        assert r_mid.status.equilibrium_standby_triggered is False

    # At 60m with boiler idle at 64°C floor ->主动切入低负荷热平衡待机
    r_eq = fsm.evaluate(
        now=t0 + timedelta(minutes=60),
        weighted_temp=20.25,
        target_temp=20.3,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=10.5,
        forecast_temp_2h=10.5,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=48.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
        primary_room_temp=20.3,
        dt_seconds=60.0,
    )
    assert r_eq.status.state == "standby_coast"
    assert r_eq.status.equilibrium_standby_triggered is True
    assert r_eq.command["value"] == 30.0
    assert "低负荷热平衡" in r_eq.status.reason
    assert "已达上死区" not in r_eq.status.reason

    # Next tick stays in standby without oscillating, and reason still reflects equilibrium cruise
    r_hold = fsm.evaluate(
        now=t0 + timedelta(minutes=61),
        weighted_temp=20.25,
        target_temp=20.3,
        indoor_slope_c_per_h=-0.05,
        outdoor_temp=10.5,
        forecast_temp_2h=10.5,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
        primary_room_temp=20.3,
        dt_seconds=60.0,
    )
    assert r_hold.status.state == "standby_coast"
    assert r_hold.status.equilibrium_standby_triggered is True
    assert "已达上死区" not in r_hold.status.reason

    # Export / restore roundtrip preserves equilibrium standby state
    exported = fsm.export_state()
    assert exported["standby_reason_kind"] == "equilibrium"
    fsm_restored = ThermalFSM(boiler_type=resolved.boiler_type)
    fsm_restored.restore_state(exported, t0 + timedelta(minutes=62))
    r_restored = fsm_restored.evaluate(
        now=t0 + timedelta(minutes=62),
        weighted_temp=20.24,
        target_temp=20.3,
        indoor_slope_c_per_h=-0.05,
        outdoor_temp=10.5,
        forecast_temp_2h=10.5,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=43.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
        primary_room_temp=20.3,
        dt_seconds=60.0,
    )
    assert r_restored.status.state == "standby_coast"
    assert r_restored.status.equilibrium_standby_triggered is True

    # Cooling below wake line (20.3 - 0.10 = 20.20°C) wakes back to active_burn
    r_wake = fsm_restored.evaluate(
        now=t0 + timedelta(minutes=75),
        weighted_temp=20.19,
        target_temp=20.3,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=10.5,
        forecast_temp_2h=10.5,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=36.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
        primary_room_temp=20.2,
        dt_seconds=60.0,
    )
    assert r_wake.status.state == "active_burn"
    assert r_wake.status.equilibrium_standby_triggered is False


def test_floor_equilibrium_standby_blocked_for_cold_day_or_condensing_boiler():
    t0 = datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc)

    # Cold snap (outdoor 0°C -> desired flow > 65°C) must NOT trigger floor equilibrium standby
    std_resolved = resolve_control_profile(
        HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    )
    fsm_cold = ThermalFSM(boiler_type="standard_radiator")
    for minute in range(0, 95, 5):
        r = fsm_cold.evaluate(
            now=t0 + timedelta(minutes=minute),
            weighted_temp=20.25,
            target_temp=20.3,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=0.0,
            forecast_temp_2h=0.0,
            resolved=std_resolved,
            entities=ENTITIES,
            boiler=BoilerStatus(burning=False, flow_temp=52.0, flow_setpoint=68.0),
            climate_attrs=CLIMATE_ATTRS,
            schedule_phase="steady",
            primary_room_temp=20.3,
            dt_seconds=60.0,
        )
        assert r.status.state == "active_burn"
        assert r.status.equilibrium_standby_triggered is False

    # Condensing boiler must NOT trigger floor equilibrium standby
    cond_resolved = resolve_control_profile(
        HeatingSystemProfile(boiler_type="condensing_modulating", comfort_preset="balanced")
    )
    fsm_cond = ThermalFSM(boiler_type="condensing_modulating")
    for minute in range(0, 95, 5):
        r = fsm_cond.evaluate(
            now=t0 + timedelta(minutes=minute),
            weighted_temp=20.25,
            target_temp=20.3,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=10.5,
            forecast_temp_2h=10.5,
            resolved=cond_resolved,
            entities=ENTITIES,
            boiler=BoilerStatus(burning=False, flow_temp=38.0, flow_setpoint=38.0),
            climate_attrs=CLIMATE_ATTRS,
            schedule_phase="steady",
            primary_room_temp=20.3,
            dt_seconds=60.0,
        )
        assert r.status.state == "active_burn"
        assert r.status.equilibrium_standby_triggered is False


def test_ramp_down_never_triggers_preheat_boost_or_wakes_above_sleep_floor():
    resolved = resolve_control_profile(
        HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    )
    t0 = datetime(2026, 12, 24, 14, 41, tzinfo=timezone.utc)  # 22:41 BJT bedtime ramp_down

    # Even with large gap to ramp target (20.11 - 19.55 = 0.56°C), must use active_burn and target sleep floor 19.8°C
    fsm_a = ThermalFSM(boiler_type="standard_radiator")
    r_a = fsm_a.evaluate(
        now=t0,
        weighted_temp=19.55,
        target_temp=20.11,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=4.5,
        forecast_temp_2h=4.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=42.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="ramp_down",
        coast_floor_temp=19.8,
    )
    assert r_a.status.state == "active_burn"
    assert r_a.status.state != "preheat_boost"

    # Compare against steady burn anchored directly at 19.8°C floor: feedforward/P match and coasting suppresses D-boost
    fsm_ref = ThermalFSM(boiler_type="standard_radiator")
    r_ref = fsm_ref.evaluate(
        now=t0,
        weighted_temp=19.55,
        target_temp=19.8,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=4.5,
        forecast_temp_2h=4.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=42.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
    )
    assert r_a.breakdown.feedforward_flow_temp == r_ref.breakdown.feedforward_flow_temp
    assert r_a.breakdown.p_term == r_ref.breakdown.p_term
    assert r_a.breakdown.d_term == 0.0
    assert r_a.breakdown.desired_flow_temp <= r_ref.breakdown.desired_flow_temp

    # While already in standby above sleep floor (19.85°C > 19.8 - 0.1), must stay standby even if ramp target is 20.45°C
    fsm_b = ThermalFSM(boiler_type="standard_radiator")
    fsm_b.evaluate(
        now=t0 - timedelta(minutes=5),
        weighted_temp=20.4,
        target_temp=20.3,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=5.0,
        forecast_temp_2h=5.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
    )
    assert fsm_b.in_standby is True
    r_stay = fsm_b.evaluate(
        now=t0,
        weighted_temp=19.85,
        target_temp=20.45,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=5.0,
        forecast_temp_2h=5.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=38.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="ramp_down",
        coast_floor_temp=19.8,
    )
    assert r_stay.status.state == "standby_coast"


def test_steady_large_deficit_uses_deficit_fast_pull_reason():
    resolved = resolve_control_profile(
        HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced")
    )
    t0 = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    fsm = ThermalFSM(boiler_type="standard_radiator")

    r_deficit = fsm.evaluate(
        now=t0,
        weighted_temp=19.8,
        target_temp=20.3,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=5.0,
        forecast_temp_2h=5.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=38.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="steady",
    )
    assert r_deficit.status.state == "preheat_boost"
    assert "大欠温快拉" in r_deficit.status.reason

    r_preheat = fsm.evaluate(
        now=t0 + timedelta(minutes=1),
        weighted_temp=19.8,
        target_temp=20.3,
        indoor_slope_c_per_h=0.1,
        outdoor_temp=5.0,
        forecast_temp_2h=5.0,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=42.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        schedule_phase="preheat",
    )
    assert r_preheat.status.state == "preheat_boost"
    assert "智能预热快拉" in r_preheat.status.reason


def test_standard_radiator_control_base_anchors_at_floor_and_preserves_raw_ff():
    """P0-1: 温和季原始 feedforward 保留供自学习，但 PID 控制基线锚定活跃地板 64°C。"""
    resolved = resolve_control_profile(HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced"))
    strat = build_boiler_strategy(resolved.boiler_type)
    bd, _ = strat.compute(
        thermal_state="active_burn",
        weighted_temp=20.1,
        target_temp=20.3,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=10.5,
        forecast_temp_2h=10.5,
        resolved=resolved,
        entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=50.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS,
        dt_seconds=30.0,
    )
    assert bd.feedforward_flow_temp < 64.0
    assert bd.desired_flow_temp >= 64.5

    # P1-3: error > 1.0 unwinds negative integral toward 0; sat_low + error < 0 bleeds positive integral
    strat.restore_integral(-2.0)
    strat.compute(
        thermal_state="active_burn", weighted_temp=18.8, target_temp=20.3,
        indoor_slope_c_per_h=0.0, outdoor_temp=5.0, forecast_temp_2h=5.0,
        resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS, dt_seconds=60.0,
    )
    assert strat.export_integral() > -2.0

    strat.restore_integral(1.0)
    strat.compute(
        thermal_state="active_burn", weighted_temp=20.4, target_temp=20.3,
        indoor_slope_c_per_h=0.0, outdoor_temp=15.0, forecast_temp_2h=15.0,
        resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=64.0),
        climate_attrs=CLIMATE_ATTRS, dt_seconds=60.0,
    )
    assert strat.export_integral() < 1.0


def test_away_eco_balanced_deadband_gentle_predictive_wake_and_67c_to_70c_escalation():
    """离家 away_eco 档位 2：19.65 唤醒 / 19.85 待机 / 温和预测唤醒(≤-0.60°C/h, 10m) / 67°C 起步并可阶梯抬至 70°C。"""
    resolved = resolve_control_profile(HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced"))
    fsm = ThermalFSM(boiler_type=resolved.boiler_type)
    t0 = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)

    # 19.85°C (= 19.8 + 0.05) -> enters standby_coast
    r_sby = fsm.evaluate(
        now=t0, weighted_temp=19.85, target_temp=19.8, indoor_slope_c_per_h=0.0,
        outdoor_temp=9.3, forecast_temp_2h=9.3, resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=67.0),
        climate_attrs=CLIMATE_ATTRS, occupancy_mode="away_eco",
    )
    assert r_sby.status.state == "standby_coast"

    # Moderate cooling slope (-0.40°C/h) must NOT predictive_wake in away_eco
    r_hold = fsm.evaluate(
        now=t0 + timedelta(minutes=12), weighted_temp=19.72, target_temp=19.8,
        indoor_slope_c_per_h=-0.40, outdoor_temp=9.3, forecast_temp_2h=9.3,
        resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=36.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS, occupancy_mode="away_eco",
    )
    assert r_hold.status.state == "standby_coast"
    assert r_hold.status.predictive_wake_triggered is False

    # Steep cooling slope (-0.80°C/h reaching 19.65°C within 10m) MUST predictive_wake
    r_pred = fsm.evaluate(
        now=t0 + timedelta(minutes=14), weighted_temp=19.75, target_temp=19.8,
        indoor_slope_c_per_h=-0.80, outdoor_temp=9.3, forecast_temp_2h=9.3,
        resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=35.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS, occupancy_mode="away_eco",
    )
    assert r_pred.status.state == "active_burn"
    assert r_pred.status.predictive_wake_triggered is True
    assert "10 分钟" in r_pred.status.reason
    assert r_pred.breakdown.min_active_floor_temp == 67.0
    assert r_pred.breakdown.desired_flow_temp >= 67.0

    # Re-enter standby to verify direct wake line at 19.65°C (= 19.8 - 0.15)
    r_sby2 = fsm.evaluate(
        now=t0 + timedelta(minutes=20), weighted_temp=19.85, target_temp=19.8,
        indoor_slope_c_per_h=0.0, outdoor_temp=9.3, forecast_temp_2h=9.3,
        resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=45.0, flow_setpoint=67.0),
        climate_attrs=CLIMATE_ATTRS, occupancy_mode="away_eco",
    )
    assert r_sby2.status.state == "standby_coast"

    r_wake = fsm.evaluate(
        now=t0 + timedelta(minutes=30), weighted_temp=19.65, target_temp=19.8,
        indoor_slope_c_per_h=-0.2, outdoor_temp=9.3, forecast_temp_2h=9.3,
        resolved=resolved, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=34.0, flow_setpoint=30.0),
        climate_attrs=CLIMATE_ATTRS, occupancy_mode="away_eco",
    )
    assert r_wake.status.state == "active_burn"
    assert r_wake.status.predictive_wake_triggered is False
    assert r_wake.breakdown.min_active_floor_temp == 67.0
    assert r_wake.breakdown.desired_flow_temp >= 67.0

    # Sustained stall at 67°C escalates up to 70.0°C max_flow_temp
    r_esc = None
    for m in range(1, 96):
        r_esc = fsm.evaluate(
            now=t0 + timedelta(minutes=30 + m), weighted_temp=19.62, target_temp=19.8,
            indoor_slope_c_per_h=0.0, outdoor_temp=9.3, forecast_temp_2h=9.3,
            resolved=resolved, entities=ENTITIES,
            boiler=BoilerStatus(burning=False, burn_status_code=8, s08_lockout=True, flow_temp=55.0, flow_setpoint=67.0),
            climate_attrs=CLIMATE_ATTRS, occupancy_mode="away_eco", dt_seconds=60.0,
        )
    assert r_esc is not None
    assert r_esc.breakdown.desired_flow_temp == 70.0


def test_sensor_lag_guard_skips_cooling_and_condensing_restart_uses_upper_deadband():
    """P2-1 & P2-2: 降温或滞留抬温期不触发 BLE 滞后冻结；冷凝炉重启待机使用 upper_deadband(0.18°C)。"""
    assert is_sensor_lag_guard_active(
        arrival_boost_active=False, schedule_phase="steady", sensor_lag_minutes=20.0,
        recent_burn_min=10.0, weighted_temp=20.2, target_temp=20.3,
        indoor_slope_c_per_h=-0.12,
    ) is False
    assert is_sensor_lag_guard_active(
        arrival_boost_active=False, schedule_phase="steady", sensor_lag_minutes=20.0,
        recent_burn_min=10.0, weighted_temp=20.2, target_temp=20.3,
        stall_escalation_active=True,
    ) is False

    cond_res = resolve_control_profile(HeatingSystemProfile(boiler_type="condensing_modulating", comfort_preset="balanced"))
    fsm = ThermalFSM(boiler_type="condensing_modulating")
    r_cold_start = fsm.evaluate(
        now=datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc),
        weighted_temp=20.42,  # +0.12°C (< condensing upper_deadband 0.18°C, > old hardcoded 0.10°C)
        target_temp=20.3, indoor_slope_c_per_h=0.0, outdoor_temp=10.0, forecast_temp_2h=10.0,
        resolved=cond_res, entities=ENTITIES,
        boiler=BoilerStatus(burning=False, flow_temp=42.0, flow_setpoint=45.0),
        climate_attrs=CLIMATE_ATTRS,
    )
    assert r_cold_start.status.state == "active_burn"
