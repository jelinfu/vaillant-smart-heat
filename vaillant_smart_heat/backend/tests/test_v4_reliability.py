"""v4.0 industrial reliability, self-healing watchdog, failover, reconciliation & offline resilience tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.controller import DualLoopController
from app.database import Database
from app.engine import HeatingEngine
from app.fusion import SensorFusion
from app.guard import AntiShortCycleGuard
from app.main import create_app
from app.models import (
    BoilerStatus,
    ControllerParams,
    EntityBinding,
    ReliabilityConfig,
    RoomSensorConfig,
    ShiftEvent,
)
from app.reliability import (
    CommandReconciler,
    HeartbeatManager,
    IntegrationWatchdog,
    build_ha_watchdog_blueprint_yaml,
)


def _st(eid: str, val: str, ts: datetime) -> dict:
    return {
        "entity_id": eid,
        "state": val,
        "last_updated": ts.isoformat(),
        "last_reported": ts.isoformat(),
        "attributes": {},
    }


def test_dec14_incident_zero_weight_cold_devices_never_inflate_offline_primary():
    """Exact regression test for 2026-12-14 10:42 incident:
    When primary rooms drop while 0-weight dehumidifier (20.0°C) stays online and 0-weight cold devices
    (fresh air 15.2°C, purifier 17.6°C) were previously dragging down all-room mean, offline primary rooms
    MUST NOT jump +0.64°C to 21.2°C and MUST NOT trigger deadband_hold (30°C).
    """
    fusion = SensorFusion()
    params = ControllerParams(hysteresis_c=0.3, standby_flow_temp=30.0, min_flow_temp=44.0)
    rooms = [
        RoomSensorConfig(id="entryway", name="客厅", temp_entity="sensor.e", default_weight=0.7),
        RoomSensorConfig(id="bedroom", name="卧室", temp_entity="sensor.b", default_weight=0.3),
        RoomSensorConfig(id="mini", name="玄关", temp_entity="sensor.x", default_weight=0.0),
        RoomSensorConfig(id="dehum", name="除湿机", temp_entity="sensor.d", default_weight=0.0),
        RoomSensorConfig(id="m1", name="次卧净化器", temp_entity="sensor.m1", default_weight=0.0),
        RoomSensorConfig(id="v6", name="新风", temp_entity="sensor.v6", default_weight=0.0),
    ]
    weights = {"entryway": 0.7, "bedroom": 0.3, "mini": 0.0, "dehum": 0.0, "m1": 0.0, "v6": 0.0}
    t0 = datetime(2026, 12, 14, 2, 34, tzinfo=timezone.utc)

    # Warm up offsets with 5 normal ticks matching 10:34-10:39
    for i in range(5):
        now = t0 + timedelta(seconds=30 * i)
        states = {
            "sensor.e": _st("sensor.e", "20.6", now),
            "sensor.b": _st("sensor.b", "20.2", now),
            "sensor.x": _st("sensor.x", "19.6", now),
            "sensor.d": _st("sensor.d", "20.0", now),
            "sensor.m1": _st("sensor.m1", "17.6", now),
            "sensor.v6": _st("sensor.v6", "15.2", now),
        }
        wt, _, _ = fusion.compute(now, states, rooms, weights, params, boiler_burning=False, flow_temp=39.0, outdoor_temp=8.0)
        assert wt == 20.48

    # 10:42:51 MIPS disconnect: all 5 Xiaomi sensors unavailable, ONLY 0-weight dehumidifier stays at 20.0°C
    t_drop = t0 + timedelta(minutes=8)
    states_drop = {
        "sensor.e": _st("sensor.e", "unavailable", t_drop),
        "sensor.b": _st("sensor.b", "unavailable", t_drop),
        "sensor.x": _st("sensor.x", "unavailable", t_drop),
        "sensor.d": _st("sensor.d", "20.0", t_drop),
        "sensor.m1": _st("sensor.m1", "unavailable", t_drop),
        "sensor.v6": _st("sensor.v6", "unavailable", t_drop),
    }
    wt_drop, _, rds = fusion.compute(
        t_drop, states_drop, rooms, weights, params, boiler_burning=False, flow_temp=41.5, outdoor_temp=8.0
    )
    by_id = {r.id: r for r in rds}
    assert by_id["entryway"].simulated is True
    assert by_id["bedroom"].simulated is True
    # Must NEVER jump to 21.23°C; must stay bounded near 20.6°C / 20.48°C
    assert by_id["entryway"].temperature <= 20.65
    assert wt_drop is not None and wt_drop < 20.65

    # Even if weighted temp were artificially high while purely simulated, Guard MUST NOT enter deadband_hold
    guard = AntiShortCycleGuard()
    ctrl = DualLoopController()
    ent = EntityBinding(climate_entity="climate.vaillant")
    bd, cmd = ctrl.compute(21.2, 20.5, 0.0, 8.0, 8.0, params, ent, BoilerStatus(), {"min_temp": 30, "max_temp": 75})
    st, _, _ = guard.evaluate(
        now=t_drop,
        weighted_temp=21.2,
        target_temp=20.5,
        boiler_burning=False,
        flow_temp=41.5,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        weighted_from_simulation=True,
    )
    assert st.state != "deadband_hold"
    assert guard.in_deadband_hold is False


def test_backup_sensor_seamless_failover_and_recovery():
    fusion = SensorFusion()
    params = ControllerParams()
    rooms = [
        RoomSensorConfig(
            id="living",
            name="客厅",
            temp_entity="sensor.living_primary",
            backup_temp_entity="sensor.living_backup",
            default_weight=1.0,
        )
    ]
    weights = {"living": 1.0}
    t0 = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)

    # Normal primary online
    wt1, _, rds1 = fusion.compute(
        t0,
        {
            "sensor.living_primary": _st("sensor.living_primary", "20.5", t0),
            "sensor.living_backup": _st("sensor.living_backup", "20.4", t0),
        },
        rooms,
        weights,
        params,
    )
    assert wt1 == 20.5
    assert rds1[0].active_source == "primary"

    # Primary drops -> immediate seamless takeover by backup
    t1 = t0 + timedelta(minutes=1)
    wt2, _, rds2 = fusion.compute(
        t1,
        {
            "sensor.living_primary": _st("sensor.living_primary", "unavailable", t1),
            "sensor.living_backup": _st("sensor.living_backup", "19.9", t1),
        },
        rooms,
        weights,
        params,
    )
    assert rds2[0].active_source == "backup"
    assert rds2[0].simulated is False
    assert wt2 is not None and 19.8 <= wt2 <= 20.6

    # Primary returns: 1st sample stays on backup (2-sample debounce), 2nd sample returns to primary
    t2 = t1 + timedelta(seconds=30)
    _, _, rds3 = fusion.compute(
        t2,
        {
            "sensor.living_primary": _st("sensor.living_primary", "20.0", t2),
            "sensor.living_backup": _st("sensor.living_backup", "19.9", t2),
        },
        rooms,
        weights,
        params,
    )
    assert rds3[0].active_source == "backup"

    t3 = t2 + timedelta(seconds=30)
    _, _, rds4 = fusion.compute(
        t3,
        {
            "sensor.living_primary": _st("sensor.living_primary", "20.0", t3),
            "sensor.living_backup": _st("sensor.living_backup", "19.9", t3),
        },
        rooms,
        weights,
        params,
    )
    assert rds4[0].active_source == "primary"


def test_watchdog_cohort_freeze_reload_cooldown_breaker_and_open_loop_failsafe():
    wd = IntegrationWatchdog()
    cfg = ReliabilityConfig(
        auto_reload_sensors=True,
        sensor_freeze_minutes=45,
        reload_cooldown_minutes=30,
        reload_max_per_24h=3,
    )
    t0 = datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc)

    # 1) Steady non-contradiction at 50 min -> NO false reload
    d_steady = wd.evaluate(
        now=t0,
        cfg=cfg,
        cohort_silence_min=50,
        all_primary_unavail=False,
        all_primary_simulated=False,
        primary_entities=["sensor.e", "sensor.b"],
        backup_room_names=[],
        in_deadband_hold=False,
        flow_temp=42.0,
        recent_burn_min=5.0,
        gateway_offline=False,
        boiler_entity="climate.vaillant",
    )
    assert d_steady.reload_targets == []
    assert d_steady.open_loop_failsafe is False

    # 2) Deadband hold + cold radiator (<33°C) + 46 min cohort silence -> triggers HA reload!
    d_freeze = wd.evaluate(
        now=t0 + timedelta(minutes=1),
        cfg=cfg,
        cohort_silence_min=46,
        all_primary_unavail=False,
        all_primary_simulated=False,
        primary_entities=["sensor.e", "sensor.b"],
        backup_room_names=[],
        in_deadband_hold=True,
        flow_temp=28.5,
        recent_burn_min=0.0,
        gateway_offline=False,
        boiler_entity="climate.vaillant",
    )
    assert d_freeze.reload_targets == [("sensors", "sensor.e")]
    assert d_freeze.degraded_mode == "sensor_reloading"
    wd.mark_reload_executed(t0 + timedelta(minutes=1), "sensors", "sensor.e", ok=True)

    # 3) 4 minutes later still frozen -> verify window fails & escalates to open_loop_failsafe
    d_fail = wd.evaluate(
        now=t0 + timedelta(minutes=5),
        cfg=cfg,
        cohort_silence_min=50,
        all_primary_unavail=False,
        all_primary_simulated=False,
        primary_entities=["sensor.e", "sensor.b"],
        backup_room_names=[],
        in_deadband_hold=True,
        flow_temp=27.0,
        recent_burn_min=0.0,
        gateway_offline=False,
        boiler_entity="climate.vaillant",
    )
    assert d_fail.reload_targets == []  # within 30m cooldown
    assert d_fail.open_loop_failsafe is True
    assert d_fail.degraded_mode == "open_loop_failsafe"

    # 4) Verify open-loop controller & guard force-release deadband and cap flow temp safely
    ctrl = DualLoopController()
    guard = AntiShortCycleGuard()
    guard._in_deadband_hold = True
    params = ControllerParams(min_flow_temp=44.0, max_flow_temp=65.0, curve_slope=1.2, curve_intercept=37.5)
    ent = EntityBinding(climate_entity="climate.vaillant")
    bd, cmd = ctrl.compute(
        weighted_temp=20.48,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=6.0,
        forecast_temp_2h=6.0,
        params=params,
        entities=ent,
        boiler=BoilerStatus(),
        climate_attrs={"min_temp": 30, "max_temp": 75, "target_temp_step": 0.5},
        open_loop_failsafe=True,
        failsafe_max_flow_temp=55.0,
    )
    assert bd.p_term == 0.0 and bd.i_term == 0.0 and bd.d_term == 0.0
    assert 44.0 <= bd.desired_flow_temp <= 55.0

    gs, should_send, final_cmd = guard.evaluate(
        now=t0 + timedelta(minutes=5),
        weighted_temp=20.48,
        target_temp=20.5,
        boiler_burning=False,
        flow_temp=27.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        open_loop_failsafe=True,
    )
    assert guard.in_deadband_hold is False
    assert should_send is True
    assert 44.0 <= float(final_cmd["value"]) <= 55.0
    assert "保底" in gs.reason

    # 5) Circuit breaker after 3 reloads within 24h & export/restore persistence
    wd.mark_reload_executed(t0 + timedelta(minutes=40), "sensors", "sensor.e", ok=True)
    wd.mark_reload_executed(t0 + timedelta(minutes=80), "sensors", "sensor.e", ok=True)
    exported = wd.export_state()
    wd2 = IntegrationWatchdog()
    wd2.restore_state(exported, t0 + timedelta(minutes=120))
    d_brk = wd2.evaluate(
        now=t0 + timedelta(minutes=120),
        cfg=cfg,
        cohort_silence_min=60,
        all_primary_unavail=False,
        all_primary_simulated=False,
        primary_entities=["sensor.e"],
        backup_room_names=[],
        in_deadband_hold=True,
        flow_temp=27.0,
        recent_burn_min=0.0,
        gateway_offline=False,
        boiler_entity="climate.vaillant",
    )
    assert d_brk.reload_targets == []
    assert d_brk.open_loop_failsafe is True


def test_command_reconciler_retries_drops_and_respects_manual_override():
    rec = CommandReconciler()
    t0 = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)
    cmd = {"domain": "climate", "service": "set_temperature", "entity_id": "climate.v", "payload": {"entity_id": "climate.v", "temperature": 60.0}, "value": 60.0}
    rec.record_dispatch(t0, prev_val=30.0, expected_val=60.0, command=cmd)

    # Too early (30s) -> none
    r0 = rec.check(t0 + timedelta(seconds=30), 30.0, True, False, False, False, False)
    assert r0.action == "none"

    # 70s still stuck at 30.0 -> retry #1
    r1 = rec.check(t0 + timedelta(seconds=70), 30.0, True, False, False, False, False)
    assert r1.action == "retry"
    assert rec.retries_today == 1

    # Another 70s still stuck at 30.0 -> retry #2
    r2 = rec.check(t0 + timedelta(seconds=140), 30.0, True, False, False, False, False)
    assert r2.action == "retry"
    assert rec.retries_today == 2

    # Another 70s still stuck -> failed (no infinite loop)
    r3 = rec.check(t0 + timedelta(seconds=210), 30.0, True, False, False, False, False)
    assert r3.action == "failed"
    assert rec.is_pending is False

    # External manual adjustment to third value (52.0°C) -> respected, NOT retried
    rec.record_dispatch(t0 + timedelta(minutes=10), prev_val=30.0, expected_val=60.0, command=cmd)
    r_ext = rec.check(t0 + timedelta(minutes=11, seconds=10), 52.0, True, False, False, False, False)
    assert r_ext.action == "external_override"
    assert rec.is_pending is False


def test_offline_cache_persistence_heartbeat_and_reliability_api(tmp_path):
    db_file = tmp_path / "v4.db"
    db = Database(db_path=db_file)
    db.save_offline_cache(
        "shifts",
        {
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "shifts": [
                ShiftEvent(
                    summary="白班",
                    depart_home_iso="2026-12-14T00:00:00+00:00",
                    start_iso="2026-12-14T01:00:00+00:00",
                    end_iso="2026-12-14T09:00:00+00:00",
                    arrival_home_iso="2026-12-14T09:35:00+00:00",
                ).model_dump()
            ],
        },
    )
    db.save_offline_cache("weather", {"forecast_2h": 4.5, "outdoor_temp": 3.2, "outdoor_at": datetime.now(timezone.utc).isoformat()})
    db.close()

    # Fresh engine instance restores offline caches cleanly
    db2 = Database(db_path=db_file)
    engine = HeatingEngine(db2)
    assert len(engine._cached_shifts) == 1
    assert engine._cached_shifts[0].summary == "白班"
    assert engine._cached_forecast_2h == 4.5
    assert engine._last_valid_outdoor_temp == 3.2
    db2.close()

    # Heartbeat throttling & Blueprint YAML generation
    hb = HeartbeatManager()
    t0 = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    assert hb.should_publish(t0, True, "idle", "normal", 50.0) is True
    hb.mark_sent(t0, "idle", "normal", 50.0)
    assert hb.should_publish(t0 + timedelta(seconds=60), True, "idle", "normal", 50.0) is False
    assert hb.should_publish(t0 + timedelta(seconds=60), True, "deadband_hold", "normal", 30.0) is True
    yaml_text = build_ha_watchdog_blueprint_yaml("climate.zhi_neng_wang_guan", "flow_temp", "notify.mobile_app_iphone", 50.0)
    assert "sensor.smartheat_heartbeat" in yaml_text
    assert "climate.zhi_neng_wang_guan" in yaml_text
    assert "temperature: 50.0" in yaml_text

    # REST API endpoints for reliability config, manual reload & blueprint
    app = create_app(db_path=tmp_path / "api_v4.db", start_background=False)
    client = TestClient(app)
    r_bp = client.get("/api/reliability/blueprint")
    assert r_bp.status_code == 200
    assert "sensor.smartheat_heartbeat" in r_bp.json()["yaml"]

    r_cfg = client.put(
        "/api/config/reliability",
        json=ReliabilityConfig(sensor_freeze_minutes=40, failsafe_max_flow_temp=54.0).model_dump(),
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["reliability"]["sensor_freeze_minutes"] == 40

    r_rel = client.post("/api/reliability/reload?target=sensors")
    assert r_rel.status_code == 200
    assert r_rel.json()["ok"] is True
