"""Unit tests for v4.2.0-beta.1 pulse boost and radiator-fan synergy engine."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.controller import DualLoopController
from app.database import BEIJING_TZ, Database
from app.discovery import scan_entities
from app.engine import HeatingEngine
from app.fusion import is_approaching_preheat
from app.guard import AntiShortCycleGuard, is_sensor_lag_guard_active
from app.main import create_app
from app.models import (
    AppConfig,
    BetaBoosterConfig,
    BoilerStatus,
    ControllerParams,
    EntityBinding,
    ManualOverride,
    ScheduleBlock,
)
from app.radiator_fan import (
    FAN_SWITCH_COOLDOWN_SEC,
    PUMP_OFF_SCAVENGE_MAX_SEC,
    RadiatorFanController,
    is_in_quiet_hours,
    snap_fan_speed,
)


def _mock_fan_state(
    entity_id: str = "fan.zhimi_mock_za1_s_2_fan",
    on: bool = False,
    pct: int = 0,
    step: int = 25,
    supported_features: int = 1,
) -> Dict[str, Any]:
    return {
        "entity_id": entity_id,
        "state": "on" if on else "off",
        "attributes": {
            "friendly_name": "客厅小米风扇",
            "percentage": pct if on else 0,
            "percentage_step": step,
            "supported_features": supported_features,
            "preset_modes": ["直吹风", "自然风"],
        },
    }


def _cfg(**overrides: Any) -> BetaBoosterConfig:
    base = dict(
        enabled=True,
        fan_enabled=True,
        fan_entity="fan.zhimi_mock_za1_s_2_fan",
        normal_speed_pct=25,
        boost_speed_pct=50,
        preheat_unoccupied_speed_pct=75,
        fan_on_flow_temp=46.0,
        fan_off_flow_temp=40.0,
        quiet_hours_enabled=True,
        quiet_start="22:00",
        quiet_end="07:00",
        allow_in_eco=True,
    )
    base.update(overrides)
    return BetaBoosterConfig(**base)


def test_beta_config_validation_and_backward_compat():
    default_cfg = AppConfig.model_validate({})
    assert default_cfg.beta_booster.enabled is False
    assert default_cfg.beta_booster.normal_speed_pct == 25
    assert default_cfg.beta_booster.boost_speed_pct == 50
    assert default_cfg.beta_booster.preheat_unoccupied_speed_pct == 75
    assert default_cfg.beta_booster.fan_off_flow_temp == 38.0
    assert default_cfg.beta_booster.fan_low_flow_confirm_sec == 150
    assert default_cfg.beta_booster.daytime_soft_maintain_enabled is False
    assert default_cfg.beta_booster.fan_assist_flow_offset_c == 0.0
    assert default_cfg.beta_booster.high_speed_deficit_c == 0.28

    # Unknown future fields are ignored for safe rollback compatibility
    compat_cfg = AppConfig.model_validate({"beta_booster": {"enabled": False, "future_flag": 123}})
    assert compat_cfg.beta_booster.enabled is False

    with pytest.raises(ValueError):
        BetaBoosterConfig(fan_on_flow_temp=44.0, fan_off_flow_temp=44.0)
    with pytest.raises(ValueError):
        BetaBoosterConfig(fan_on_flow_temp=40.0, fan_off_flow_temp=46.0)
    with pytest.raises(ValueError):
        BetaBoosterConfig(quiet_start="25:00")
    with pytest.raises(ValueError):
        BetaBoosterConfig(quiet_end="7:00")


def test_quiet_hours_midnight_wrap():
    assert is_in_quiet_hours(datetime(2026, 12, 21, 22, 0, tzinfo=BEIJING_TZ), "22:00", "07:00") is True
    assert is_in_quiet_hours(datetime(2026, 12, 22, 2, 30, tzinfo=BEIJING_TZ), "22:00", "07:00") is True
    assert is_in_quiet_hours(datetime(2026, 12, 22, 6, 59, tzinfo=BEIJING_TZ), "22:00", "07:00") is True
    assert is_in_quiet_hours(datetime(2026, 12, 22, 7, 0, tzinfo=BEIJING_TZ), "22:00", "07:00") is False
    assert is_in_quiet_hours(datetime(2026, 12, 21, 16, 30, tzinfo=BEIJING_TZ), "22:00", "07:00") is False
    # Same-day window
    assert is_in_quiet_hours(datetime(2026, 12, 21, 13, 30, tzinfo=BEIJING_TZ), "13:00", "15:00") is True
    assert is_in_quiet_hours(datetime(2026, 12, 21, 15, 0, tzinfo=BEIJING_TZ), "13:00", "15:00") is False


def test_four_gear_snapping_and_switch_adaptation():
    # 1-4 gear discrete fan (percentage_step=25)
    attrs = {"percentage_step": 25, "supported_features": 1, "percentage": 0}
    assert snap_fan_speed(1, attrs, "fan") == (25, "1档 (25%)", 25.0, True)
    assert snap_fan_speed(25, attrs, "fan") == (25, "1档 (25%)", 25.0, True)
    assert snap_fan_speed(45, attrs, "fan") == (50, "2档 (50%)", 25.0, True)
    assert snap_fan_speed(70, attrs, "fan") == (75, "3档 (75%)", 25.0, True)
    assert snap_fan_speed(95, attrs, "fan") == (100, "4档 (100%)", 25.0, True)

    # Smart plug switch
    assert snap_fan_speed(50, {}, "switch") == (100, "开关 ON", None, False)
    # Fan entity without percentage feature
    assert snap_fan_speed(50, {"supported_features": 0}, "fan") == (100, "开关 ON", None, False)
    # Stepless fan (1% step)
    assert snap_fan_speed(43, {"percentage_step": 1, "supported_features": 1}, "fan") == (43, "43%", 1.0, True)


def test_hysteresis_scavenge_and_post_dhw_stagnant_guard():
    ctrl = RadiatorFanController()
    cfg = _cfg()
    t0 = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)
    t0_local = t0.astimezone(BEIJING_TZ)  # 16:00

    # Cold climb inside 40..46°C band must stay OFF (no early cold blowing)
    st, cmd, em = ctrl.evaluate(
        now_utc=t0,
        now_local=t0_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=43.0, return_temp=38.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st.state == "idle_silent" and st.target_speed_pct == 0 and cmd is None and em is False

    # Post-DHW stagnant S.8 lockout (53.5/55.5°C, pump stopped) must NOT false-start fan
    st, cmd, _ = ctrl.evaluate(
        now_utc=t0 + timedelta(minutes=1),
        now_local=(t0 + timedelta(minutes=1)).astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, dhw_active=False, s08_lockout=True, burn_status_code=8, flow_temp=53.5, return_temp=55.5, pump_running=False),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st.state == "idle_silent" and cmd is None

    # Also block when pump_running is None and flow <= return + 1.5°C
    st, cmd, _ = ctrl.evaluate(
        now_utc=t0 + timedelta(minutes=2),
        now_local=(t0 + timedelta(minutes=2)).astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, dhw_active=False, flow_temp=53.5, return_temp=55.5, pump_running=None),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st.state == "idle_silent" and cmd is None

    # Real CH burn reaching 46.5°C with pulse boost turns ON to 2档 (50%) via fan.turn_on
    t_on = t0 + timedelta(minutes=3)
    st, cmd, _ = ctrl.evaluate(
        now_utc=t_on,
        now_local=t_on.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=46.5, return_temp=40.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=True,
    )
    assert st.state == "pulse_boost"
    assert st.target_speed_pct == 50
    assert st.gear_label == "2档 (50%)"
    assert cmd is not None and cmd["service"] == "turn_on" and cmd["payload"]["percentage"] == 50
    assert ctrl.is_actively_assisting is True
    ctrl.mark_dispatched(t_on, True, 50, st.reason)

    # Matching HA state -> deduplicated (no duplicate command)
    st_dup, cmd_dup, _ = ctrl.evaluate(
        now_utc=t_on + timedelta(seconds=10),
        now_local=(t_on + timedelta(seconds=10)).astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=49.0, return_temp=42.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=True,
    )
    assert st_dup.state == "pulse_boost" and cmd_dup is None

    # Flame off into S.07 scavenge band (43°C) within 240s dwell -> holds 2档 (50%) without flapping
    t_scav = t_on + timedelta(seconds=20)
    st_scav, cmd_scav, _ = ctrl.evaluate(
        now_utc=t_scav,
        now_local=t_scav.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=43.0, return_temp=41.0, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=True,
    )
    assert st_scav.state == "scavenge" and st_scav.target_speed_pct == 50 and cmd_scav is None

    # After 240s dwell from t_scav (+20s) + 180s gear-change cooldown -> fan.set_percentage to 1档 (25%)
    t_scav2 = t_on + timedelta(seconds=265)
    st_scav2, cmd_scav2, _ = ctrl.evaluate(
        now_utc=t_scav2,
        now_local=t_scav2.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=43.0, return_temp=41.0, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=True,
    )
    assert cmd_scav2 is not None and cmd_scav2["service"] == "set_percentage" and cmd_scav2["payload"]["percentage"] == 25
    ctrl.mark_dispatched(t_scav2, True, 25, st_scav2.reason, is_gear_change=True)

    # Pump stops for 3 min even at 48°C -> emergency OFF bypasses cooldown
    t_pump0 = t_scav2 + timedelta(seconds=5)
    ctrl.evaluate(
        now_utc=t_pump0,
        now_local=t_pump0.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, flow_temp=48.0, return_temp=47.0, pump_running=False),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=25),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=True,
    )
    t_pump_exp = t_pump0 + timedelta(seconds=PUMP_OFF_SCAVENGE_MAX_SEC)
    st_exp, cmd_exp, em_exp = ctrl.evaluate(
        now_utc=t_pump_exp,
        now_local=t_pump_exp.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, flow_temp=48.0, return_temp=47.0, pump_running=False),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=25),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=True,
    )
    assert st_exp.state == "deep_sleep" and em_exp is True
    assert cmd_exp is not None and cmd_exp["service"] == "turn_off"


@pytest.mark.parametrize(
    "case_name,boiler_kw,guard_state,phase,open_win,local_hour",
    [
        ("dhw", dict(burning=False, dhw_active=True, flow_temp=58.0, pump_running=True), "idle", "steady", False, 16),
        ("cold_water", dict(burning=False, flow_temp=40.0, pump_running=True), "idle", "steady", False, 16),
        ("open_window", dict(burning=True, flow_temp=65.0, pump_running=True), "burning", "steady", True, 16),
        ("quiet_hours", dict(burning=True, flow_temp=65.0, pump_running=True), "burning", "steady", False, 23),
        ("deadband_hold", dict(burning=False, flow_temp=52.0, pump_running=True), "deadband_hold", "steady", False, 16),
    ],
)
def test_emergency_off_bypasses_45s_cooldown(case_name, boiler_kw, guard_state, phase, open_win, local_hour):
    ctrl = RadiatorFanController()
    cfg = _cfg()
    t0_local = datetime(2026, 12, 21, 16, 0, tzinfo=BEIJING_TZ)
    t0 = t0_local.astimezone(timezone.utc)
    ctrl.mark_dispatched(t0, True, 50, "init")

    t1_local = datetime(2026, 12, 21, local_hour, 0, tzinfo=BEIJING_TZ)
    t1 = t0 + timedelta(seconds=5) if local_hour == 16 else t1_local.astimezone(timezone.utc)
    if local_hour != 16:
        ctrl.mark_dispatched(t1 - timedelta(seconds=5), True, 50, "just switched")

    st, cmd, em = ctrl.evaluate(
        now_utc=t1,
        now_local=t1_local,
        cfg=cfg,
        boiler=BoilerStatus(**boiler_kw),
        guard_state=guard_state,
        schedule_phase=phase,
        commute_state="normal",
        home_occupied=True,
        any_open_window=open_win,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st.state == "deep_sleep", case_name
    assert em is True, case_name
    assert cmd is not None and cmd["service"] == "turn_off", case_name


def test_unoccupied_preheat_selects_gear_3():
    ctrl = RadiatorFanController()
    cfg = _cfg()
    t0_local = datetime(2026, 12, 21, 17, 30, tzinfo=BEIJING_TZ)
    st, cmd, _ = ctrl.evaluate(
        now_utc=t0_local.astimezone(timezone.utc),
        now_local=t0_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=60.0, return_temp=52.0, pump_running=True),
        guard_state="burning",
        schedule_phase="preheat",
        commute_state="preheating_home",
        home_occupied=False,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=True,
    )
    assert st.state == "pulse_boost"
    assert st.target_speed_pct == 75
    assert st.gear_label == "3档 (75%)"
    assert cmd is not None and cmd["payload"]["percentage"] == 75


def test_pulse_boost_kd_attenuation_and_suppress_lag_hold():
    params = ControllerParams(max_flow_temp=70.0, curve_intercept=40.5, curve_slope=1.1, kp=8.0, kd=6.0)
    entities = EntityBinding(climate_entity="climate.mock_boiler")
    boiler = BoilerStatus(flow_temp=60.0, climate_target_temp=60.0)
    attrs = {"min_temp": 30.0, "max_temp": 70.0, "target_temp_step": 0.5}

    c_base = DualLoopController()
    bd_base, _ = c_base.compute(
        weighted_temp=20.0,
        target_temp=20.3,
        indoor_slope_c_per_h=0.64,
        outdoor_temp=7.8,
        forecast_temp_2h=7.8,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=attrs,
        allow_integral=False,
    )

    c_beta = DualLoopController()
    bd_beta, _ = c_beta.compute(
        weighted_temp=20.0,
        target_temp=20.3,
        indoor_slope_c_per_h=0.64,
        outdoor_temp=7.8,
        forecast_temp_2h=7.8,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=attrs,
        allow_integral=False,
        pulse_boost_c=3.5,
        fan_assisting=True,
    )
    # Kd brake attenuated by 0.5x while approaching target under forced convection
    assert abs(bd_beta.d_term - bd_base.d_term * 0.5) < 0.05
    # Pulse boost raises flow setpoint but respects max_flow_temp hard cap
    assert bd_beta.desired_flow_temp > bd_base.desired_flow_temp
    assert bd_beta.desired_flow_temp <= 70.0

    # Lag guard suppressed when fan actively assists
    assert (
        is_sensor_lag_guard_active(
            arrival_boost_active=False,
            schedule_phase="steady",
            sensor_lag_minutes=14.0,
            recent_burn_min=8.0,
            weighted_temp=20.24,
            target_temp=20.3,
            suppress_lag_hold=False,
        )
        is True
    )
    assert (
        is_sensor_lag_guard_active(
            arrival_boost_active=False,
            schedule_phase="steady",
            sensor_lag_minutes=14.0,
            recent_burn_min=8.0,
            weighted_temp=20.24,
            target_temp=20.3,
            suppress_lag_hold=True,
        )
        is False
    )

    # Guard evaluate must not trigger synthetic lag_hold when suppress_lag_hold=True
    g = AntiShortCycleGuard()
    now = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    g._burn_history.append((now - timedelta(minutes=8), 30.0))
    for i in range(1, 16):
        g._burn_history.append((now - timedelta(minutes=8) + timedelta(seconds=30 * i), 30.0))
    st_g, _send, _cmd = g.evaluate(
        now=now,
        weighted_temp=20.24,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=50.0,
        breakdown=bd_beta,
        command_spec={"domain": "climate", "service": "set_temperature", "entity_id": "climate.mock_boiler", "value": 68.0, "payload": {"entity_id": "climate.mock_boiler", "temperature": 68.0}},
        params=params,
        sensor_lag_minutes=14.0,
        indoor_slope_c_per_h=0.2,
        suppress_lag_hold=True,
    )
    assert st_g.state != "deadband_hold"
    assert st_g.sensor_lag_guard_active is False


def test_discovery_fan_candidates_filtering():
    states = [
        {
            "entity_id": "fan.zhimi_mock_za1_s_2_fan",
            "state": "off",
            "attributes": {"friendly_name": "客厅小米风扇", "percentage_step": 25, "supported_features": 1},
        },
        {
            "entity_id": "fan.xiaomi_air_purifier",
            "state": "on",
            "attributes": {"friendly_name": "客厅空气净化器", "percentage_step": 10},
        },
        {
            "entity_id": "fan.fresh_air_system",
            "state": "on",
            "attributes": {"friendly_name": "全屋新风机"},
        },
        {
            "entity_id": "switch.radiator_booster_plug",
            "state": "off",
            "attributes": {"friendly_name": "暖气片增效风扇插座"},
        },
        {
            "entity_id": "switch.zhimi_mock_buzzer",
            "state": "on",
            "attributes": {"friendly_name": "风扇提示音"},
        },
        {
            "entity_id": "switch.zhimi_mock_led",
            "state": "on",
            "attributes": {"friendly_name": "风扇指示灯"},
        },
        {
            "entity_id": "switch.zhimi_mock_child_lock",
            "state": "off",
            "attributes": {"friendly_name": "风扇童锁"},
        },
    ]
    res = scan_entities(states)
    ids = [c.entity_id for c in res.fan_candidates]
    assert ids == ["fan.zhimi_mock_za1_s_2_fan", "switch.radiator_booster_plug"]
    assert res.fan_candidates[0].step == 25.0
    assert res.fan_candidates[0].attributes.get("percentage_step") == 25


def test_beta_booster_api_rollback_shadow_and_test_mode(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SMARTHEAT_DB_PATH", str(tmp_path / "beta.db"))
    app = create_app(start_background=False)
    client = TestClient(app)
    engine: HeatingEngine = app.state.engine

    # Default disabled parity
    cfg_resp = client.get("/api/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["beta_booster"]["enabled"] is False
    snap = client.get("/api/status").json()
    assert snap["beta_booster_status"]["active"] is False
    assert snap["beta_booster_status"]["state"] == "disabled"

    # Discovery finds DemoSimulator virtual fan
    disc = client.get("/api/discovery/scan").json()
    fan_ids = [c["entity_id"] for c in disc["fan_candidates"]]
    assert "fan.xiaomi_living_room_radiator_fan" in fan_ids

    # Track HA service calls
    calls: List[tuple] = []
    orig_call = engine.ha_client.call_service

    async def spy_call(domain: str, service: str, data: Dict[str, Any]) -> bool:
        calls.append((domain, service, dict(data)))
        return await orig_call(domain, service, data)

    engine.ha_client.call_service = spy_call  # type: ignore[method-assign]

    # Manual 15s test works EVEN while Beta is disabled!
    t_start = client.post(
        "/api/beta-booster/test",
        json={"action": "start", "fan_entity": "fan.xiaomi_living_room_radiator_fan", "speed_pct": 45, "duration_sec": 15},
    )
    assert t_start.status_code == 200
    body = t_start.json()
    assert body["ok"] is True
    assert body["speed_pct"] == 50
    assert body["gear_label"] == "2档 (50%)"
    assert any(c[0] == "fan" and c[1] == "turn_on" and c[2]["percentage"] == 50 for c in calls)

    t_stop = client.post(
        "/api/beta-booster/test",
        json={"action": "stop", "fan_entity": "fan.xiaomi_living_room_radiator_fan"},
    )
    assert t_stop.status_code == 200
    assert any(c[0] == "fan" and c[1] == "turn_off" for c in calls)

    # Enable Beta in shadow mode -> logs once without spamming duplicates
    calls.clear()
    en_resp = client.put(
        "/api/config/beta-booster",
        json={
            "enabled": True,
            "fan_enabled": True,
            "fan_entity": "fan.xiaomi_living_room_radiator_fan",
            "quiet_hours_enabled": False,
            "fan_on_flow_temp": 40.0,
            "fan_off_flow_temp": 35.0,
        },
    )
    assert en_resp.status_code == 200
    assert en_resp.json()["beta_booster"]["enabled"] is True
    assert not any(c[0] == "fan" for c in calls)  # shadow mode never sends live fan calls
    actions_1 = [a for a in client.get("/api/actions?limit=50").json()["items"] if a["driver_mode"] == "radiator_fan"]
    cnt_1 = len(actions_1)
    asyncio.run(engine.step_once(force_telemetry=False))
    actions_2 = [a for a in client.get("/api/actions?limit=50").json()["items"] if a["driver_mode"] == "radiator_fan"]
    assert len(actions_2) == cnt_1  # shadow dedup prevents 30s spam

    # One-click hot rollback (True -> False) sends immediate turn_off
    calls.clear()
    rb_resp = client.put(
        "/api/config/beta-booster",
        json={"enabled": False, "fan_entity": "fan.xiaomi_living_room_radiator_fan"},
    )
    assert rb_resp.status_code == 200
    assert rb_resp.json()["beta_booster"]["enabled"] is False
    assert any(c[0] == "fan" and c[1] == "turn_off" and c[2]["entity_id"] == "fan.xiaomi_living_room_radiator_fan" for c in calls)
    assert client.get("/api/status").json()["beta_booster_status"]["state"] == "disabled"


def test_default_disabled_switch_entity_service_call(tmp_path: Path):
    ctrl = RadiatorFanController()
    cfg = _cfg(fan_entity="switch.radiator_plug")
    t0_local = datetime(2026, 12, 21, 16, 0, tzinfo=BEIJING_TZ)
    st, cmd, _ = ctrl.evaluate(
        now_utc=t0_local.astimezone(timezone.utc),
        now_local=t0_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=55.0, return_temp=48.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj={"entity_id": "switch.radiator_plug", "state": "off", "attributes": {}},
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st.gear_label == "开关 ON"
    assert cmd == {
        "domain": "switch",
        "service": "turn_on",
        "entity_id": "switch.radiator_plug",
        "payload": {"entity_id": "switch.radiator_plug"},
    }


def test_v420_ws_self_cancellation_regression(tmp_path: Path, monkeypatch):
    """Simulates HA echoing fan state_changed mid-call_service; must NOT cancel or drop action log."""
    monkeypatch.setenv("SMARTHEAT_DB_PATH", str(tmp_path / "ws_race.db"))

    async def _run() -> None:
        db = Database(db_path=tmp_path / "ws_race.db")
        engine = HeatingEngine(db=db, loop_interval_sec=30)
        engine.config.ha.control_mode = "active"
        engine.config.beta_booster = _cfg(
            enabled=True,
            fan_enabled=True,
            fan_entity="fan.xiaomi_living_room_radiator_fan",
            quiet_hours_enabled=False,
            fan_on_flow_temp=40.0,
            fan_off_flow_temp=35.0,
        )
        engine.config.entities.flow_temp_sensor = "sensor.vaillant_flow_temperature"
        db.save_config(engine.config)

        orig_call = engine.ha_client.call_service
        saw_fan_turn_on = False

        async def racing_call(domain: str, service: str, data: Dict[str, Any]) -> bool:
            nonlocal saw_fan_turn_on
            if domain == "fan" and service == "turn_on":
                saw_fan_turn_on = True
                # Simulate HA pushing state_changed BEFORE the HTTP POST finishes returning
                engine._on_ha_entity_state_changed(
                    data["entity_id"],
                    {"entity_id": data["entity_id"], "state": "off"},
                    {"entity_id": data["entity_id"], "state": "on"},
                )
                engine._on_ha_entity_state_changed(
                    "sensor.vaillant_flow_temperature",
                    {"entity_id": "sensor.vaillant_flow_temperature", "state": "45.0"},
                    {"entity_id": "sensor.vaillant_flow_temperature", "state": "48.0"},
                )
                await asyncio.sleep(0.02)
            return await orig_call(domain, service, data)

        engine.ha_client.call_service = racing_call  # type: ignore[method-assign]
        engine._launch_debounced_step()
        assert engine._debounce_step_task is not None
        await engine._debounce_step_task
        assert saw_fan_turn_on is True
        fan_logs = [a for a in db.query_actions(limit=50) if a["driver_mode"] == "radiator_fan"]
        assert any(a["service"] == "fan.turn_on" and a["applied"] is True for a in fan_logs)
        assert engine._latest_snapshot is not None
        assert engine._latest_snapshot.beta_booster_status is not None
        assert engine._latest_snapshot.beta_booster_status.last_command_at is not None
        await engine.stop()

    asyncio.run(_run())


def test_v420_daytime_soft_maintain_and_overshoot_ceiling():
    params = ControllerParams(max_flow_temp=70.0, min_flow_temp=44.0, standby_flow_temp=30.0, hysteresis_c=0.12)
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.mock_boiler")
    boiler = BoilerStatus(flow_temp=60.0, climate_target_temp=60.0)
    attrs = {"min_temp": 30.0, "max_temp": 70.0, "target_temp_step": 0.5}
    g = AntiShortCycleGuard()
    now = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)  # 12:00 BJT
    base_cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.mock_boiler",
        "value": 64.0,
        "payload": {"entity_id": "climate.mock_boiler", "temperature": 64.0},
    }

    bd, _ = ctrl.compute(
        weighted_temp=20.42,
        target_temp=20.3,
        indoor_slope_c_per_h=0.2,
        outdoor_temp=5.0,
        forecast_temp_2h=5.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=attrs,
    )
    # 1) +0.12°C enters soft maintain (NOT 30°C standby)
    st1, _s1, cmd1 = g.evaluate(
        now=now,
        weighted_temp=20.42,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=55.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        daytime_soft_maintain_enabled=True,
        daytime_overshoot_cut_c=0.30,
        daytime_maintain_flow_drop_c=10.0,
        daytime_maintain_min_flow_c=48.0,
        daytime_maintain_max_flow_c=56.0,
    )
    assert st1.state == "idle"
    assert st1.soft_maintain_active is True
    assert st1.soft_maintain_flow_temp is not None
    assert 48.0 <= st1.soft_maintain_flow_temp <= 56.0
    assert cmd1["value"] == st1.soft_maintain_flow_temp

    # 2) +0.30°C genuine overshoot triggers hard 30°C deadband_hold
    st2, _s2, cmd2 = g.evaluate(
        now=now + timedelta(minutes=2),
        weighted_temp=20.60,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=55.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        daytime_soft_maintain_enabled=True,
    )
    assert st2.state == "deadband_hold"
    assert st2.soft_maintain_active is False
    assert cmd2["value"] == 30.0

    # 3) Falling back to 20.32°C (+0.02°C) steps down to soft maintain instead of plunging
    st3, _s3, cmd3 = g.evaluate(
        now=now + timedelta(minutes=10),
        weighted_temp=20.32,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=42.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        daytime_soft_maintain_enabled=True,
    )
    assert st3.state == "idle"
    assert st3.soft_maintain_active is True
    assert 48.0 <= cmd3["value"] <= 56.0

    # 4) Dropping to 20.18°C exits soft maintain to full heating
    st4, _s4, _cmd4 = g.evaluate(
        now=now + timedelta(minutes=20),
        weighted_temp=20.18,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=42.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        daytime_soft_maintain_enabled=True,
    )
    assert st4.state == "idle"
    assert st4.soft_maintain_active is False


def test_v420_staged_flow_offsets_and_ramp_down_fan_synergy():
    params = ControllerParams(max_flow_temp=70.0, min_flow_temp=44.0, curve_intercept=40.5, curve_slope=1.1, kp=3.2, kd=2.92)
    entities = EntityBinding(climate_entity="climate.mock_boiler")
    boiler = BoilerStatus(flow_temp=60.0, climate_target_temp=60.0)
    attrs = {"min_temp": 30.0, "max_temp": 70.0, "target_temp_step": 0.5}

    c_base = DualLoopController()
    bd_base, _ = c_base.compute(20.1, 20.3, 0.0, 5.0, 5.0, params, entities, boiler, attrs, allow_integral=False)
    c_neg = DualLoopController()
    bd_neg, _ = c_neg.compute(20.1, 20.3, 0.0, 5.0, 5.0, params, entities, boiler, attrs, allow_integral=False, flow_offset_c=-4.0, fan_assisting=True)
    assert bd_neg.desired_flow_temp < bd_base.desired_flow_temp

    # Positive pulse strictly forbidden during ramp_down; negative fan offset allowed
    c_r_pos = DualLoopController()
    bd_r_pos, _ = c_r_pos.compute(20.0, 20.1, 0.0, 5.0, 5.0, params, entities, boiler, attrs, allow_integral=False, schedule_phase="ramp_down", flow_offset_c=3.5)
    c_r_zero = DualLoopController()
    bd_r_zero, _ = c_r_zero.compute(20.0, 20.1, 0.0, 5.0, 5.0, params, entities, boiler, attrs, allow_integral=False, schedule_phase="ramp_down", flow_offset_c=0.0)
    c_r_neg = DualLoopController()
    bd_r_neg, _ = c_r_neg.compute(20.0, 20.1, 0.0, 5.0, 5.0, params, entities, boiler, attrs, allow_integral=False, schedule_phase="ramp_down", flow_offset_c=-5.0, fan_assisting=True)
    assert abs(bd_r_pos.desired_flow_temp - bd_r_zero.desired_flow_temp) < 1e-6
    assert bd_r_neg.desired_flow_temp < bd_r_zero.desired_flow_temp

    # Soft maintain bleeds positive integral rather than winding up
    c_int = DualLoopController()
    c_int._integral = 1.0
    c_int.compute(20.2, 20.3, 0.0, 5.0, 5.0, params, entities, boiler, attrs, dt_seconds=360.0, allow_integral=True, soft_maintain_active=True)
    assert c_int._integral < 1.0

    # Bedtime ramp_down runs 1档 gently while boiler actively burns (NOT hard-stopped!)
    fan_ctrl = RadiatorFanController()
    t_local = datetime(2026, 12, 21, 23, 0, tzinfo=BEIJING_TZ)
    st, cmd, em = fan_ctrl.evaluate(
        now_utc=t_local.astimezone(timezone.utc),
        now_local=t_local,
        cfg=_cfg(quiet_hours_enabled=False),
        boiler=BoilerStatus(burning=True, flow_temp=60.0, return_temp=54.0, pump_running=True),
        guard_state="burning",
        schedule_phase="ramp_down",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=True,
        deficit_c=0.1,
        night_schedule_active=True,
        flow_offset_c=-5.0,
    )
    assert em is False and st.state == "pulse_boost"
    assert st.target_speed_pct == 25 and st.gear_label == "1档 (25%)"
    assert cmd is not None and cmd["service"] == "turn_on"


def test_v420_three_gear_occupied_staging_night_cap_and_anti_flap():
    ctrl = RadiatorFanController()
    t0_local = datetime(2026, 12, 22, 8, 0, tzinfo=BEIJING_TZ)
    t0 = t0_local.astimezone(timezone.utc)

    # Occupied large deficit >= 0.40°C -> 3档 (75%)
    st3, cmd3, _ = ctrl.evaluate(
        now_utc=t0,
        now_local=t0_local,
        cfg=_cfg(allow_occupied_high_speed=True),
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=61.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
        deficit_c=0.45,
        night_schedule_active=False,
    )
    assert st3.target_speed_pct == 75 and st3.gear_label == "3档 (75%)"
    assert cmd3 is not None and cmd3["payload"]["percentage"] == 75

    # Occupied cap switch disables 3档 -> caps at 2档 (50%)
    st_cap, _, _ = ctrl.evaluate(
        now_utc=t0,
        now_local=t0_local,
        cfg=_cfg(allow_occupied_high_speed=False),
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=61.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
        deficit_c=0.45,
        night_schedule_active=False,
    )
    assert st_cap.target_speed_pct == 50

    # Night steady caps at 2档 (50%)
    t_night = datetime(2026, 12, 22, 2, 0, tzinfo=BEIJING_TZ)
    st_night, _, _ = ctrl.evaluate(
        now_utc=t_night.astimezone(timezone.utc),
        now_local=t_night,
        cfg=_cfg(quiet_hours_enabled=False, allow_occupied_high_speed=True),
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=61.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
        deficit_c=0.55,
        night_schedule_active=True,
    )
    assert st_night.target_speed_pct == 50

    # Anti-flap: brief dip after switching to 2档 holds 2档 for 240s dwell & 180s gear cooldown
    ctrl.mark_dispatched(t0, True, 50, "to 2档", is_gear_change=True)
    t_dip = t0 + timedelta(seconds=60)
    st_hold, cmd_hold, _ = ctrl.evaluate(
        now_utc=t_dip,
        now_local=t_dip.astimezone(BEIJING_TZ),
        cfg=_cfg(gear_downshift_dwell_sec=240, gear_change_cooldown_sec=180),
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=44.0, return_temp=42.0, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=True,
        deficit_c=0.10,
    )
    assert st_hold.target_speed_pct == 50 and cmd_hold is None


def test_v420_night_predictive_wake_and_approaching_preheat():
    schedules = [
        ScheduleBlock(id="day", name="白天", days=[0, 1, 2, 3, 4, 5, 6], start_time="07:30", end_time="22:30", target_temp=20.3, room_weights={}, preheat_enabled=True, max_preheat_minutes=90),
        ScheduleBlock(id="night", name="夜间", days=[0, 1, 2, 3, 4, 5, 6], start_time="22:30", end_time="07:30", target_temp=19.8, room_weights={}, preheat_enabled=False),
    ]
    override = ManualOverride(active=False, target_temp=20.3)
    # At 05:55 with ~0.55°C/h warmup rate (preheat starts at 06:00) -> within 20 min lead -> True
    slow_params = ControllerParams(estimated_warmup_rate_c_per_h=0.55)
    assert is_approaching_preheat(
        datetime(2026, 12, 22, 5, 55, tzinfo=BEIJING_TZ),
        schedules,
        override,
        current_temp=19.8,
        outdoor_temp=2.0,
        params=slow_params,
        lead_minutes=20,
    ) is True
    # Far before preheat (04:30) -> False
    assert is_approaching_preheat(
        datetime(2026, 12, 22, 4, 30, tzinfo=BEIJING_TZ),
        schedules,
        override,
        current_temp=19.8,
        outdoor_temp=2.0,
        params=slow_params,
        lead_minutes=20,
    ) is False
    assert is_sensor_lag_guard_active(
        arrival_boost_active=False,
        schedule_phase="steady",
        sensor_lag_minutes=18.0,
        recent_burn_min=8.0,
        weighted_temp=19.8,
        target_temp=19.8,
        approaching_preheat=True,
    ) is False

    # Night predictive wake triggers before deep trough
    g = AntiShortCycleGuard()
    now = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
    g._in_deadband_hold = True
    g._deadband_hold_since = now - timedelta(minutes=15)
    bd, _ = DualLoopController().compute(19.72, 19.8, -0.5, 2.0, 2.0, ControllerParams(), EntityBinding(climate_entity="climate.mock_boiler"), BoilerStatus())
    st, _send, _cmd = g.evaluate(
        now=now,
        weighted_temp=19.72,
        target_temp=19.8,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec={"domain": "climate", "service": "set_temperature", "entity_id": "climate.mock_boiler", "value": 65.0, "payload": {"entity_id": "climate.mock_boiler", "temperature": 65.0}},
        params=ControllerParams(hysteresis_c=0.12),
        night_schedule_active=True,
        indoor_slope_c_per_h=-0.50,
    )
    assert st.state == "idle"
    assert "夜间休眠预测唤醒" in st.reason


def test_v420_discovery_excludes_smart_plug_subswitches():
    states = [
        {"entity_id": "fan.zhimi_mock_za1_s_2_fan", "state": "off", "attributes": {"friendly_name": "智米风扇", "percentage_step": 25}},
        {"entity_id": "switch.mock_plug_physical_controls_locked_p_7_1", "state": "off", "attributes": {"friendly_name": "智能插座 物理控制锁"}},
        {"entity_id": "switch.mock_plug_on_p_4_1", "state": "on", "attributes": {"friendly_name": "智能插座 充电保护 开关"}},
        {"entity_id": "switch.mock_plug_status_p_5_1", "state": "off", "attributes": {"friendly_name": "智能插座 循环任务"}},
        {"entity_id": "switch.mock_plug_on_p_8_1", "state": "off", "attributes": {"friendly_name": "智能插座 倒计时关闭"}},
        {"entity_id": "switch.mock_plug_on_p_9_1", "state": "off", "attributes": {"friendly_name": "智能插座 最大功率限制"}},
        {"entity_id": "switch.mock_plug_on_p_10_1", "state": "off", "attributes": {"friendly_name": "智能插座 过度用电提醒"}},
        {"entity_id": "switch.radiator_booster_plug", "state": "off", "attributes": {"friendly_name": "暖气片增效插座"}},
    ]
    res = scan_entities(states)
    assert [c.entity_id for c in res.fan_candidates] == [
        "fan.zhimi_mock_za1_s_2_fan",
        "switch.radiator_booster_plug",
    ]


def test_v421_daytime_predictive_wake_from_standby():
    """Daytime 30°C standby wakes early after >=8 min hold when slope <= -0.30°C/h."""
    g = AntiShortCycleGuard()
    now = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)  # 12:00 BJT
    params = ControllerParams(hysteresis_c=0.12)
    bd, _ = DualLoopController().compute(
        20.24, 20.3, -0.40, 6.0, 6.0, params, EntityBinding(climate_entity="climate.mock_boiler"), BoilerStatus()
    )
    base_cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.mock_boiler",
        "value": 66.0,
        "payload": {"entity_id": "climate.mock_boiler", "temperature": 66.0},
    }

    # <8 min hold must NOT wake early
    g._in_deadband_hold = True
    g._deadband_hold_since = now - timedelta(minutes=5)
    st_early, _, _ = g.evaluate(
        now=now,
        weighted_temp=20.24,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        schedule_phase="steady",
        indoor_slope_c_per_h=-0.40,
    )
    assert st_early.state == "deadband_hold"

    # early_coast phase must NOT wake via daytime predictive wake
    g._deadband_hold_since = now - timedelta(minutes=15)
    st_coast, _, _ = g.evaluate(
        now=now,
        weighted_temp=20.24,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        schedule_phase="early_coast",
        coast_floor_temp=19.8,
        indoor_slope_c_per_h=-0.40,
    )
    assert st_coast.state == "deadband_hold"

    # Daytime steady >=8 min hold + slope <= -0.30°C/h predicts 20.24 - 0.10 = 20.14 <= 20.18 -> wake!
    st_wake, _, _ = g.evaluate(
        now=now,
        weighted_temp=20.24,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=base_cmd,
        params=params,
        schedule_phase="steady",
        indoor_slope_c_per_h=-0.40,
    )
    assert st_wake.state == "idle"
    assert "白天休眠预测唤醒" in st_wake.reason


def test_v421_flow_offset_decoupled_from_instant_fan_state(tmp_path: Path, monkeypatch):
    """Static fan_synergy_configured prevents ±4°C / -5°C self-oscillation when fan blinks."""
    monkeypatch.setenv("SMARTHEAT_DB_PATH", str(tmp_path / "offset_decouple.db"))

    async def _run() -> None:
        db = Database(db_path=tmp_path / "offset_decouple.db")
        engine = HeatingEngine(db=db, loop_interval_sec=30)
        engine.config.ha.control_mode = "active"
        engine.config.beta_booster = BetaBoosterConfig(
            enabled=True,
            fan_enabled=True,
            fan_entity="fan.xiaomi_living_room_radiator_fan",
            quiet_hours_enabled=False,
            pulse_deficit_c=0.35,
            ramp_down_fan_flow_offset_c=-5.0,
        )
        assert engine.config.beta_booster.fan_assist_flow_offset_c == 0.0
        engine.config.schedules = [
            ScheduleBlock(
                id="all_day",
                name="全天",
                days=[0, 1, 2, 3, 4, 5, 6],
                start_time="00:00",
                end_time="23:59",
                target_temp=20.3,
                room_weights={},
            )
        ]
        db.save_config(engine.config)

        # Ensure instant fan state is OFF, yet default steady offset stays 0.0°C (no jump on fan toggle)
        engine.fan_controller._active_assist = False
        snap_off = await engine.step_once(force_telemetry=False)
        engine.fan_controller._active_assist = True
        snap_on = await engine.step_once(force_telemetry=False)
        assert snap_off.beta_booster_status is not None and snap_on.beta_booster_status is not None
        assert snap_off.beta_booster_status.flow_offset_c == snap_on.beta_booster_status.flow_offset_c

        # Even during ramp_down with quiet hours OFF, configured fan applies -5.0°C steadily even while fan is OFF
        now_local = datetime.now(timezone.utc).astimezone(BEIJING_TZ)
        cool_start_m = (now_local.hour * 60 + now_local.minute - 10) % 1440
        cool_end_m = (now_local.hour * 60 + now_local.minute + 180) % 1440
        engine.config.schedules = [
            ScheduleBlock(
                id="warm",
                name="白天",
                days=[0, 1, 2, 3, 4, 5, 6],
                start_time=f"{cool_end_m // 60:02d}:{cool_end_m % 60:02d}",
                end_time=f"{cool_start_m // 60:02d}:{cool_start_m % 60:02d}",
                target_temp=20.8,
                room_weights={},
                early_coast_minutes=0,
                ramp_down_minutes=0,
            ),
            ScheduleBlock(
                id="cool",
                name="夜间",
                days=[0, 1, 2, 3, 4, 5, 6],
                start_time=f"{cool_start_m // 60:02d}:{cool_start_m % 60:02d}",
                end_time=f"{cool_end_m // 60:02d}:{cool_end_m % 60:02d}",
                target_temp=19.8,
                room_weights={},
                early_coast_minutes=0,
                ramp_down_minutes=90,
            ),
        ]
        engine.fan_controller._active_assist = False
        snap_rd_off = await engine.step_once(force_telemetry=False)
        engine.fan_controller._active_assist = True
        snap_rd_on = await engine.step_once(force_telemetry=False)
        assert snap_rd_off.schedule_phase == "ramp_down"
        assert snap_rd_off.beta_booster_status is not None and snap_rd_on.beta_booster_status is not None
        assert snap_rd_off.beta_booster_status.flow_offset_c == -5.0
        assert snap_rd_on.beta_booster_status.flow_offset_c == -5.0
        await engine.stop()

    asyncio.run(_run())


def test_v421_low_flow_confirm_prevents_2min_chatter():
    """Single 2-min 37°C dip during circulating CH stays ON; >=150s stops; <=34°C / stopped / DHW cuts in 0s."""
    ctrl = RadiatorFanController()
    cfg = _cfg(fan_off_flow_temp=38.0, fan_low_flow_confirm_sec=150)
    t0_local = datetime(2026, 12, 23, 8, 0, tzinfo=BEIJING_TZ)
    t0 = t0_local.astimezone(timezone.utc)

    # First warm the radiator so _was_heating_on is True
    st0, _, _ = ctrl.evaluate(
        now_utc=t0,
        now_local=t0_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=62.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
    )
    ctrl.mark_dispatched(t0, True, 50, st0.reason)

    # Transient 37.0°C dip with pump running (S.07) -> defer OFF, hold 2档 (no command emitted)
    t_dip = t0 + timedelta(minutes=2)
    st1, cmd1, em1 = ctrl.evaluate(
        now_utc=t_dip,
        now_local=t_dip.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=37.0, return_temp=36.5, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st1.state == "scavenge" and em1 is False and cmd1 is None and st1.target_speed_pct == 50

    # At +120s (<150s) still holds ON without chatter
    t_dip2 = t_dip + timedelta(seconds=120)
    st2, cmd2, em2 = ctrl.evaluate(
        now_utc=t_dip2,
        now_local=t_dip2.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=36.5, return_temp=36.0, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st2.state == "scavenge" and em2 is False and cmd2 is None

    # Rebound resets pending timer
    t_reb = t_dip + timedelta(seconds=130)
    ctrl.evaluate(
        now_utc=t_reb,
        now_local=t_reb.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=52.0, return_temp=48.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert ctrl._low_flow_pending_since is None

    # Sustained dip >=150s -> confirmed OFF
    t_s0 = t_reb + timedelta(seconds=10)
    ctrl.evaluate(
        now_utc=t_s0,
        now_local=t_s0.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=37.0, return_temp=36.5, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    t_s1 = t_s0 + timedelta(seconds=150)
    st_off, cmd_off, em_off = ctrl.evaluate(
        now_utc=t_s1,
        now_local=t_s1.astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=37.0, return_temp=36.5, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st_off.state == "deep_sleep" and em_off is True
    assert cmd_off is not None and cmd_off["service"] == "turn_off"

    # Deep cold (<=34.0°C) cuts off in 0s even when pump runs
    ctrl.evaluate(
        now_utc=t_s1 + timedelta(seconds=10),
        now_local=(t_s1 + timedelta(seconds=10)).astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=60.0, return_temp=54.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
    )
    st_dc, cmd_dc, em_dc = ctrl.evaluate(
        now_utc=t_s1 + timedelta(seconds=15),
        now_local=(t_s1 + timedelta(seconds=15)).astimezone(BEIJING_TZ),
        cfg=cfg,
        boiler=BoilerStatus(burning=False, burn_status_code=7, flow_temp=34.0, return_temp=34.0, pump_running=True),
        guard_state="idle",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=True, pct=50),
        pulse_boost_active=False,
        pulse_boost_c=0.0,
        suppress_lag_hold_active=False,
    )
    assert st_dc.state == "deep_sleep" and em_dc is True
    assert cmd_dc is not None and cmd_dc["service"] == "turn_off"


def test_v421_morning_preheat_allows_gear_3_even_in_night_block():
    """Morning preheat hits 3档 (75%) even while night_schedule_active=True; night steady stays capped at 2档."""
    ctrl = RadiatorFanController()
    cfg = _cfg(quiet_hours_enabled=False, allow_occupied_high_speed=True, high_speed_deficit_c=0.28)
    t_pre_local = datetime(2026, 12, 23, 6, 30, tzinfo=BEIJING_TZ)
    st_pre, cmd_pre, _ = ctrl.evaluate(
        now_utc=t_pre_local.astimezone(timezone.utc),
        now_local=t_pre_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=62.0, pump_running=True),
        guard_state="burning",
        schedule_phase="preheat",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
        deficit_c=0.26,
        night_schedule_active=True,
    )
    assert st_pre.target_speed_pct == 75 and st_pre.gear_label == "3档 (75%)"
    assert cmd_pre is not None and cmd_pre["payload"]["percentage"] == 75

    # Daytime 0.29°C deficit triggers 3档 (default high_speed_deficit_c=0.28)
    t_day_local = datetime(2026, 12, 23, 8, 0, tzinfo=BEIJING_TZ)
    st_day, cmd_day, _ = ctrl.evaluate(
        now_utc=t_day_local.astimezone(timezone.utc),
        now_local=t_day_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=62.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
        deficit_c=0.29,
        night_schedule_active=False,
    )
    assert st_day.target_speed_pct == 75 and cmd_day is not None and cmd_day["payload"]["percentage"] == 75

    # Night steady remains capped at 2档 (50%)
    t_night_local = datetime(2026, 12, 23, 2, 0, tzinfo=BEIJING_TZ)
    st_night, _, _ = ctrl.evaluate(
        now_utc=t_night_local.astimezone(timezone.utc),
        now_local=t_night_local,
        cfg=cfg,
        boiler=BoilerStatus(burning=True, flow_temp=68.0, return_temp=62.0, pump_running=True),
        guard_state="burning",
        schedule_phase="steady",
        commute_state="normal",
        home_occupied=True,
        any_open_window=False,
        fan_state_obj=_mock_fan_state(on=False),
        pulse_boost_active=True,
        pulse_boost_c=3.5,
        suppress_lag_hold_active=False,
        deficit_c=0.55,
        night_schedule_active=True,
    )
    assert st_night.target_speed_pct == 50
