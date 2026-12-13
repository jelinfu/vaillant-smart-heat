"""Unit and integration tests for Vaillant SmartHeat V3.0.0 capabilities."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3

from fastapi.testclient import TestClient

from app.controller import DualLoopController
from app.database import BEIJING_TZ, Database
from app.engine import HeatingEngine
from app.fusion import SensorFusion
from app.guard import AntiShortCycleGuard
from app.ha_client import HAClient
from app.learner import SelfLearningEngine
from app.main import create_app
from app.models import (
    ControllerBreakdown,
    ControllerParams,
    HAConfig,
    RoomSensorConfig,
    ScheduleBlock,
    ShiftEvent,
    WorkCalendarConfig,
)
from app.version import APP_VERSION


def test_version_consistency_across_all_files():
    """Verify APP_VERSION matches config.yaml, FastAPI, package.json, App.tsx, CHANGELOG.md, and README.md."""
    repo_root = Path(__file__).resolve().parents[3]
    addon_root = repo_root / "vaillant_smart_heat"

    assert APP_VERSION == "3.0.5"

    config_text = (addon_root / "config.yaml").read_text(encoding="utf-8")
    assert f'version: "{APP_VERSION}"' in config_text

    pkg = json.loads((addon_root / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == APP_VERSION

    app_tsx = (addon_root / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert f"V{APP_VERSION}" in app_tsx

    changelog = (addon_root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^##\s+{re.escape(APP_VERSION)}\b", changelog, flags=re.MULTILINE)

    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    assert f"Version-v{APP_VERSION}" in readme

    app = create_app(start_background=False)
    assert app.version == APP_VERSION
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["version"] == APP_VERSION


def test_work_calendar_legacy_migration_and_multi_entity_or_fusion(tmp_path, monkeypatch):
    """Legacy single entity migrates cleanly; multiple entities use OR fusion + 15-min default debounce."""
    legacy = WorkCalendarConfig(home_occupancy_entity="input_boolean.legacy_home")
    assert legacy.home_occupancy_entities == ["input_boolean.legacy_home"]
    assert legacy.home_occupancy_entity == "input_boolean.legacy_home"
    assert legacy.away_debounce_minutes == 15

    multi = WorkCalendarConfig(home_occupancy_entities=["person.alice", " person.bob ", "person.alice"])
    assert multi.home_occupancy_entities == ["person.alice", "person.bob"]
    assert multi.home_occupancy_entity == "person.alice"

    import app.engine as engine_mod

    now_holder = {"dt": datetime(2026, 12, 9, 9, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            dt = now_holder["dt"]
            return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)

    monkeypatch.setattr(engine_mod, "datetime", FakeDatetime)

    db = Database(db_path=tmp_path / "multi_occ.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "demo"
    cfg.schedules = [
        ScheduleBlock(id="all", name="全天", days=[0, 1, 2, 3, 4, 5, 6], start_time="00:00", end_time="23:59", target_temp=21.0)
    ]
    cfg.work_calendar = WorkCalendarConfig(
        enabled=True,
        ics_url="demo://shifts",
        work_keywords="班",
        eco_target_temp=19.9,
        away_mode_scope="any_away",
        away_debounce_minutes=15,
        home_occupancy_entities=["person.alice", "input_boolean.home_occupied"],
    )
    db.save_config(cfg)

    engine = HeatingEngine(db)
    engine._cached_shifts = [
        ShiftEvent(
            summary="白班",
            depart_home_iso=datetime(2026, 12, 9, 7, 0, tzinfo=BEIJING_TZ).isoformat(),
            start_iso=datetime(2026, 12, 9, 8, 0, tzinfo=BEIJING_TZ).isoformat(),
            end_iso=datetime(2026, 12, 9, 17, 0, tzinfo=BEIJING_TZ).isoformat(),
            arrival_home_iso=datetime(2026, 12, 9, 17, 30, tzinfo=BEIJING_TZ).isoformat(),
        )
    ]
    engine._last_calendar_sync = now_holder["dt"]
    p1 = {"val": "home"}
    p2 = {"val": "off"}

    async def fake_states(force_refresh: bool = False):
        return [
            {"entity_id": "person.alice", "state": p1["val"], "attributes": {}},
            {"entity_id": "input_boolean.home_occupied", "state": p2["val"], "attributes": {}},
            {"entity_id": engine.config.entities.rooms[0].temp_entity, "state": "20.2", "attributes": {}},
        ]

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)

    async def scenario():
        # Alice home while HomeKit switch off during active shift -> OR fusion holds partner_home_hold at 21.0°C
        s1 = await engine.step_once()
        assert s1.commute_status.home_occupied is True
        assert s1.commute_status.occupied_entities == ["person.alice"]
        assert s1.commute_status.state == "partner_home_hold"
        assert s1.target_temp == 21.0

        # Both away -> starts 15-min debounce; after 10 min still occupied with remaining countdown
        p1["val"] = "not_home"
        now_holder["dt"] += timedelta(minutes=1)
        s2 = await engine.step_once()
        assert s2.commute_status.home_occupied is True
        assert s2.commute_status.away_debounce_remaining_sec > 0

        now_holder["dt"] += timedelta(minutes=10)
        s3 = await engine.step_once()
        assert s3.commute_status.home_occupied is True
        assert 200 <= s3.commute_status.away_debounce_remaining_sec <= 310

        # At 16 min total -> confirmed away -> enters eco_active
        now_holder["dt"] += timedelta(minutes=6)
        s4 = await engine.step_once()
        assert s4.commute_status.home_occupied is False
        assert s4.commute_status.away_debounce_remaining_sec == 0
        assert s4.commute_status.state == "eco_active"
        assert s4.target_temp == 19.9

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(scenario())
    finally:
        loop.close()


def test_runtime_state_checkpoint_restores_across_restart_and_respects_ttl(tmp_path):
    """PID integral, deadband hold, and post-DHW recovery survive restarts within window and expire past TTL."""
    db_path = tmp_path / "restart.db"
    db = Database(db_path=db_path)
    cfg = db.load_config()
    cfg.params.state_restore_window_minutes = 120
    db.save_config(cfg)

    e1 = HeatingEngine(db)
    now = datetime.now(timezone.utc)
    e1.controller.restore_integral(1.85)
    e1.guard._in_deadband_hold = True
    e1.guard._post_dhw_recovery_until = now + timedelta(minutes=22)
    e1._last_applied_output = 48.5
    e1._last_applied_at = now.isoformat()
    e1._persist_runtime_state(now)

    # Fresh engine instance within 120m window restores state
    db2 = Database(db_path=db_path)
    e2 = HeatingEngine(db2)
    assert abs(e2.controller.export_integral() - 1.85) < 1e-4
    assert e2.guard.in_deadband_hold is True
    assert e2.guard.is_post_dhw_recovery(now + timedelta(minutes=1)) is True
    assert e2._last_applied_output == 48.5

    # Expired checkpoint (> 120m old) -> discarded on restart
    stale_payload = db2.load_runtime_state()
    assert stale_payload is not None
    stale_payload["saved_at"] = (now - timedelta(minutes=150)).isoformat()
    db2.save_runtime_state(stale_payload)
    e3 = HeatingEngine(db2)
    assert e3.controller.export_integral() == 0.0
    assert e3.guard.in_deadband_hold is False


def test_guard_hardware_ch_start_count_and_persistent_deficit_relaxation():
    """Software debounced flame transitions drive cycles_last_hour (ignoring coarse x100 CH_startTimes); persistent deficit relaxes ±2°C deadband to 1.0°C."""
    guard = AntiShortCycleGuard()
    params = ControllerParams(
        min_flow_temp=40.0,
        standby_flow_temp=30.0,
        command_min_interval_sec=300,
        deficit_relax_c=0.3,
        deficit_relax_minutes=30,
    )

    def make_cmd(temp: float):
        bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=temp, recommended_command_value=temp)
        cmd = {
            "domain": "climate",
            "service": "set_temperature",
            "entity_id": "climate.zhi_neng_wang_guan",
            "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": temp},
            "value": temp,
        }
        return bd, cmd

    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    bd48, cmd48 = make_cmd(48.0)
    st0, send0, _ = guard.evaluate(
        t0, 20.0, 20.5, False, 34.0, bd48, cmd48, params,
        current_gateway_target=45.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert send0 is True
    assert st0.cycle_count_source == "software"
    assert st0.cycles_last_hour == 0
    guard.mark_command_sent(t0, 48.0)

    # Sustained CH burn (>= 60s) commits cycles_last_hour=1 even while coarse x100 CH_startTimes stays 171
    st1_pending, _, _ = guard.evaluate(
        t0 + timedelta(minutes=10), 20.0, 20.5, True, 44.0, bd48, cmd48, params,
        current_gateway_target=48.0, boiler_burn_status_code=4, ch_start_count=171,
    )
    assert st1_pending.cycles_last_hour == 0  # not committed yet before 60s confirmation
    st1, send1, _ = guard.evaluate(
        t0 + timedelta(minutes=11, seconds=5), 20.0, 20.5, True, 46.0, bd48, cmd48, params,
        current_gateway_target=48.0, boiler_burn_status_code=4, ch_start_count=171,
    )
    assert st1.cycles_last_hour == 1
    assert st1.cycle_count_source == "software"

    # Burn stops after 5 min (> 60s, retained) and advance past 30 min continuous deficit (>= 0.3°C)
    st_pre, send_pre, _ = guard.evaluate(
        t0 + timedelta(minutes=15), 20.0, 20.5, False, 35.0, bd48, cmd48, params,
        current_gateway_target=48.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert st_pre.cycles_last_hour == 1
    assert st_pre.deficit_relaxed is False

    bd492, cmd492 = make_cmd(49.2)  # +1.2°C < 2.0°C -> blocked at 25 min, allowed at 46 min (31 min deficit)
    st_mid, send_mid, _ = guard.evaluate(
        t0 + timedelta(minutes=40), 20.0, 20.5, False, 35.0, bd492, cmd492, params,
        current_gateway_target=48.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert send_mid is False
    assert st_mid.deficit_relaxed is False

    st_rel, send_rel, _ = guard.evaluate(
        t0 + timedelta(minutes=46), 20.0, 20.5, False, 35.0, bd492, cmd492, params,
        current_gateway_target=48.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert st_rel.deficit_relaxed is True
    assert st_rel.deficit_duration_min >= 30
    assert send_rel is True
    assert "放宽节流" in st_rel.reason

    # Still must protect S.08 anti-cycling lockout even when deficit_relaxed is True!
    guard._last_burn_ended_at = t0 + timedelta(minutes=45)
    st_s08, send_s08, _ = guard.evaluate(
        t0 + timedelta(minutes=47), 20.0, 20.5, False, 35.0, bd492, cmd492, params,
        current_gateway_target=48.0, boiler_burn_status_code=8, boiler_in_s08=True, ch_start_count=171,
    )
    assert send_s08 is False

    # Brief flame blip (< 60s) never increments cycles_last_hour even momentarily
    sw_guard = AntiShortCycleGuard()
    t_sw = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    sw_guard.evaluate(t_sw, 20.0, 20.5, False, 32.0, bd48, cmd48, params, ch_start_count=171)
    st_sw_on, _, _ = sw_guard.evaluate(
        t_sw + timedelta(seconds=30), 20.0, 20.5, True, 44.0, bd48, cmd48, params, ch_start_count=171
    )
    assert st_sw_on.cycles_last_hour == 0
    assert st_sw_on.cycle_count_source == "software"
    # Turns off 40s later (< 60s brief flame blip) -> stays 0
    st_sw_blip, _, _ = sw_guard.evaluate(
        t_sw + timedelta(seconds=70), 20.0, 20.5, False, 34.0, bd48, cmd48, params, ch_start_count=171
    )
    assert st_sw_blip.cycles_last_hour == 0


def test_learner_decouples_slope_from_intercept_on_uniform_or_narrow_regime(tmp_path):
    """Uniform cold bias in narrow outdoor temperature band adjusts curve_intercept ONLY, preserving curve_slope."""
    db = Database(db_path=tmp_path / "learner_decouple.db")
    base = datetime.now(timezone.utc) - timedelta(hours=23)
    # 24h steady data in narrow 6.0..7.5°C outdoor band, indoor consistently ~0.4°C below target
    for i in range(288):
        ts = (base + timedelta(minutes=i * 5)).isoformat()
        db.insert_telemetry(
            ts=ts,
            outdoor_temp=6.2 + (i % 10) * 0.1,
            forecast_temp_2h=6.5,
            weighted_temp=20.1,
            target_temp=20.5,
            indoor_slope_c_per_h=0.0,
            flow_temp=54.0,
            return_temp=47.0,
            boiler_burning=(i % 3 == 0),
            active_driver_mode="flow_temp",
            recommended_output=54.0,
            applied_output=54.0,
            control_mode="active",
            room_temps={"living": 20.1},
            guard_reason="双闭环预测稳态运行中",
            data_quality="clean",
        )

    params = ControllerParams(curve_slope=1.196, curve_intercept=37.5)
    learner = SelfLearningEngine(db)
    snap, tuned = learner.run_review(params, hours=24, apply_changes=True)
    assert tuned.curve_intercept > params.curve_intercept
    assert tuned.curve_slope == params.curve_slope
    assert "斜率" in snap.summary and "不变" in snap.summary

    # Multi-regime cross-temperature shear (> 4°C span, cold days under-heat while mild days accurate) -> nudges curve_slope
    db_shear = Database(db_path=tmp_path / "learner_shear.db")
    for i in range(60):
        ts = (base + timedelta(minutes=i * 10)).isoformat()
        if i < 30:
            t_out, t_in = 3.5, 20.05  # cold regime: -0.45°C bias
        else:
            t_out, t_in = 12.5, 20.50  # mild regime: 0.00°C bias
        db_shear.insert_telemetry(
            ts=ts,
            outdoor_temp=t_out,
            forecast_temp_2h=t_out,
            weighted_temp=t_in,
            target_temp=20.5,
            indoor_slope_c_per_h=0.0,
            flow_temp=54.0,
            return_temp=47.0,
            boiler_burning=(i % 3 == 0),
            active_driver_mode="flow_temp",
            recommended_output=54.0,
            applied_output=54.0,
            control_mode="active",
            room_temps={"living": t_in},
            guard_reason="双闭环预测稳态运行中",
            data_quality="clean",
        )
    shear_learner = SelfLearningEngine(db_shear)
    _, tuned_shear = shear_learner.run_review(params, hours=48, apply_changes=True)
    assert tuned_shear.curve_slope > params.curve_slope


def test_sensor_fusion_damps_isolated_relocation_derivative():
    """Relocating 1 room sensor (+0.5°C over 5 min) while 2 peers stay flat clamps indoor_slope_c_per_h."""
    fusion = SensorFusion()
    params = ControllerParams(open_window_drop_c=1.5, max_step_jump_c=1.5, sensor_stale_minutes=120)
    rooms_cfg = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living", default_weight=0.5),
        RoomSensorConfig(id="bedroom", name="主卧", temp_entity="sensor.bedroom", default_weight=0.3),
        RoomSensorConfig(id="study", name="书房", temp_entity="sensor.study", default_weight=0.2),
    ]
    weights = {"living": 0.5, "bedroom": 0.3, "study": 0.2}
    t0 = datetime(2026, 12, 9, 8, 30, tzinfo=timezone.utc)

    # 6 baseline ticks (3 minutes apart -> 15 min steady baseline at 20.0°C)
    for k in range(6):
        ts = t0 + timedelta(minutes=k * 2)
        iso = ts.isoformat()
        states = {
            "sensor.living": {"entity_id": "sensor.living", "state": "20.0", "last_updated": iso},
            "sensor.bedroom": {"entity_id": "sensor.bedroom", "state": "20.0", "last_updated": iso},
            "sensor.study": {"entity_id": "sensor.study", "state": "20.0", "last_updated": iso},
        }
        fusion.compute(ts, states, rooms_cfg, weights, params)

    # User picks up study sensor -> jumps +0.55°C in 4 min while living and bedroom stay flat at 20.0°C
    for k in (1, 2):
        ts = t0 + timedelta(minutes=10 + k * 2)
        iso = ts.isoformat()
        study_val = 20.0 + k * 0.28  # reaches 20.56 (< max_step_jump_c=1.5 per step)
        states = {
            "sensor.living": {"entity_id": "sensor.living", "state": "20.0", "last_updated": iso},
            "sensor.bedroom": {"entity_id": "sensor.bedroom", "state": "20.0", "last_updated": iso},
            "sensor.study": {"entity_id": "sensor.study", "state": str(study_val), "last_updated": iso},
        }
        w_t, slope, _ = fusion.compute(ts, states, rooms_cfg, weights, params)

    # Display weighted_temp reflects actual reading, while derivative slope stays damped (< 0.3°C/h)
    assert w_t > 20.05
    assert slope < 0.35


def test_ha_client_uses_ws_cache_before_rest_and_db_migrates_legacy_telemetry(tmp_path):
    """Connected WS client returns live cached states without hitting REST within 300s; legacy DB gains V3 cols."""
    # 1) Legacy DB migration test
    legacy_db_path = tmp_path / "legacy_v2.db"
    with sqlite3.connect(str(legacy_db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE kv_config (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, outdoor_temp REAL,
                forecast_temp_2h REAL, weighted_temp REAL, target_temp REAL, indoor_slope_c_per_h REAL,
                flow_temp REAL, return_temp REAL, boiler_burning INTEGER DEFAULT 0,
                active_driver_mode TEXT, recommended_output REAL, applied_output REAL,
                control_mode TEXT, room_temps_json TEXT, guard_reason TEXT
            );
            CREATE TABLE control_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, mode TEXT NOT NULL, driver_mode TEXT NOT NULL, entity_id TEXT, service TEXT, payload_json TEXT, applied INTEGER DEFAULT 0, reason TEXT);
            CREATE TABLE learning_history (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, rmse REAL, max_overshoot REAL, cycles_per_hour REAL, comfort_score REAL, efficiency_score REAL, estimated_loss_u REAL, estimated_heat_gain REAL, old_params_json TEXT NOT NULL, new_params_json TEXT NOT NULL, summary TEXT NOT NULL, applied INTEGER DEFAULT 1);
            INSERT INTO telemetry (ts, weighted_temp, target_temp, boiler_burning, room_temps_json, guard_reason)
            VALUES ('2026-12-09T01:00:00+00:00', 20.1, 20.5, 1, '{}', 'ok');
            """
        )

    db = Database(db_path=legacy_db_path)
    rows = db.query_telemetry(hours=240)
    assert len(rows) == 1
    assert rows[0]["dhw_active"] is False
    assert rows[0]["commute_state"] == "disabled"

    # 2) WS cache hit test
    client = HAClient(HAConfig(connection_mode="ha", ha_url="http://127.0.0.1:8123", ha_token="tok"))
    client._ws_connected = True
    client._last_full_sync_at = datetime.now(timezone.utc)
    client._state_cache = {
        "sensor.test": {"entity_id": "sensor.test", "state": "21.3", "attributes": {}}
    }

    async def read_cached():
        return await client.get_states(force_refresh=False)

    loop = asyncio.new_event_loop()
    try:
        res = loop.run_until_complete(read_cached())
        assert len(res) == 1
        assert res[0]["state"] == "21.3"
    finally:
        loop.close()


