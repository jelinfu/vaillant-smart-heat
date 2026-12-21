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
from app.guard import AntiShortCycleGuard, is_sensor_lag_guard_active
from app.main import create_app
from app.models import (
    AppConfig,
    BetaBoosterConfig,
    BoilerStatus,
    ControllerParams,
    EntityBinding,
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

    # Flame off into S.07 scavenge band (43°C) within 45s cooldown -> throttled speed change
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
    assert st_scav.state == "scavenge" and st_scav.target_speed_pct == 25 and cmd_scav is None

    # After 45s cooldown -> fan.set_percentage to 1档 (25%)
    t_scav2 = t_on + timedelta(seconds=FAN_SWITCH_COOLDOWN_SEC + 2)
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
    ctrl.mark_dispatched(t_scav2, True, 25, st_scav2.reason)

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
        ("early_coast", dict(burning=False, flow_temp=52.0, pump_running=True), "idle", "early_coast", False, 21),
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
