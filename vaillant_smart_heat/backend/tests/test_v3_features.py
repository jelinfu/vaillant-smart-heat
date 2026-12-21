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

    assert APP_VERSION == "4.2.0-beta.1"

    config_text = (addon_root / "config.yaml").read_text(encoding="utf-8")
    assert f'version: "{APP_VERSION}"' in config_text

    pkg = json.loads((addon_root / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == APP_VERSION

    app_tsx = (addon_root / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert f"V{APP_VERSION}" in app_tsx

    changelog = (addon_root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^##\s+{re.escape(APP_VERSION)}\b", changelog, flags=re.MULTILINE)

    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    assert f"Version-v{APP_VERSION.replace('-', '--')}" in readme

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

    # Burn stops after 5 min (> 60s, retained). v4.1.3 preserves _deficit_since across ch_burning
    # so the 30-min clock started at t0 (not reset at t0+15m): blocked at t0+25m, allowed at t0+31m.
    st_pre, send_pre, _ = guard.evaluate(
        t0 + timedelta(minutes=15), 20.0, 20.5, False, 35.0, bd48, cmd48, params,
        current_gateway_target=48.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert st_pre.cycles_last_hour == 1
    assert st_pre.deficit_relaxed is False

    bd492, cmd492 = make_cmd(49.2)  # +1.2°C < 2.0°C -> blocked at 25 min, allowed at 31 min continuous deficit
    st_mid, send_mid, _ = guard.evaluate(
        t0 + timedelta(minutes=25), 20.0, 20.5, False, 35.0, bd492, cmd492, params,
        current_gateway_target=48.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert send_mid is False
    assert st_mid.deficit_relaxed is False

    st_rel, send_rel, _ = guard.evaluate(
        t0 + timedelta(minutes=31), 20.0, 20.5, False, 35.0, bd492, cmd492, params,
        current_gateway_target=48.0, boiler_burn_status_code=0, ch_start_count=171,
    )
    assert st_rel.deficit_relaxed is True
    assert st_rel.deficit_duration_min >= 30
    assert send_rel is True
    assert "放宽节流" in st_rel.reason

    # Still must protect S.08 anti-cycling lockout even when deficit_relaxed is True!
    guard._last_burn_ended_at = t0 + timedelta(minutes=30)
    st_s08, send_s08, _ = guard.evaluate(
        t0 + timedelta(minutes=32), 20.0, 20.5, False, 35.0, bd492, cmd492, params,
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
    recent_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with sqlite3.connect(str(legacy_db_path)) as conn:
        conn.executescript(
            f"""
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
            VALUES ('{recent_ts}', 20.1, 20.5, 1, '{{}}', 'ok');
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


def test_v306_sensor_lag_tracking_and_guard_protection() -> None:
    """Sensor lag guard freezes upward bumps and conservatively holds standby when primary sensors stop refreshing after recent burning."""
    fusion = SensorFusion()
    params = ControllerParams(hysteresis_c=0.2)
    rooms_cfg = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living_t", default_weight=0.7),
        RoomSensorConfig(id="bedroom", name="卧室", temp_entity="sensor.bed_t", default_weight=0.3),
    ]
    t0 = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
    states = {
        "sensor.living_t": {"state": "19.7", "last_updated": t0.isoformat()},
        "sensor.bed_t": {"state": "19.7", "last_updated": t0.isoformat()},
    }
    _, _, r0 = fusion.compute(t0, states, rooms_cfg, {"living": 0.7, "bedroom": 0.3}, params)
    assert fusion.get_weighted_sensor_lag_minutes(t0, r0) == 0.0

    # 15 minutes later with unchanged readings -> weighted lag reaches 15 min
    t15 = t0 + timedelta(minutes=15)
    _, _, r15 = fusion.compute(t15, states, rooms_cfg, {"living": 0.7, "bedroom": 0.3}, params)
    assert fusion.get_weighted_sensor_lag_minutes(t15, r15) == 15.0

    # Once primary room reading updates by +0.1°C, lag resets cleanly
    states_upd = {
        "sensor.living_t": {"state": "19.8", "last_updated": (t15 + timedelta(minutes=1)).isoformat()},
        "sensor.bed_t": {"state": "19.8", "last_updated": (t15 + timedelta(minutes=1)).isoformat()},
    }
    _, _, r16 = fusion.compute(t15 + timedelta(minutes=1), states_upd, rooms_cfg, {"living": 0.7, "bedroom": 0.3}, params)
    assert fusion.get_weighted_sensor_lag_minutes(t15 + timedelta(minutes=1), r16) == 0.0

    # Guard: accumulate 6 minutes of CH burning in the recent 35-min window
    guard = AntiShortCycleGuard()
    bd = ControllerBreakdown(
        active_driver_mode="flow_temp",
        desired_flow_temp=58.0,
        recommended_command_value=58.0,
        recommended_service="climate.set_temperature",
        recommended_entity="climate.vaillant",
    )
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.vaillant",
        "payload": {"entity_id": "climate.vaillant", "temperature": 58.0},
        "value": 58.0,
    }
    for step in range(12):
        guard.evaluate(
            now=t0 + timedelta(seconds=30 * step),
            weighted_temp=19.7,
            target_temp=19.8,
            boiler_burning=True,
            flow_temp=55.0,
            breakdown=bd,
            command_spec=cmd,
            params=params,
            dt_seconds=30.0,
        )
    assert guard.get_recent_burn_minutes(t15) == 6.0

    # 1) When near target (19.65 vs 19.8) with 15 min sensor lag, upward bump (54 -> 58°C) is suppressed
    guard.mark_command_sent(t0, 54.0)
    st_up, send_up, _ = guard.evaluate(
        now=t15,
        weighted_temp=19.65,
        target_temp=19.8,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=54.0,
        night_schedule_active=True,
        sensor_lag_minutes=15.0,
        dt_seconds=30.0,
    )
    assert st_up.sensor_lag_guard_active is True
    assert st_up.sensor_lag_minutes == 15
    assert send_up is False
    assert "未刷新" in st_up.reason

    # 2) When 19.82 + est_unreported_rise (0.108) >= 19.8 + 0.10 -> proactively enters 30°C standby
    st_hold, send_hold, final_hold = guard.evaluate(
        now=t15 + timedelta(seconds=30),
        weighted_temp=19.82,
        target_temp=19.8,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=54.0,
        night_schedule_active=True,
        sensor_lag_minutes=15.5,
        dt_seconds=30.0,
    )
    assert st_hold.state == "deadband_hold"
    assert send_hold is True
    assert final_hold["value"] == 30.0
    assert "防过冲" in st_hold.reason

    # 3) Large-deficit cold start (19.0 vs 20.5) must NOT trigger sensor lag guard
    guard_cold = AntiShortCycleGuard()
    for step in range(12):
        guard_cold.evaluate(
            now=t0 + timedelta(seconds=30 * step),
            weighted_temp=19.0,
            target_temp=20.5,
            boiler_burning=True,
            flow_temp=58.0,
            breakdown=bd,
            command_spec=cmd,
            params=params,
            dt_seconds=30.0,
        )
    st_cold, _, _ = guard_cold.evaluate(
        now=t15,
        weighted_temp=19.0,
        target_temp=20.5,
        boiler_burning=False,
        flow_temp=38.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=54.0,
        sensor_lag_minutes=20.0,
        dt_seconds=30.0,
    )
    assert st_cold.sensor_lag_guard_active is False

    # 4) Warm-restart checkpoint preserves burn_history
    saved = guard.export_state()
    guard2 = AntiShortCycleGuard()
    guard2.restore_state(saved, t15)
    assert guard2.get_recent_burn_minutes(t15) == 6.0


def test_v306_tiered_deadband_eco_night_and_day() -> None:
    """Three-tier deadband: eco (+0.05°C & immediate coast at target), night (+0.10°C), day (hysteresis_c default 0.20°C)."""
    params_legacy = ControllerParams(hysteresis_c=0.3)
    params_default = ControllerParams()
    assert params_default.hysteresis_c == 0.2

    now = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    bd = ControllerBreakdown(
        active_driver_mode="flow_temp",
        desired_flow_temp=56.0,
        recommended_command_value=56.0,
        recommended_service="climate.set_temperature",
        recommended_entity="climate.vaillant",
    )
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.vaillant",
        "payload": {"entity_id": "climate.vaillant", "temperature": 56.0},
        "value": 56.0,
    }

    # 1) Eco active (straddling deadband +0.10 / -0.05): at exact target (19.90) stays idle;
    # at +0.10 (20.00) enters 30°C standby; at -0.05 (19.85) wakes back up.
    g_eco = AntiShortCycleGuard()
    g_eco.mark_command_sent(now - timedelta(minutes=10), 56.0)
    st_eco_at, send_eco_at, _ = g_eco.evaluate(
        now=now,
        weighted_temp=19.90,
        target_temp=19.90,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params_legacy,
        current_gateway_target=56.0,
        eco_active=True,
    )
    assert st_eco_at.state == "idle"
    assert send_eco_at is False

    st_eco, send_eco, cmd_eco = g_eco.evaluate(
        now=now + timedelta(minutes=1),
        weighted_temp=20.00,
        target_temp=19.90,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params_legacy,
        current_gateway_target=56.0,
        eco_active=True,
    )
    assert st_eco.state == "deadband_hold"
    assert send_eco is True
    assert cmd_eco["value"] == 30.0
    assert "离家节能已达标" in st_eco.reason
    g_eco.mark_command_sent(now + timedelta(minutes=1), 30.0)

    st_eco_wake, send_eco_wake, cmd_eco_wake = g_eco.evaluate(
        now=now + timedelta(minutes=10),
        weighted_temp=19.85,
        target_temp=19.90,
        boiler_burning=False,
        flow_temp=30.0,
        breakdown=bd,
        command_spec=cmd,
        params=params_legacy,
        current_gateway_target=30.0,
        eco_active=True,
    )
    assert st_eco_wake.state == "idle"
    assert send_eco_wake is True
    assert cmd_eco_wake["value"] == 56.0

    # 2) Night schedule: 19.91 >= 19.80 + 0.10 -> enters deadband_hold even when hysteresis_c=0.3
    g_night = AntiShortCycleGuard()
    g_night.mark_command_sent(now - timedelta(minutes=10), 58.0)
    st_n, send_n, cmd_n = g_night.evaluate(
        now=now,
        weighted_temp=19.91,
        target_temp=19.80,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params_legacy,
        current_gateway_target=58.0,
        night_schedule_active=True,
    )
    assert st_n.state == "deadband_hold"
    assert send_n is True
    assert cmd_n["value"] == 30.0

    # 3) Daytime with default hysteresis_c=0.2: 20.70 enters standby, 20.34 wakes up
    g_day = AntiShortCycleGuard()
    g_day.mark_command_sent(now - timedelta(minutes=10), 56.0)
    st_d1, _, cmd_d1 = g_day.evaluate(
        now=now,
        weighted_temp=20.70,
        target_temp=20.50,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params_default,
        current_gateway_target=56.0,
    )
    assert st_d1.state == "deadband_hold"
    assert cmd_d1["value"] == 30.0

    st_d2, _, _ = g_day.evaluate(
        now=now + timedelta(minutes=20),
        weighted_temp=20.34,
        target_temp=20.50,
        boiler_burning=False,
        flow_temp=28.0,
        breakdown=bd,
        command_spec=cmd,
        params=params_default,
        current_gateway_target=30.0,
    )
    assert st_d2.state == "idle"


def test_v306_commute_preheat_cap_near_bedtime_and_early_morning_cap() -> None:
    """Commute auto-preheat caps at 75 min, skips when arrival is <60 min before bedtime coast, and early-shift mornings cap preheat at 20.1°C."""
    from app.fusion import is_night_schedule_block, resolve_next_bedtime_coast_start, resolve_schedule_with_ramps
    from app.models import ManualOverride, ScheduleBlock, ShiftEvent, WorkCalendarConfig
    from app.work_calendar import evaluate_commute_eco, has_early_departure_shift

    params = ControllerParams(estimated_warmup_rate_c_per_h=0.45)
    wcal = WorkCalendarConfig(enabled=True, eco_target_temp=19.9, leave_early_minutes=60, commute_minutes=30)

    shift_normal = ShiftEvent(
        summary="R580",
        depart_home_iso="2026-12-17T08:45:00+08:00",
        start_iso="2026-12-17T09:45:00+08:00",
        end_iso="2026-12-17T18:30:00+08:00",
        arrival_home_iso="2026-12-17T19:00:00+08:00",
    )
    bedtime_coast = datetime(2026, 12, 17, 22, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)

    now_100m = datetime(2026, 12, 17, 17, 20, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    t_100, ph_100, _, cs_100 = evaluate_commute_eco(
        now_utc=now_100m,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=19.6,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal,
        shifts=[shift_normal],
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast,
    )
    assert cs_100.state == "eco_active"
    assert t_100 == 19.9
    assert ph_100 == "steady"

    now_60m = datetime(2026, 12, 17, 18, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    t_60, ph_60, _, cs_60 = evaluate_commute_eco(
        now_utc=now_60m,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=19.6,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal,
        shifts=[shift_normal],
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast,
    )
    assert cs_60.state == "preheating_home"
    assert t_60 == 20.5
    assert ph_60 == "preheat"

    shift_late = ShiftEvent(
        summary="R580",
        depart_home_iso="2026-12-15T11:00:00+08:00",
        start_iso="2026-12-15T12:00:00+08:00",
        end_iso="2026-12-15T21:00:00+08:00",
        arrival_home_iso="2026-12-15T21:30:00+08:00",
    )
    bedtime_coast_late = datetime(2026, 12, 15, 22, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    now_late = datetime(2026, 12, 15, 21, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    t_late, _, _, cs_late = evaluate_commute_eco(
        now_utc=now_late,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=19.6,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal,
        shifts=[shift_late],
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast_late,
    )
    assert cs_late.state == "eco_active"
    assert t_late == 19.9
    assert "临近睡前降温" in cs_late.detail

    now_early_morn = datetime(2026, 12, 17, 6, 45, tzinfo=BEIJING_TZ)
    assert has_early_departure_shift(now_early_morn.astimezone(timezone.utc), [shift_normal], 60) is True
    assert has_early_departure_shift(
        datetime(2026, 12, 15, 6, 45, tzinfo=BEIJING_TZ).astimezone(timezone.utc), [shift_late], 60
    ) is False

    schedules = [
        ScheduleBlock(
            id="daytime_comfort",
            name="白天",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="07:30",
            end_time="22:30",
            target_temp=20.5,
            room_weights={"living": 0.85, "bedroom": 0.15},
            preheat_enabled=True,
            max_preheat_minutes=120,
        ),
        ScheduleBlock(
            id="night_sleep",
            name="夜间",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="22:30",
            end_time="07:30",
            target_temp=19.8,
            room_weights={"living": 0.35, "bedroom": 0.65},
            preheat_enabled=False,
            ramp_down_minutes=120,
            early_coast_minutes=30,
        ),
    ]
    assert is_night_schedule_block(now_early_morn, schedules, ManualOverride()) is True
    coast_dt = resolve_next_bedtime_coast_start(now_early_morn, schedules)
    assert coast_dt is not None and coast_dt.hour == 22 and coast_dt.minute == 0

    _, tgt_capped, _, _, ph_capped, detail_capped = resolve_schedule_with_ramps(
        now_early_morn,
        schedules,
        ManualOverride(),
        current_temp=19.8,
        outdoor_temp=4.0,
        params=params,
        preheat_target_cap=20.1,
    )
    assert ph_capped == "preheat"
    assert tgt_capped <= 20.1
    assert "早班日温和预升温" in detail_capped

    _, tgt_normal, _, _, ph_normal, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 17, 7, 25, tzinfo=BEIJING_TZ),
        schedules,
        ManualOverride(),
        current_temp=19.8,
        outdoor_temp=4.0,
        params=params,
        preheat_target_cap=None,
    )
    assert ph_normal == "preheat"
    assert tgt_normal > 20.3


def test_v402_sensor_lag_guard_releases_thermal_equilibrium_stall_and_departure_coast_default() -> None:
    """Release BLE lag integral/upward freeze after >35m stall when deficit >0.15°C; default departure coast off."""
    from app.guard import is_sensor_lag_guard_active

    assert WorkCalendarConfig().shift_departure_coast_enabled is False

    params = ControllerParams()
    t0 = datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc)
    guard = AntiShortCycleGuard()
    bd = ControllerBreakdown(
        active_driver_mode="flow_temp",
        desired_flow_temp=68.0,
        recommended_command_value=68.0,
        recommended_service="climate.set_temperature",
        recommended_entity="climate.vaillant",
    )
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.vaillant",
        "payload": {"entity_id": "climate.vaillant", "temperature": 68.0},
        "value": 68.0,
    }
    for step in range(12):
        guard.evaluate(
            now=t0 + timedelta(seconds=30 * step),
            weighted_temp=19.94,
            target_temp=20.2,
            boiler_burning=True,
            flow_temp=65.0,
            breakdown=bd,
            command_spec=cmd,
            params=params,
            dt_seconds=30.0,
        )
    guard.mark_command_sent(t0, 65.5)
    guard.evaluate(
        now=t0 + timedelta(minutes=6),
        weighted_temp=19.94,
        target_temp=20.2,
        boiler_burning=False,
        flow_temp=45.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.5,
        sensor_lag_minutes=6.0,
        dt_seconds=30.0,
    )

    # 1) At 21 min lag with 0.26°C deficit (19.94 vs 20.2, >0.15°C), v4.1.3 releases freeze immediately
    #    so sustained deficit never stalls PID integral or upward flow bumps (past 15m quiet window).
    t21 = t0 + timedelta(minutes=21)
    st_deficit, send_deficit, _ = guard.evaluate(
        now=t21,
        weighted_temp=19.94,
        target_temp=20.2,
        boiler_burning=False,
        flow_temp=40.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.5,
        sensor_lag_minutes=21.0,
        dt_seconds=30.0,
    )
    assert st_deficit.sensor_lag_guard_active is False
    assert send_deficit is True

    # Near target (20.08 vs 20.2, deficit 0.12°C <= 0.15°C): BLE lag guard still pauses upward bump
    st_hold, send_hold, _ = guard.evaluate(
        now=t21,
        weighted_temp=20.08,
        target_temp=20.2,
        boiler_burning=False,
        flow_temp=40.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.5,
        sensor_lag_minutes=21.0,
        dt_seconds=30.0,
    )
    assert st_hold.sensor_lag_guard_active is True
    assert send_hold is False

    # 2) Another intermittent burn around t+22m..t+27m keeps recent_burn_min >= 5m, yet at t+43m (>35m)
    #    with unchanged 0.12°C deficit -> thermal equilibrium stall, release freeze & allow upward bump
    for step in range(10):
        guard.evaluate(
            now=t0 + timedelta(minutes=22, seconds=30 * step),
            weighted_temp=20.08,
            target_temp=20.2,
            boiler_burning=True,
            flow_temp=65.0,
            breakdown=bd,
            command_spec=cmd,
            params=params,
            dt_seconds=30.0,
        )
    guard.evaluate(
        now=t0 + timedelta(minutes=27),
        weighted_temp=20.08,
        target_temp=20.2,
        boiler_burning=False,
        flow_temp=45.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.5,
        sensor_lag_minutes=27.0,
        dt_seconds=30.0,
    )
    t43 = t0 + timedelta(minutes=43)
    assert guard.get_recent_burn_minutes(t43) >= 5.0
    assert (
        is_sensor_lag_guard_active(
            arrival_boost_active=False,
            schedule_phase="steady",
            sensor_lag_minutes=43.0,
            recent_burn_min=guard.get_recent_burn_minutes(t43),
            weighted_temp=20.08,
            target_temp=20.2,
        )
        is False
    )
    st_rel, send_rel, _ = guard.evaluate(
        now=t43,
        weighted_temp=20.08,
        target_temp=20.2,
        boiler_burning=False,
        flow_temp=40.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.5,
        sensor_lag_minutes=43.0,
        dt_seconds=30.0,
    )
    assert st_rel.sensor_lag_guard_active is False
    assert send_rel is True

    # 3) Unified 12..35 min window (v4.1.0): 14 min protects against BLE lag near target,
    #    while >35 min stall (even near target 20.10 vs 20.2) releases synthetic unreported-rise hold.
    assert (
        is_sensor_lag_guard_active(
            arrival_boost_active=False,
            schedule_phase="steady",
            sensor_lag_minutes=14.0,
            recent_burn_min=6.0,
            weighted_temp=20.10,
            target_temp=20.2,
        )
        is True
    )
    assert (
        is_sensor_lag_guard_active(
            arrival_boost_active=False,
            schedule_phase="steady",
            sensor_lag_minutes=45.0,
            recent_burn_min=6.0,
            weighted_temp=20.10,
            target_temp=20.2,
        )
        is False
    )


def test_v410_preheat_grace_window_and_fallback() -> None:
    """Late arrival within 45 min grace keeps preheating_home; past grace falls back to eco_active; home resets normal."""
    from app.models import ShiftEvent
    from app.work_calendar import evaluate_commute_eco, find_active_shift

    params = ControllerParams(estimated_warmup_rate_c_per_h=0.45)
    wcal = WorkCalendarConfig(
        enabled=True,
        eco_target_temp=19.5,
        leave_early_minutes=60,
        commute_minutes=30,
        preheat_grace_minutes=45,
    )
    shift = ShiftEvent(
        summary="R580",
        depart_home_iso="2026-12-19T09:00:00+08:00",
        start_iso="2026-12-19T10:00:00+08:00",
        end_iso="2026-12-19T19:00:00+08:00",
        arrival_home_iso="2026-12-19T19:30:00+08:00",
    )
    bedtime_coast = datetime(2026, 12, 19, 22, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)

    # 1) 25 min late (19:55) with nobody home yet -> still inside 45 min grace, keep preheating
    t_grace = datetime(2026, 12, 19, 19, 55, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    assert find_active_shift(t_grace, [shift], 60, 45) is not None
    tgt_g, ph_g, _, cs_g = evaluate_commute_eco(
        now_utc=t_grace,
        base_target=20.3,
        base_phase="steady",
        base_detail="",
        current_temp=19.7,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal,
        shifts=[shift],
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast,
    )
    assert tgt_g == 20.3
    assert ph_g == "preheat"
    assert cs_g.state == "preheating_home"
    assert "保温等待归家" in cs_g.detail

    # 2) User arrives during grace (home_occupied=True) -> normal comfort
    tgt_h, ph_h, _, cs_h = evaluate_commute_eco(
        now_utc=t_grace,
        base_target=20.3,
        base_phase="steady",
        base_detail="",
        current_temp=19.7,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal,
        shifts=[shift],
        home_occupied=True,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast,
    )
    assert tgt_h == 20.3
    assert ph_h == "steady"
    assert cs_h.state == "normal"

    # 3) 50 min late (20:20) still away -> grace expired, fall back to eco_active
    t_after = datetime(2026, 12, 19, 20, 20, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    assert find_active_shift(t_after, [shift], 60, 45) is None
    wcal_any = wcal.model_copy(update={"away_mode_scope": "any_away"})
    tgt_a, ph_a, _, cs_a = evaluate_commute_eco(
        now_utc=t_after,
        base_target=20.3,
        base_phase="steady",
        base_detail="",
        current_temp=19.7,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal_any,
        shifts=[shift],
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast,
    )
    assert tgt_a == 19.5
    assert ph_a == "steady"
    assert cs_a.state == "eco_active"

    # 4) Late shift arriving <60 min before bedtime coast skips grace preheat
    shift_late = ShiftEvent(
        summary="R580",
        depart_home_iso="2026-12-19T11:00:00+08:00",
        start_iso="2026-12-19T12:00:00+08:00",
        end_iso="2026-12-19T21:00:00+08:00",
        arrival_home_iso="2026-12-19T21:30:00+08:00",
    )
    t_late = datetime(2026, 12, 19, 21, 40, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    tgt_l, _, _, cs_l = evaluate_commute_eco(
        now_utc=t_late,
        base_target=20.3,
        base_phase="steady",
        base_detail="",
        current_temp=19.7,
        outdoor_temp=4.0,
        params=params,
        cfg=wcal_any,
        shifts=[shift_late],
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=None,
        sync_error=None,
        override_active=False,
        bedtime_coast_start_utc=bedtime_coast,
    )
    assert tgt_l == 19.5
    assert cs_l.state == "eco_active"


def test_v410_guard_same_target_idempotency_and_ki_integral_cap() -> None:
    """After reset_command_cooldown(), skip resending identical gateway target; cap i_term to <= +11.5°C at ki=0.85."""
    from app.controller import DualLoopController
    from app.models import BoilerStatus, EntityBinding

    params = ControllerParams(ki=0.85, max_flow_temp=70.0, min_flow_temp=44.0)
    guard = AntiShortCycleGuard()
    guard.reset_command_cooldown()
    bd = ControllerBreakdown(
        active_driver_mode="flow_temp",
        desired_flow_temp=70.0,
        recommended_command_value=70.0,
        recommended_service="climate.set_temperature",
        recommended_entity="climate.vaillant",
    )
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.vaillant",
        "payload": {"entity_id": "climate.vaillant", "temperature": 70.0},
        "value": 70.0,
    }
    st, should_send, _ = guard.evaluate(
        now=datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc),
        weighted_temp=19.9,
        target_temp=20.3,
        boiler_burning=False,
        flow_temp=48.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=70.0,
    )
    assert should_send is False
    assert st.command_throttled is True

    # High ki=0.85 with sustained deficit caps i_term at +11.5°C (not +21.4°C)
    ctrl = DualLoopController()
    ent = EntityBinding(climate_entity="climate.vaillant", driver_mode="flow_temp")
    boiler = BoilerStatus(burning=False, flow_temp=45.0)
    last_bd = None
    for _ in range(40):
        last_bd, _ = ctrl.compute(
            weighted_temp=19.7,
            target_temp=20.2,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=18.0,  # mild outdoor so output stays below max_flow_temp saturation
            forecast_temp_2h=18.0,
            params=ControllerParams(ki=0.85, curve_intercept=30.0, max_flow_temp=75.0, min_flow_temp=40.0),
            entities=ent,
            boiler=boiler,
            dt_seconds=1800.0,
            allow_integral=True,
        )
    assert last_bd is not None
    assert last_bd.i_term <= 11.51


def test_v410_gas_ledger_realtime_yearly_and_jan1_reset(tmp_path) -> None:
    """Live yearly ledger tracks increments while cloud yearly is frozen; Beijing Jan 1 00:00 resets cleanly."""
    from app.billing import anchor_gas_billing_config, build_gas_billing_summary
    from app.gas_ledger import BeijingGasLedgerService
    from app.models import BoilerStatus, GasBillingConfig

    db = Database(db_path=tmp_path / "gas_v410.db")
    svc = BeijingGasLedgerService(db)

    # Dec 30 2026: initial snapshot with frozen cloud yearly=2428.5 (factor=0.077 -> raw=31539.0)
    t_dec30 = datetime(2026, 12, 30, 10, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    svc.update_ch_ledger(t_dec30, raw_today=100.0, raw_yesterday=90.0, raw_monthly=1500.0, factor=0.077, raw_yearly=31539.0)
    svc.update_dhw_ledger(t_dec30, raw_today=1.0, raw_yesterday=2.0, raw_monthly=120.0, raw_yearly=1020.0)

    boiler0 = BoilerStatus(
        gas_yearly_kwh=round(svc.get_ch_yearly_raw(t_dec30, 31539.0) * 0.077, 1),
        dhw_gas_yearly_kwh=round(svc.get_dhw_yearly_raw(t_dec30, 1020.0) * 1.0, 1),
    )
    cfg = anchor_gas_billing_config(
        GasBillingConfig(tier1_limit_m3=400.0, tier1_price=2.13, tier2_price=2.95, cycle_used_manual_m3=345.0),
        GasBillingConfig(),
        boiler0,
        t_dec30.astimezone(BEIJING_TZ),
    )
    assert cfg.cycle_anchor_year == 2026

    # Later on Dec 30: +1000 raw CH kWh burned (= +77 cal kWh = +7.7 m³), while cloud yearly stays frozen!
    t_dec30_b = datetime(2026, 12, 30, 22, 0, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    svc.update_ch_ledger(t_dec30_b, raw_today=1100.0, raw_yesterday=90.0, raw_monthly=1500.0, factor=0.077, raw_yearly=31539.0)
    boiler1 = BoilerStatus(
        gas_yearly_kwh=round(svc.get_ch_yearly_raw(t_dec30_b, 31539.0) * 0.077, 1),
        dhw_gas_yearly_kwh=round(svc.get_dhw_yearly_raw(t_dec30_b, 1020.0) * 1.0, 1),
    )
    sum1 = build_gas_billing_summary(cfg, boiler1, t_dec30_b.astimezone(BEIJING_TZ))
    assert sum1.manual_calibrated is True
    assert abs(sum1.cycle_used_m3 - 352.7) < 0.2

    # Beijing 2027-01-01 00:05: EU cloud yearly STILL reports stale 31539.0 / 1020.0!
    t_jan1 = datetime(2027, 1, 1, 0, 5, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    svc.update_ch_ledger(t_jan1, raw_today=1120.0, raw_yesterday=90.0, raw_monthly=1500.0, factor=0.077, raw_yearly=31539.0)
    svc.update_dhw_ledger(t_jan1, raw_today=1.5, raw_yesterday=2.0, raw_monthly=120.0, raw_yearly=1020.0)
    ch_y_2027 = svc.get_ch_yearly_raw(t_jan1, 31539.0)
    dhw_y_2027 = svc.get_dhw_yearly_raw(t_jan1, 1020.0)
    assert ch_y_2027 is not None and abs(ch_y_2027 - 20.0) < 0.1
    assert dhw_y_2027 is not None and abs(dhw_y_2027 - 0.5) < 0.1

    boiler_2027 = BoilerStatus(
        gas_yearly_kwh=round(ch_y_2027 * 0.077, 1),
        dhw_gas_yearly_kwh=round(dhw_y_2027 * 1.0, 1),
    )
    sum_2027 = build_gas_billing_summary(cfg, boiler_2027, t_jan1.astimezone(BEIJING_TZ))
    assert sum_2027.manual_calibrated is False
    assert sum_2027.active_tier == 1
    assert sum_2027.cycle_used_m3 < 1.0


def test_v410_learner_radiator_cycle_threshold_and_eco_isolation(tmp_path) -> None:
    """Radiator cycles_per_hour=2.5 does not widen hysteresis; eco_active under-temp does not bias home curve."""
    from app.learner import SelfLearningEngine

    db = Database(db_path=tmp_path / "learn_v410.db")
    t0 = datetime.now(timezone.utc) - timedelta(hours=10)
    for i in range(120):
        ts = t0 + timedelta(minutes=5 * i)
        # Alternate burning to yield ~2.5 ignitions/h in a 10h window (25 rising edges)
        burning = (i % 5) in (0, 1)
        # First 60 samples are eco_active with big cold deficit; last 60 are normal steady on target
        is_eco = i < 60
        db.insert_telemetry(
            ts=ts.isoformat(),
            outdoor_temp=5.0,
            forecast_temp_2h=5.0,
            weighted_temp=18.8 if is_eco else 20.2,
            target_temp=19.9 if is_eco else 20.2,
            indoor_slope_c_per_h=0.0,
            flow_temp=65.0,
            return_temp=59.0,
            boiler_burning=burning,
            active_driver_mode="flow_temp",
            recommended_output=65.0,
            applied_output=65.0,
            control_mode="active",
            room_temps={"living": 18.8 if is_eco else 20.2},
            guard_reason="双闭环预测稳态运行中",
            data_quality="clean",
            commute_state="eco_active" if is_eco else "normal",
        )

    params = ControllerParams(curve_slope=1.196, curve_intercept=37.95, hysteresis_c=0.2, ki=0.85, max_flow_temp=70.0)
    snap, _ = SelfLearningEngine(db).run_review(params, hours=24, apply_changes=False)
    assert snap.cycles_per_hour > 2.2 and snap.cycles_per_hour <= 3.8
    assert snap.new_params["hysteresis_c"] == 0.2
    assert snap.new_params["curve_intercept"] == 37.95
    assert snap.old_params["ki"] == 0.85
    assert snap.old_params["max_flow_temp"] == 70.0


def test_v412_eco_straddling_deadband_predictive_wake_and_lag_wake_fix() -> None:
    """Validate eco +0.10/-0.05 float-safe deadband, predictive wake gating, checkpointing, lag-wake fix, and closed-loop replay."""
    import random
    import statistics as st
    import numpy as np
    from app.guard import is_sensor_lag_guard_active
    from app.models import BoilerStatus, EntityBinding

    params = ControllerParams(hysteresis_c=0.25, min_flow_temp=44.0, standby_flow_temp=30.0, max_flow_temp=70.0)
    t0 = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)
    bd = ControllerBreakdown(
        active_driver_mode="flow_temp",
        desired_flow_temp=65.0,
        recommended_command_value=65.0,
        recommended_service="climate.set_temperature",
        recommended_entity="climate.vaillant",
    )
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.vaillant",
        "payload": {"entity_id": "climate.vaillant", "temperature": 65.0},
        "value": 65.0,
    }

    # 1) Float-epsilon exact boundary: 19.8 + 0.10 == 19.900000000000002 in IEEE 754
    for eco_flag, night_flag in ((True, False), (False, True)):
        gf = AntiShortCycleGuard()
        gf.mark_command_sent(t0 - timedelta(minutes=10), 65.0)
        st_f, send_f, cmd_f = gf.evaluate(
            now=t0,
            weighted_temp=19.9,
            target_temp=19.8,
            boiler_burning=False,
            flow_temp=38.0,
            breakdown=bd,
            command_spec=cmd,
            params=params,
            current_gateway_target=65.0,
            eco_active=eco_flag,
            night_schedule_active=night_flag,
        )
        assert st_f.state == "deadband_hold"
        assert send_f is True
        assert cmd_f["value"] == 30.0

    # 2) Predictive wake gating: hold duration >= 8 min and slope <= -0.30°C/h
    gp = AntiShortCycleGuard()
    gp.mark_command_sent(t0 - timedelta(minutes=10), 65.0)
    st_enter, send_enter, cmd_enter = gp.evaluate(
        now=t0,
        weighted_temp=19.60,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=38.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.0,
        eco_active=True,
    )
    assert st_enter.state == "deadband_hold"
    assert send_enter is True and cmd_enter["value"] == 30.0
    gp.mark_command_sent(t0, 30.0)

    # Held only 5 min (< 8 min) with steep slope -> stays in hold
    st_short, _, _ = gp.evaluate(
        now=t0 + timedelta(minutes=5),
        weighted_temp=19.52,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=30.0,
        eco_active=True,
        indoor_slope_c_per_h=-1.0,
    )
    assert st_short.state == "deadband_hold"

    # Held 10 min (>= 8 min) but mild slope (-0.20 > -0.30) -> stays in hold
    st_mild, _, _ = gp.evaluate(
        now=t0 + timedelta(minutes=10),
        weighted_temp=19.52,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=30.0,
        eco_active=True,
        indoor_slope_c_per_h=-0.20,
    )
    assert st_mild.state == "deadband_hold"

    # 3) Warm-restart checkpoint preserves deadband_hold_since & backfills missing legacy field
    saved = gp.export_state()
    assert saved["deadband_hold_since"] == t0.isoformat()
    gp_restored = AntiShortCycleGuard()
    gp_restored.restore_state(saved, t0 + timedelta(minutes=11))
    assert gp_restored._deadband_hold_since == t0

    legacy_saved = dict(saved)
    legacy_saved.pop("deadband_hold_since", None)
    gp_legacy = AntiShortCycleGuard()
    t_backfill = t0 + timedelta(minutes=12)
    gp_legacy.restore_state(legacy_saved, t_backfill)
    assert gp_legacy._deadband_hold_since == t_backfill

    # Trigger predictive wake at 10 min with slope=-0.80 (19.52 - 0.20 = 19.32 <= 19.45)
    st_pw, send_pw, cmd_pw = gp_restored.evaluate(
        now=t0 + timedelta(minutes=10),
        weighted_temp=19.52,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=30.0,
        eco_active=True,
        indoor_slope_c_per_h=-0.80,
    )
    assert st_pw.state == "idle"
    assert send_pw is True
    assert cmd_pw["value"] == 65.0
    assert "离家节能预测唤醒" in st_pw.reason
    gp_restored.mark_command_sent(t0 + timedelta(minutes=10), 65.0)

    # Next tick 30s later at 19.52 with active sensor lag (15m, 6m burn) stays idle (no bounce back)
    for k in range(12):
        gp_restored._burn_history.append((t0 + timedelta(minutes=10) - timedelta(seconds=30 * (k + 1)), 30.0))
    st_next, _, _ = gp_restored.evaluate(
        now=t0 + timedelta(minutes=10, seconds=30),
        weighted_temp=19.52,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.0,
        eco_active=True,
        sensor_lag_minutes=15.0,
        indoor_slope_c_per_h=-0.80,
    )
    assert st_next.state == "idle"

    # 4) sensor_lag_guard must NOT block wake-up from 30°C standby, while still blocking mid-heat bump
    gl = AntiShortCycleGuard()
    gl.mark_command_sent(t0 - timedelta(minutes=25), 65.0)
    st_l_hold, _, _ = gl.evaluate(
        now=t0 - timedelta(minutes=15),
        weighted_temp=19.60,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=38.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.0,
        eco_active=True,
    )
    assert st_l_hold.state == "deadband_hold"
    gl.mark_command_sent(t0 - timedelta(minutes=15), 30.0)
    for k in range(16):
        gl._burn_history.append((t0 - timedelta(seconds=30 * (k + 1)), 30.0))
    st_l_wake, send_l_wake, cmd_l_wake = gl.evaluate(
        now=t0,
        weighted_temp=19.32,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=30.0,
        eco_active=True,
        sensor_lag_minutes=22.0,
        indoor_slope_c_per_h=-0.10,
    )
    assert st_l_wake.state == "idle"
    assert send_l_wake is True
    assert cmd_l_wake["value"] == 65.0

    # Mid-heating bump (54 -> 58°C) stays suppressed by sensor_lag_guard
    gm = AntiShortCycleGuard()
    for k in range(16):
        gm._burn_history.append((t0 - timedelta(seconds=30 * (k + 1)), 30.0))
    gm.mark_command_sent(t0 - timedelta(minutes=10), 54.0)
    bd_58 = bd.model_copy(update={"desired_flow_temp": 58.0, "recommended_command_value": 58.0})
    cmd_58 = dict(cmd, value=58.0, payload={"entity_id": "climate.vaillant", "temperature": 58.0})
    st_mid, send_mid, _ = gm.evaluate(
        now=t0,
        weighted_temp=19.40,
        target_temp=19.50,
        boiler_burning=False,
        flow_temp=42.0,
        breakdown=bd_58,
        command_spec=cmd_58,
        params=params,
        current_gateway_target=54.0,
        eco_active=True,
        sensor_lag_minutes=22.0,
    )
    assert st_mid.sensor_lag_guard_active is True
    assert send_mid is False

    # 5) Closed-loop regression replay using real DualLoopController + AntiShortCycleGuard
    # Calibrated radiator + room plant @ Tout=2.5°C, target=19.5°C across 3 seeds
    real_params = ControllerParams(
        kp=3.2,
        ki=0.85,
        kd=2.92,
        curve_slope=1.196,
        curve_intercept=37.95,
        min_flow_temp=44.0,
        standby_flow_temp=30.0,
        max_flow_temp=70.0,
        hysteresis_c=0.25,
    )
    entities = EntityBinding(climate_entity="climate.vaillant", driver_mode="flow_temp")
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    means, mins, ign_rates = [], [], []
    for seed in (0, 1, 2):
        rnd = random.Random(seed)
        temp_room = 19.6
        temp_rad = 35.0
        next_l, next_b = 0, 0
        s_l, s_b = round(temp_room, 1), round(temp_room + 0.1, 1)
        last_chg = 0
        hist = []
        ctrl = DualLoopController()
        grd = AntiShortCycleGuard()
        gw_t = 64.0
        req_since = None
        burn_prev = False
        ign = 0
        true_temps = []
        hours = 10
        target = 19.5
        for m in range(hours * 60):
            now = t0 + timedelta(minutes=m)
            if m >= next_l:
                nv = round(temp_room, 1)
                if nv != s_l:
                    last_chg = m
                s_l = nv
                next_l = m + rnd.randint(12, 20)
            if m >= next_b:
                s_b = round(temp_room + 0.1, 1)
                next_b = m + rnd.randint(12, 20)
            w_t = round(0.8 * s_l + 0.2 * s_b, 2)
            hist.append((m, w_t))
            hist = [(x, y) for x, y in hist if x >= m - 25]
            if len(hist) >= 3 and hist[-1][0] - hist[0][0] >= 2:
                xs = np.array([x for x, _ in hist]) / 60.0
                ys = np.array([y for _, y in hist])
                slp = float(max(-6.0, min(6.0, np.polyfit(xs, ys, 1)[0])))
            else:
                slp = 0.0

            def _is_burn(mm: int, is_hold: bool) -> bool:
                if is_hold or req_since is None or mm - req_since < 3:
                    return False
                return ((mm - req_since - 3) % 15) < 10

            burning = _is_burn(m, grd.in_deadband_hold)
            lag_m = float(m - last_chg)
            rec_burn = grd.get_recent_burn_minutes(now, window_minutes=35)
            lag_freeze = bool(
                w_t < target
                and is_sensor_lag_guard_active(
                    arrival_boost_active=False,
                    schedule_phase="steady",
                    sensor_lag_minutes=lag_m,
                    recent_burn_min=rec_burn,
                    weighted_temp=w_t,
                    target_temp=target,
                )
            )
            boiler = BoilerStatus(
                burning=burning,
                flow_temp=round(temp_rad + (4.0 if burning else 0.0), 1),
                return_temp=round(temp_rad - (2.0 if burning else 0.0), 1),
                flow_setpoint=gw_t,
                climate_target_temp=gw_t,
            )
            bd_c, cmd_c = ctrl.compute(
                weighted_temp=w_t,
                target_temp=target,
                indoor_slope_c_per_h=slp,
                outdoor_temp=2.5,
                forecast_temp_2h=2.5,
                params=real_params,
                entities=entities,
                boiler=boiler,
                climate_attrs=climate_attrs,
                dt_seconds=60.0,
                allow_integral=(not grd.in_deadband_hold) and (not lag_freeze),
                schedule_phase="steady",
            )
            _, s_send, s_cmd = grd.evaluate(
                now=now,
                weighted_temp=w_t,
                target_temp=target,
                boiler_burning=burning,
                flow_temp=boiler.flow_temp,
                breakdown=bd_c,
                command_spec=cmd_c,
                params=real_params,
                schedule_phase="steady",
                boiler_min_flow_temp=30.0,
                current_gateway_target=gw_t,
                return_temp=boiler.return_temp,
                eco_active=True,
                sensor_lag_minutes=lag_m,
                dt_seconds=60.0,
                indoor_slope_c_per_h=slp,
            )
            if s_send:
                val = float(s_cmd["value"])
                grd.mark_command_sent(now, val)
                gw_t = val
            if grd.in_deadband_hold:
                req_since = None
            elif req_since is None:
                req_since = m
            burning_now = _is_burn(m, grd.in_deadband_hold)
            if burning_now and not burn_prev:
                ign += 1
            burn_prev = burning_now
            h = 1.0 / 60.0
            if burning_now:
                temp_rad += (60.0 - temp_rad) / (12.0 / 60.0) * h
            else:
                temp_rad += -2.5 * (temp_rad - temp_room) * h * 0.5
            temp_room += (0.07 * (temp_rad - temp_room) - 0.11 * (temp_room - 2.5)) * h
            if m >= 120:
                true_temps.append(temp_room)
        means.append(st.mean(true_temps))
        mins.append(min(true_temps))
        ign_rates.append(ign / hours)

    assert st.mean(means) >= 19.40
    assert min(mins) >= 19.10
    assert st.mean(ign_rates) <= 3.5


def test_v413_daytime_deadband_bleed_preheat_lag_and_persistent_deficit(tmp_path) -> None:
    """Validate v4.1.3 fixes against daytime 0-standby short-cycle trap."""
    from app.guard import is_sensor_lag_guard_active
    from app.models import BoilerStatus, EntityBinding

    # 1) Controller: negative integral unwinds toward 0 during saturated_high;
    #    positive integral does not bleed at 20.18/20.30 (error=+0.12), only at <= 0.0
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.vaillant", driver_mode="flow_temp")
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    params = ControllerParams(
        kp=3.2,
        ki=0.85,
        kd=2.92,
        curve_slope=1.10,
        curve_intercept=40.5,
        forecast_weight=0.15,
        min_flow_temp=44.0,
        standby_flow_temp=30.0,
        max_flow_temp=70.0,
        hysteresis_c=0.20,
        deficit_relax_c=0.20,
        deficit_relax_minutes=30,
    )
    boiler = BoilerStatus(burning=False, flow_temp=40.0)
    ctrl._integral = -1.0
    bd_sat, _ = ctrl.compute(
        weighted_temp=18.8,
        target_temp=20.3,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=-1.0,
        forecast_temp_2h=-1.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert bd_sat.desired_flow_temp == 70.0
    assert -1.0 < ctrl._integral <= 0.0
    # Keep unwinding but never cross above 0.0 while saturated_high
    for _ in range(20):
        ctrl.compute(
            weighted_temp=18.8,
            target_temp=20.3,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=-1.0,
            forecast_temp_2h=-1.0,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=300.0,
        )
    assert ctrl._integral == 0.0

    ctrl._integral = 1.5
    ctrl.compute(
        weighted_temp=20.18,
        target_temp=20.30,
        indoor_slope_c_per_h=0.20,
        outdoor_temp=7.0,
        forecast_temp_2h=7.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert ctrl._integral > 1.5  # still warming below target -> no premature bleed

    i_before = ctrl._integral
    ctrl.compute(
        weighted_temp=20.30,
        target_temp=20.30,
        indoor_slope_c_per_h=0.20,
        outdoor_temp=7.0,
        forecast_temp_2h=7.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert ctrl._integral < i_before  # bleeds once target reached

    # 2) Daytime deadband capped at +0.12 / -0.12 even when params.hysteresis_c=0.20
    t0 = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
    bd = ControllerBreakdown(
        active_driver_mode="flow_temp",
        desired_flow_temp=66.0,
        recommended_command_value=66.0,
        recommended_service="climate.set_temperature",
        recommended_entity="climate.vaillant",
    )
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.vaillant",
        "payload": {"entity_id": "climate.vaillant", "temperature": 66.0},
        "value": 66.0,
    }
    gd = AntiShortCycleGuard()
    gd.mark_command_sent(t0 - timedelta(minutes=10), 66.0)
    st_hold, send_hold, cmd_hold = gd.evaluate(
        now=t0,
        weighted_temp=20.42,
        target_temp=20.30,
        boiler_burning=False,
        flow_temp=40.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=66.0,
    )
    assert st_hold.state == "deadband_hold"
    assert send_hold is True and cmd_hold["value"] == 30.0
    gd.mark_command_sent(t0, 30.0)

    st_stay, _, _ = gd.evaluate(
        now=t0 + timedelta(minutes=5),
        weighted_temp=20.19,
        target_temp=20.30,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=30.0,
    )
    assert st_stay.state == "deadband_hold"

    st_wake, send_wake, cmd_wake = gd.evaluate(
        now=t0 + timedelta(minutes=10),
        weighted_temp=20.18,
        target_temp=20.30,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=30.0,
    )
    assert st_wake.state == "idle"
    assert send_wake is True and cmd_wake["value"] == 66.0

    # 3) Preheat exempts lag guard and releases stale deadband_hold below target+0.05
    assert (
        is_sensor_lag_guard_active(
            arrival_boost_active=False,
            schedule_phase="preheat",
            sensor_lag_minutes=18.0,
            recent_burn_min=8.0,
            weighted_temp=19.89,
            target_temp=19.80,
        )
        is False
    )
    gp = AntiShortCycleGuard()
    gp._in_deadband_hold = True
    gp.mark_command_sent(t0 - timedelta(minutes=15), 30.0)
    st_pre_rel, send_pre_rel, cmd_pre_rel = gp.evaluate(
        now=t0,
        weighted_temp=19.84,
        target_temp=19.80,
        boiler_burning=False,
        flow_temp=36.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        schedule_phase="preheat",
        current_gateway_target=30.0,
        sensor_lag_minutes=18.0,
    )
    assert st_pre_rel.state == "idle"
    assert send_pre_rel is True and cmd_pre_rel["value"] == 66.0

    st_pre_hot, _, _ = gp.evaluate(
        now=t0 + timedelta(minutes=10),
        weighted_temp=20.42,
        target_temp=20.30,
        boiler_burning=False,
        flow_temp=40.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        schedule_phase="preheat",
        current_gateway_target=66.0,
    )
    assert st_pre_hot.state == "deadband_hold"

    # 4) _deficit_since survives intermittent ch_burning=True cycles
    gt = AntiShortCycleGuard()
    gt.mark_command_sent(t0 - timedelta(minutes=10), 65.0)
    gt.evaluate(
        now=t0,
        weighted_temp=19.95,
        target_temp=20.30,
        boiler_burning=False,
        flow_temp=38.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.0,
    )
    # 10-min burn cycle must NOT clear _deficit_since
    gt.evaluate(
        now=t0 + timedelta(minutes=12),
        weighted_temp=19.95,
        target_temp=20.30,
        boiler_burning=True,
        flow_temp=66.0,
        breakdown=bd,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.0,
    )
    bd_66 = bd.model_copy(update={"desired_flow_temp": 66.0, "recommended_command_value": 66.0})
    st_def, send_def, _ = gt.evaluate(
        now=t0 + timedelta(minutes=31),
        weighted_temp=19.95,
        target_temp=20.30,
        boiler_burning=False,
        flow_temp=40.0,
        breakdown=bd_66,
        command_spec=cmd,
        params=params,
        current_gateway_target=65.0,
        boiler_burn_status_code=0,
    )
    assert st_def.deficit_relaxed is True
    assert st_def.deficit_duration_min >= 30
    assert send_def is True

    # 5) Learner allows curve_intercept up to 42.5 and apply_param_dict restores ki & max_flow_temp
    db = Database(db_path=tmp_path / "learn_v413.db")
    base_t = datetime.now(timezone.utc) - timedelta(hours=10)
    for i in range(60):
        db.insert_telemetry(
            ts=(base_t + timedelta(minutes=5 * i)).isoformat(),
            outdoor_temp=5.0,
            forecast_temp_2h=5.0,
            weighted_temp=19.5,
            target_temp=20.3,
            indoor_slope_c_per_h=0.0,
            flow_temp=62.0,
            return_temp=57.0,
            boiler_burning=(i % 4 == 0),
            active_driver_mode="flow_temp",
            recommended_output=62.0,
            applied_output=62.0,
            control_mode="active",
            room_temps={"living": 19.5},
            guard_reason="双闭环预测稳态运行中",
            data_quality="clean",
            commute_state="normal",
        )
    learner = SelfLearningEngine(db)
    snap, _ = learner.run_review(
        ControllerParams(curve_intercept=41.8, ki=0.85, max_flow_temp=70.0),
        hours=24,
        apply_changes=False,
    )
    assert snap.new_params["curve_intercept"] == 42.5
    restored = learner.apply_param_dict(
        ControllerParams(ki=0.45, max_flow_temp=62.0),
        {"ki": 0.85, "max_flow_temp": 70.0, "curve_intercept": 40.5},
    )
    assert restored.ki == 0.85
    assert restored.max_flow_temp == 70.0
    assert restored.curve_intercept == 40.5



