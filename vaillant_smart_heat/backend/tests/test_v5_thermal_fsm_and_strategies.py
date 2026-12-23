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
from app.thermal_fsm import ThermalFSM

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