def test_discovery_illuminance_candidates_and_shift_window_homekit_sync(tmp_path, monkeypatch):
    """V3.0.2: discovery finds lux sensors; shift departure coast -> T_start-30m audit -> bidirectional HomeKit sync & pet filter."""
    from app.discovery import scan_entities
    import app.engine as engine_mod

    # 1) Discovery picks up illuminance & occupancy candidates
    scanned = scan_entities(
        [
            {
                "entity_id": "binary_sensor.xiaomi_cn_blt_3_occupy_03",
                "state": "on",
                "attributes": {"friendly_name": "小米人在传感器", "device_class": "occupancy"},
            },
            {
                "entity_id": "sensor.xiaomi_cn_blt_3_illuminance",
                "state": "11",
                "attributes": {"friendly_name": "小米人在光照度", "unit_of_measurement": "lx", "device_class": "illuminance"},
            },
        ]
    )
    assert any(c.entity_id == "sensor.xiaomi_cn_blt_3_illuminance" for c in scanned.illuminance_candidates)
    assert any(c.entity_id == "binary_sensor.xiaomi_cn_blt_3_occupy_03" for c in scanned.occupancy_candidates)

    # Deterministic Beijing clock & shift (08:00-17:00 BJT, depart 07:00, check at 07:30)
    now_holder = {"dt": datetime(2026, 12, 9, 7, 10, tzinfo=BEIJING_TZ).astimezone(timezone.utc)}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            dt = now_holder["dt"]
            return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)

    monkeypatch.setattr(engine_mod, "datetime", FakeDatetime)

    db = Database(db_path=tmp_path / "shift_homekit_sync.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "demo"
    cfg.ha.control_mode = "active"
    cfg.schedules = [
        ScheduleBlock(id="all", name="全天", days=[0, 1, 2, 3, 4, 5, 6], start_time="00:00", end_time="23:59", target_temp=20.5)
    ]
    cfg.work_calendar = WorkCalendarConfig(
        enabled=True,
        ics_url="https://example.com/work.ics",
        work_keywords="白班",
        leave_early_minutes=60,
        commute_minutes=30,
        eco_target_temp=19.9,
        away_mode_scope="shift_only",
        away_debounce_minutes=15,
        home_occupancy_entities=["input_boolean.home_occupied"],
        presence_sensor_entity="binary_sensor.xiaomi_living",
        illuminance_sensor_entity="sensor.xiaomi_living_lux",
        light_on_lux_threshold=25.0,
        light_off_lux_threshold=15.0,
        shift_departure_coast_enabled=True,
        shift_away_check_before_min=30,
        sync_homekit_occupancy_switch=True,
    )
    db.save_config(cfg)

    engine = HeatingEngine(db)
    shift_day = ShiftEvent(
        summary="白班",
        depart_home_iso=datetime(2026, 12, 9, 7, 0, tzinfo=BEIJING_TZ).isoformat(),
        start_iso=datetime(2026, 12, 9, 8, 0, tzinfo=BEIJING_TZ).isoformat(),
        end_iso=datetime(2026, 12, 9, 17, 0, tzinfo=BEIJING_TZ).isoformat(),
        arrival_home_iso=datetime(2026, 12, 9, 17, 30, tzinfo=BEIJING_TZ).isoformat(),
    )
    engine._cached_shifts = [shift_day]
    engine._last_calendar_sync = now_holder["dt"]

    hk = {"val": "on"}
    pres = {"val": "off"}
    lux = {"val": "10"}
    room_t = {"val": "20.3"}
    service_calls = []

    async def fake_states(force_refresh: bool = False):
        iso_now = now_holder["dt"].isoformat()
        climate_eid = engine.config.entities.climate_entity or "climate.vaillant"
        flow_num_eid = engine.config.entities.flow_temp_number or "number.vaillant_flow_temperature_setpoint"
        items = [
            {"entity_id": "input_boolean.home_occupied", "state": hk["val"], "attributes": {}},
            {"entity_id": "binary_sensor.xiaomi_living", "state": pres["val"], "attributes": {}},
            {"entity_id": "sensor.xiaomi_living_lux", "state": lux["val"], "attributes": {}},
            {"entity_id": climate_eid, "state": "heat", "attributes": {"current_temperature": float(room_t["val"]), "temperature": 21.0}},
            {"entity_id": flow_num_eid, "state": "45.0", "attributes": {"min": 20.0, "max": 75.0, "step": 0.5}},
        ]
        for rm in engine.config.entities.rooms:
            items.append({"entity_id": rm.temp_entity, "state": room_t["val"], "attributes": {}, "last_updated": iso_now})
        return items

    async def fake_call_service(domain: str, service: str, data: dict):
        service_calls.append((domain, service, dict(data)))
        if domain == "input_boolean" and data.get("entity_id") == "input_boolean.home_occupied":
            if service == "turn_off":
                hk["val"] = "off"
            elif service == "turn_on":
                hk["val"] = "on"
        return True

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)
    monkeypatch.setattr(engine.ha_client, "call_service", fake_call_service)

    async def run_cases():
        # Case 1 (07:10): T_depart..T_start-30m coasting at 30°C standby; HomeKit NOT toggled yet
        s1 = await engine.step_once()
        assert s1.schedule_phase == "early_coast"
        assert s1.commute_status.presence_lux_state == "departure_coasting"
        assert s1.guard.state == "deadband_hold"
        assert s1.last_applied_output == 30.0
        assert not any(d == "input_boolean" for d, _, _ in service_calls)

        # Case 2 (07:35): At T_start - 30m, HomeKit still ON + empty & dark (off, 10 lux) -> call turn_off + immediate eco_active
        now_holder["dt"] = datetime(2026, 12, 9, 7, 35, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        s2 = await engine.step_once()
        assert ("input_boolean", "turn_off", {"entity_id": "input_boolean.home_occupied"}) in service_calls
        assert s2.commute_status.presence_lux_state == "shift_missed_away_synced"
        assert s2.commute_status.home_occupied is False
        assert s2.commute_status.state == "eco_active"
        assert s2.target_temp == 19.9
        actions = db.query_actions(limit=20)
        assert any(a["service"] == "input_boolean.turn_off" and a["applied"] for a in actions)

        # Case 3 (10:00): During eco_active, pet walks in dark (pres=on, lux=11 < 25) -> pet_filtered, stays eco_active, no turn_on, no boost
        pres["val"] = "on"
        lux["val"] = "11"
        room_t["val"] = "19.9"
        now_holder["dt"] = datetime(2026, 12, 9, 10, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        s3 = await engine.step_once()
        assert s3.commute_status.presence_lux_state == "pet_filtered"
        assert s3.commute_status.state == "eco_active"
        assert s3.commute_status.arrival_boost_active is False
        assert not any(d == "input_boolean" and svc == "turn_on" for d, svc, _ in service_calls)

        # Case 4 (11:00): Human arrives & turns on light (pres=on, lux=30 >= 25, room cold 19.9°C) -> turn_on HomeKit + arrival_boost
        lux["val"] = "30"
        now_holder["dt"] = datetime(2026, 12, 9, 11, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        s4 = await engine.step_once()
        assert ("input_boolean", "turn_on", {"entity_id": "input_boolean.home_occupied"}) in service_calls
        assert s4.commute_status.presence_lux_state == "confirmed_human"
        assert s4.commute_status.home_occupied is True
        assert s4.commute_status.arrival_boost_active is True

        # Case 5 (Next day shift, 07:10 -> 07:35): Confirmed home (pres=on / lux=30) -> stops early_coast, stays partner_home_hold, no turn_off
        service_calls.clear()
        shift_next = ShiftEvent(
            summary="白班",
            depart_home_iso=datetime(2026, 12, 10, 7, 0, tzinfo=BEIJING_TZ).isoformat(),
            start_iso=datetime(2026, 12, 10, 8, 0, tzinfo=BEIJING_TZ).isoformat(),
            end_iso=datetime(2026, 12, 10, 17, 0, tzinfo=BEIJING_TZ).isoformat(),
            arrival_home_iso=datetime(2026, 12, 10, 17, 30, tzinfo=BEIJING_TZ).isoformat(),
        )
        engine._cached_shifts = [shift_next]
        hk["val"] = "on"
        pres["val"] = "on"
        lux["val"] = "30"
        room_t["val"] = "20.3"
        now_holder["dt"] = datetime(2026, 12, 10, 7, 10, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        engine._last_calendar_sync = now_holder["dt"]
        s5_coast = await engine.step_once()
        assert s5_coast.schedule_phase == "early_coast"

        now_holder["dt"] = datetime(2026, 12, 10, 7, 35, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        s5_home = await engine.step_once()
        assert s5_home.schedule_phase != "early_coast"
        assert s5_home.commute_status.presence_lux_state == "shift_checked_home"
        assert s5_home.commute_status.state == "partner_home_hold"
        assert not any(d == "input_boolean" and svc == "turn_off" for d, svc, _ in service_calls)

        # Case 6 (Rest day, no active shift): empty & dark (pres=off, lux=9) with HomeKit ON must NEVER toggle off
        engine._cached_shifts = []
        pres["val"] = "off"
        lux["val"] = "9"
        now_holder["dt"] = datetime(2026, 12, 11, 14, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        engine._last_calendar_sync = now_holder["dt"]
        s6 = await engine.step_once()
        assert s6.commute_status.home_occupied is True
        assert s6.commute_status.state == "normal"
        assert not any(d == "input_boolean" and svc == "turn_off" for d, svc, _ in service_calls)

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run_cases())
    finally:
        loop.close()


def test_update_entities_prunes_deleted_room_weights_and_clears_rebound_fusion_cache(tmp_path, monkeypatch):
    """V3.0.3: adding 0-weight room keeps schedule weights; rebinding clears room cache; deleting prunes schedule weights."""
    db = Database(db_path=tmp_path / "room_mgmt.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "demo"
    cfg.entities.rooms = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living_old", default_weight=0.6, enabled=True),
        RoomSensorConfig(id="bedroom", name="主卧", temp_entity="sensor.bedroom", default_weight=0.4, enabled=True),
    ]
    cfg.schedules = [
        ScheduleBlock(
            id="all",
            name="全天",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="00:00",
            end_time="23:59",
            target_temp=20.5,
            room_weights={"living": 0.6, "bedroom": 0.4},
        )
    ]
    db.save_config(cfg)

    engine = HeatingEngine(db)
    sensor_vals = {
        "sensor.living_old": "21.8",
        "sensor.living_new": "19.5",
        "sensor.bedroom": "20.4",
        "sensor.hallway": "18.9",
    }

    async def fake_states(force_refresh: bool = False):
        iso_now = datetime.now(timezone.utc).isoformat()
        return [
            {"entity_id": eid, "state": val, "attributes": {}, "last_updated": iso_now}
            for eid, val in sensor_vals.items()
        ]

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)

    async def run():
        await engine.step_once()
        assert "living" in engine.fusion._room_history
        assert "bedroom" in engine.fusion._room_history

        # 1) Add 0-weight hallway sensor -> preserves existing 0.6/0.4 schedule weights cleanly
        ent_add = cfg.entities.model_copy(deep=True)
        ent_add.rooms.append(
            RoomSensorConfig(id="hallway", name="玄关", temp_entity="sensor.hallway", default_weight=0.0, enabled=True)
        )
        await engine.update_entities(ent_add)
        assert engine.config.schedules[0].room_weights == {"living": 0.6, "bedroom": 0.4}
        assert any(r.id == "hallway" and r.temperature == 18.9 for r in engine._latest_snapshot.rooms)

        # 2) Rebind living room sensor from 21.8 -> 19.5 -> cache clears first so new 19.5 reading is NOT flagged open-window
        ent_rebind = engine.config.entities.model_copy(deep=True)
        ent_rebind.rooms[0].temp_entity = "sensor.living_new"
        await engine.update_entities(ent_rebind)
        living_snap = next(r for r in engine._latest_snapshot.rooms if r.id == "living")
        assert living_snap.temperature == 19.5
        assert living_snap.open_window is False
        assert living_snap.spike_rejected is False
        assert len(engine.fusion._room_history["living"]) == 1

        # 3) Delete bedroom -> removes 'bedroom' from schedule weights and SensorFusion caches
        ent_del = engine.config.entities.model_copy(deep=True)
        ent_del.rooms = [r for r in ent_del.rooms if r.id != "bedroom"]
        await engine.update_entities(ent_del)
        assert "bedroom" not in engine.config.schedules[0].room_weights
        assert "bedroom" not in engine.fusion._room_history
        assert "bedroom" not in engine.fusion._last_room_temp

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()


def test_night_coast_overrides_arrival_boost_and_short_outing_light_hold(tmp_path, monkeypatch):
    """V3.0.5: arrival_boost yields to early_coast/ramp_down; non-shift any_away holds comfort when living room lights are ON."""
    import app.engine as engine_mod

    now_holder = {"dt": datetime(2026, 12, 12, 15, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            dt = now_holder["dt"]
            return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)

    monkeypatch.setattr(engine_mod, "datetime", FakeDatetime)

    db = Database(db_path=tmp_path / "v305.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "demo"
    cfg.ha.control_mode = "active"
    cfg.schedules = [
        ScheduleBlock(
            id="day",
            name="白天",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="07:30",
            end_time="22:30",
            target_temp=20.5,
        ),
        ScheduleBlock(
            id="night",
            name="夜间",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="22:30",
            end_time="07:30",
            target_temp=19.8,
            early_coast_minutes=30,
            ramp_down_minutes=120,
        ),
    ]
    cfg.work_calendar = WorkCalendarConfig(
        enabled=True,
        ics_url="",
        eco_target_temp=19.9,
        away_mode_scope="any_away",
        away_debounce_minutes=0,
        home_occupancy_entities=["input_boolean.home_occupied"],
        presence_sensor_entity="binary_sensor.xiaomi_living",
        illuminance_sensor_entity="sensor.xiaomi_living_lux",
        light_on_lux_threshold=22.0,
        light_off_lux_threshold=11.0,
        any_away_require_dark=True,
        sync_homekit_occupancy_switch=True,
    )
    db.save_config(cfg)

    engine = HeatingEngine(db)
    engine._cached_shifts = []
    engine._last_calendar_sync = now_holder["dt"]

    hk = {"val": "off"}
    pres = {"val": "off"}
    lux = {"val": "28"}
    room_t = {"val": "20.0"}
    service_calls = []

    async def fake_states(force_refresh: bool = False):
        iso_now = now_holder["dt"].isoformat()
        climate_eid = engine.config.entities.climate_entity or "climate.vaillant"
        flow_num_eid = engine.config.entities.flow_temp_number or "number.vaillant_flow_temperature_setpoint"
        items = [
            {"entity_id": "input_boolean.home_occupied", "state": hk["val"], "attributes": {}},
            {"entity_id": "binary_sensor.xiaomi_living", "state": pres["val"], "attributes": {}},
            {"entity_id": "sensor.xiaomi_living_lux", "state": lux["val"], "attributes": {}},
            {"entity_id": climate_eid, "state": "heat", "attributes": {"current_temperature": float(room_t["val"]), "temperature": 20.5}},
            {"entity_id": flow_num_eid, "state": "52.0", "attributes": {"min": 20.0, "max": 75.0, "step": 0.5}},
        ]
        for rm in engine.config.entities.rooms:
            items.append({"entity_id": rm.temp_entity, "state": room_t["val"], "attributes": {}, "last_updated": iso_now})
        return items

    async def fake_call_service(domain: str, service: str, data: dict):
        service_calls.append((domain, service, dict(data)))
        return True

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)
    monkeypatch.setattr(engine.ha_client, "call_service", fake_call_service)

    async def run():
        # 1) Non-shift any_away with HomeKit OFF + living room lights ON (28 lux >= 22) -> short_outing_light_hold, stays normal, NO turn_on
        s1 = await engine.step_once()
        assert s1.commute_status.presence_lux_state == "short_outing_light_hold"
        assert s1.commute_status.state == "normal"
        assert s1.target_temp == 20.5
        assert not any(d == "input_boolean" for d, _, _ in service_calls)

        # 2) Lights turn off (9 lux < 22) -> enters eco_active cleanly
        lux["val"] = "9"
        now_holder["dt"] = datetime(2026, 12, 12, 21, 50, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        s2 = await engine.step_once()
        assert s2.commute_status.state == "eco_active"
        assert s2.target_temp == 19.9

        # 3) User returns home at 22:06 (inside night early_coast 22:00-22:30!) -> must NOT trigger arrival_boost, stays early_coast (30°C standby)
        hk["val"] = "on"
        pres["val"] = "on"
        lux["val"] = "30"
        room_t["val"] = "20.0"
        now_holder["dt"] = datetime(2026, 12, 12, 22, 6, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
        s3 = await engine.step_once()
        assert s3.schedule_phase == "early_coast"
        assert s3.commute_status.arrival_boost_active is False
        assert s3.guard.state == "deadband_hold"
        assert s3.last_applied_output == 30.0

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()
