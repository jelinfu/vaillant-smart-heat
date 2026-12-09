"""FastAPI endpoint integration tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_api_end_to_end_demo_flow(tmp_path):
    app = create_app(db_path=tmp_path / "api_test.db", start_background=False)
    client = TestClient(app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    status = r_status.json()
    assert status["connection_mode"] == "demo"
    assert status["control_mode"] == "shadow"
    assert len(status["rooms"]) == 4

    r_scan = client.get("/api/discovery/scan")
    assert r_scan.status_code == 200
    scan = r_scan.json()
    assert scan["resolved_driver_mode"] == "flow_temp"
    assert len(scan["suggested_rooms"]) == 4

    r_tel = client.get("/api/telemetry?hours=24")
    assert r_tel.status_code == 200
    assert r_tel.json()["count"] >= 200

    # Manual override
    r_ov = client.post("/api/override", json={"active": True, "target_temp": 22.0, "duration_minutes": 60, "reason": "测试升温"})
    assert r_ov.status_code == 200
    assert r_ov.json()["override"]["target_temp"] == 22.0

    # Trigger learning & rollback
    r_learn = client.post("/api/learning/run")
    assert r_learn.status_code == 200
    snap = r_learn.json()
    assert snap["id"] is not None

    r_rb = client.post(f"/api/learning/rollback/{snap['id']}")
    assert r_rb.status_code == 200

    # Notify service discovery & test push in demo mode
    r_ns = client.get("/api/discovery/notify-services")
    assert r_ns.status_code == 200
    services = r_ns.json()["services"]
    assert "notify.mobile_app_demo_iphone" in services

    cfg = client.get("/api/config").json()
    cfg["ha"]["notify_service"] = services[0]
    client.put("/api/config/ha", json=cfg["ha"])
    r_nt = client.post("/api/notify/test")
    assert r_nt.status_code == 200
    assert r_nt.json()["ok"] is True


def test_ha_client_connector_prefers_ipv4_for_mdns():
    import socket
    from app.ha_client import preferred_socket_family

    assert preferred_socket_family("http://homeassistant.local:8123") == socket.AF_INET
    assert preferred_socket_family("http://192.168.1.100:8123") == socket.AF_INET
    assert preferred_socket_family("http://[::1]:8123") == socket.AF_INET6


def test_boiler_status_applies_gas_calibration_factor(tmp_path):
    from app.database import Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "gas_cal.db")
    engine = HeatingEngine(db)
    engine.config.entities.gas_today_sensor = "sensor.gas_today"
    engine.config.entities.gas_yesterday_sensor = "sensor.gas_yesterday"
    engine.config.entities.gas_monthly_sensor = "sensor.gas_monthly"
    engine.config.params.gas_calibration_factor = 0.3

    states_map = {
        "sensor.gas_today": {"entity_id": "sensor.gas_today", "state": "100.0"},
        "sensor.gas_yesterday": {"entity_id": "sensor.gas_yesterday", "state": "400.0"},
        "sensor.gas_monthly": {"entity_id": "sensor.gas_monthly", "state": "2000.0"},
    }
    boiler, _ = engine._parse_boiler_status(states_map)
    assert boiler.gas_today_kwh == 30.0
    assert boiler.gas_yesterday_kwh == 120.0
    assert boiler.gas_monthly_kwh == 600.0
    assert boiler.gas_raw_yesterday_kwh == 400.0
    assert boiler.gas_calibration_factor == 0.3


def test_parse_boiler_status_excludes_dhw_from_ch_burning(tmp_path):
    from app.database import Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "dhw_filter.db")
    engine = HeatingEngine(db)
    engine.config.entities.climate_entity = "climate.zhi_neng_wang_guan"
    engine.config.entities.flame_sensor = "sensor.familyconnect_burner_modulation"

    # 1) Real Vaillant DHW firing: burner modulation active (36%), burn_status=14, climate idle
    states_dhw = {
        "climate.zhi_neng_wang_guan": {
            "entity_id": "climate.zhi_neng_wang_guan",
            "state": "heat",
            "attributes": {"hvac_action": "idle", "temperature": 30.0},
        },
        "sensor.familyconnect_burner_modulation": {
            "entity_id": "sensor.familyconnect_burner_modulation",
            "state": "36",
            "attributes": {"unit_of_measurement": "%"},
        },
        "sensor.zhi_neng_wang_guan_burn_status": {
            "entity_id": "sensor.zhi_neng_wang_guan_burn_status",
            "state": "14",
            "attributes": {},
        },
    }
    b_dhw, _ = engine._parse_boiler_status(states_dhw)
    assert b_dhw.dhw_active is True
    assert b_dhw.burning is False
    assert b_dhw.modulation_pct == 36.0

    # 2) Without burn_status entity: modulation active + climate hvac_action=idle -> still classified as DHW
    states_dhw_no_code = {
        "climate.zhi_neng_wang_guan": states_dhw["climate.zhi_neng_wang_guan"],
        "sensor.familyconnect_burner_modulation": {
            "entity_id": "sensor.familyconnect_burner_modulation",
            "state": "45",
            "attributes": {"unit_of_measurement": "%"},
        },
    }
    b_dhw2, _ = engine._parse_boiler_status(states_dhw_no_code)
    assert b_dhw2.dhw_active is True
    assert b_dhw2.burning is False

    # 3) Genuine CH heating: burn_status=4, climate hvac_action=heating -> CH burning True, DHW False
    states_ch = {
        "climate.zhi_neng_wang_guan": {
            "entity_id": "climate.zhi_neng_wang_guan",
            "state": "heat",
            "attributes": {"hvac_action": "heating", "temperature": 50.0},
        },
        "sensor.familyconnect_burner_modulation": {
            "entity_id": "sensor.familyconnect_burner_modulation",
            "state": "100",
            "attributes": {"unit_of_measurement": "%"},
        },
        "sensor.zhi_neng_wang_guan_burn_status": {
            "entity_id": "sensor.zhi_neng_wang_guan_burn_status",
            "state": "4",
            "attributes": {},
        },
    }
    b_ch, _ = engine._parse_boiler_status(states_ch)
    assert b_ch.dhw_active is False
    assert b_ch.burning is True
    assert b_ch.modulation_pct == 100.0


def test_beijing_midnight_gas_reset_and_vaillant_midday_rollover(tmp_path):
    from datetime import datetime, timedelta, timezone
    from app.database import BEIJING_TZ, Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "bj_gas.db")
    engine = HeatingEngine(db)
    engine.config.entities.gas_today_sensor = "sensor.gas_today"
    engine.config.entities.gas_yesterday_sensor = "sensor.gas_yesterday"
    engine.config.entities.gas_monthly_sensor = "sensor.gas_monthly"
    engine.config.params.gas_calibration_factor = 1.0

    def make_states(today_val: float, yest_val: float = 50.0, mon_val: float = 1200.0):
        return {
            "sensor.gas_today": {"entity_id": "sensor.gas_today", "state": str(today_val)},
            "sensor.gas_yesterday": {"entity_id": "sensor.gas_yesterday", "state": str(yest_val)},
            "sensor.gas_monthly": {"entity_id": "sensor.gas_monthly", "state": str(mon_val)},
        }

    # 1) Start near Beijing 00:05 on 2026-12-30 (full Beijing day), accumulate to 600,
    #    then Vaillant resets mid-day at 13:20 (600 -> 15) -> Beijing today becomes 615
    t0_utc = datetime(2026, 12, 30, 0, 5, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b0, _ = engine._parse_boiler_status(make_states(0.0, 50.0, 1000.0), now_utc=t0_utc)
    assert b0.gas_today_kwh == 0.0

    t_mid_utc = datetime(2026, 12, 30, 13, 15, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b1, _ = engine._parse_boiler_status(make_states(600.0, 50.0, 1600.0), now_utc=t_mid_utc)
    assert b1.gas_today_kwh == 600.0
    assert b1.gas_monthly_kwh == 1600.0

    t_roll_utc = datetime(2026, 12, 30, 13, 20, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b2, _ = engine._parse_boiler_status(make_states(15.0, 600.0, 1615.0), now_utc=t_roll_utc)
    assert b2.gas_today_kwh == 615.0
    assert b2.gas_monthly_kwh == 1615.0

    # 2) Cross Beijing 00:00 (2026-12-30 23:55 -> 2026-12-31 00:01) even while Vaillant raw hasn't reset
    t_pre_mid = datetime(2026, 12, 30, 23, 55, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b3, _ = engine._parse_boiler_status(make_states(15.0, 600.0, 1615.0), now_utc=t_pre_mid)
    assert b3.gas_today_kwh == 615.0

    t_after_mid = datetime(2026, 12, 31, 0, 1, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b4, _ = engine._parse_boiler_status(make_states(15.0, 600.0, 1615.0), now_utc=t_after_mid)
    assert b4.gas_today_kwh == 0.0
    assert b4.gas_yesterday_kwh == 615.0
    assert b4.gas_monthly_kwh == 1615.0

    # Accumulate 20 kWh on 2026-12-31 before New Year midnight
    t_dec31_end = datetime(2026, 12, 31, 23, 55, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b5, _ = engine._parse_boiler_status(make_states(35.0, 600.0, 1635.0), now_utc=t_dec31_end)
    assert b5.gas_today_kwh == 20.0
    assert b5.gas_monthly_kwh == 1635.0

    # 3) Cross Beijing 1st of month 00:00 (2026-12-31 23:55 -> 2027-01-01 00:01) -> monthly resets too
    t_jan1 = datetime(2027, 1, 1, 0, 1, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    b6, _ = engine._parse_boiler_status(make_states(35.0, 600.0, 1635.0), now_utc=t_jan1)
    assert b6.gas_today_kwh == 0.0
    assert b6.gas_yesterday_kwh == 20.0
    assert b6.gas_monthly_kwh == 0.0

    # 4) GET /api/telemetry?scope=today filters strictly from Beijing 00:00:00 today onward
    app = create_app(db_path=tmp_path / "scope_today.db", start_background=False)
    app.state.engine.db.clear_all_telemetry()
    now_bj = datetime.now(timezone.utc).astimezone(BEIJING_TZ)
    midnight_bj = now_bj.replace(hour=0, minute=0, second=0, microsecond=0)
    yest_pt = (midnight_bj - timedelta(minutes=10)).astimezone(timezone.utc).isoformat()
    today_pt = (midnight_bj + timedelta(minutes=5)).astimezone(timezone.utc).isoformat()
    app.state.engine.db.insert_telemetry(
        yest_pt, 10.0, 10.0, 19.8, 20.0, 0.0, 32.0, 30.0, False, "flow_temp", 30.0, 30.0, "active", {}, "ok"
    )
    app.state.engine.db.insert_telemetry(
        today_pt, 11.0, 11.0, 20.1, 20.5, 0.1, 52.0, 46.0, True, "flow_temp", 52.0, 52.0, "active", {}, "ok"
    )
    client = TestClient(app)
    r_today = client.get("/api/telemetry?scope=today")
    assert r_today.status_code == 200
    body = r_today.json()
    assert body["scope"] == "today"
    assert body["count"] == 1
    assert body["items"][0]["ts"] == today_pt


def test_ha_client_supervisor_priority_and_ws_url(monkeypatch):
    from app.ha_client import HAClient
    from app.models import HAConfig

    monkeypatch.setenv("SUPERVISOR_TOKEN", "sup_secret_tok")
    client = HAClient(
        HAConfig(connection_mode="ha", ha_url="http://homeassistant.local:8123", ha_token="old_mac_token")
    )
    creds = client._effective_base_and_token()
    assert creds["url"] == "http://supervisor/core"
    assert creds["token"] == "sup_secret_tok"
    assert client._build_ws_url(creds["url"]) == "ws://supervisor/core/websocket"

    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    creds_local = client._effective_base_and_token()
    assert creds_local["url"] == "http://homeassistant.local:8123"
    assert client._build_ws_url(creds_local["url"]) == "ws://homeassistant.local:8123/api/websocket"


def test_manual_override_resets_guard_cooldown(tmp_path):
    import asyncio
    from datetime import datetime, timezone
    from app.database import Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "override_reset.db")
    engine = HeatingEngine(db)
    now = datetime.now(timezone.utc)
    engine.guard.mark_command_sent(now, 44.0)
    assert engine.guard._last_command_at is not None

    asyncio.run(engine.set_override(True, 22.5, 60, "回家速热"))
    # set_override calls reset_command_cooldown() before step_once, so last_applied_output refreshes immediately
    assert engine._last_applied_output is None or engine.guard._last_command_at is not None
    # Verify reset occurred directly when guard is evaluated without step side effects
    called = []
    orig_reset = engine.guard.reset_command_cooldown

    def spy_reset():
        called.append(True)
        orig_reset()

    engine.guard.reset_command_cooldown = spy_reset
    asyncio.run(engine.set_override(False, 21.0, 60, ""))
    assert called == [True]


def test_learning_approval_workflow_and_timer_persistence(tmp_path):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from app.database import Database
    from app.engine import HeatingEngine

    asyncio.set_event_loop(asyncio.new_event_loop())
    db_path = tmp_path / "learn_approval.db"
    app = create_app(db_path=db_path, start_background=False)
    client = TestClient(app)

    # Clear seeded baseline and inject biased cold samples + burning slope 0.35°C/h
    db = app.state.db
    db.clear_all_telemetry()
    cfg = client.get("/api/config").json()
    params = cfg["params"]
    params["estimated_warmup_rate_c_per_h"] = 0.45
    assert params["auto_apply_learning"] is False
    r_p = client.put("/api/config/params", json=params)
    assert r_p.status_code == 200
    orig_intercept = r_p.json()["params"]["curve_intercept"]

    now = datetime.now(timezone.utc)
    for i in range(20):
        ts = (now - timedelta(minutes=5 * (20 - i))).isoformat()
        db.insert_telemetry(
            ts=ts,
            outdoor_temp=8.0,
            forecast_temp_2h=8.0,
            weighted_temp=19.8,  # -0.7C below 20.5C target -> triggers positive bias adjustment
            target_temp=20.5,
            indoor_slope_c_per_h=0.35,
            flow_temp=48.0,
            return_temp=40.0,
            boiler_burning=True,
            active_driver_mode="flow_temp",
            recommended_output=48.0,
            applied_output=48.0,
            control_mode="active",
            room_temps={"entryway": 19.8},
            guard_reason="稳态运行",
            data_quality="clean",
            gas_today_kwh=5.0,
        )

    # 1. Default auto_apply_learning=False -> run creates 'pending' proposal without mutating live params
    r_run = client.post("/api/learning/run")
    assert r_run.status_code == 200
    snap1 = r_run.json()
    assert snap1["applied"] is False
    assert snap1["status"] == "pending"
    assert snap1["new_params"]["curve_intercept"] > snap1["old_params"]["curve_intercept"]
    # Verify warmup rate floor allows staying below 0.5 (0.8*0.45 + 0.2*0.35 = 0.43)
    assert snap1["new_params"]["estimated_warmup_rate_c_per_h"] <= 0.45

    cfg_after_run = client.get("/api/config").json()
    assert cfg_after_run["params"]["curve_intercept"] == orig_intercept

    # 2. Apply suggestion -> live params updated and snapshot becomes 'applied'
    r_apply = client.post(f"/api/learning/apply/{snap1['id']}")
    assert r_apply.status_code == 200
    assert r_apply.json()["curve_intercept"] == snap1["new_params"]["curve_intercept"]
    hist1 = client.get("/api/learning/history").json()
    assert hist1[0]["status"] == "applied"
    assert hist1[0]["applied"] is True

    # 3. Rollback -> restores old_params and marks 'rolled_back'
    r_rb = client.post(f"/api/learning/rollback/{snap1['id']}")
    assert r_rb.status_code == 200
    assert r_rb.json()["curve_intercept"] == orig_intercept
    hist2 = client.get("/api/learning/history").json()
    assert hist2[0]["status"] == "rolled_back"
    assert hist2[0]["applied"] is False

    # 4. Run again and dismiss -> stays at orig_intercept and marks 'dismissed'
    snap2 = client.post("/api/learning/run").json()
    assert snap2["status"] == "pending"
    r_dis = client.post(f"/api/learning/dismiss/{snap2['id']}")
    assert r_dis.status_code == 200
    assert r_dis.json()["ok"] is True
    hist3 = client.get("/api/learning/history").json()
    assert hist3[0]["status"] == "dismissed"
    assert client.get("/api/config").json()["params"]["curve_intercept"] == orig_intercept

    # 5. Restart restores _last_learning_run from latest learning_history snapshot timestamp
    restarted_engine = HeatingEngine(Database(db_path=db_path))
    assert restarted_engine._last_learning_run is not None
    expected_ts = datetime.fromisoformat(hist3[0]["ts"]).astimezone(timezone.utc)
    assert abs((restarted_engine._last_learning_run - expected_ts).total_seconds()) < 1.0


def test_gateway_diagnostics_dhw_control_and_dhw_gas(tmp_path):
    import asyncio
    from app.database import Database
    from app.engine import HeatingEngine

    asyncio.set_event_loop(asyncio.new_event_loop())
    db = Database(db_path=tmp_path / "diag_dhw.db")
    cfg = db.load_config()
    cfg.params.gas_calibration_factor = 0.04
    cfg.params.dhw_gas_calibration_factor = 1.5
    db.save_config(cfg)

    engine = HeatingEngine(db)
    states_map = {
        "climate.zhi_neng_wang_guan": {"entity_id": "climate.zhi_neng_wang_guan", "state": "heat", "attributes": {"min_temp": 30, "max_temp": 75, "target_temp_step": 0.5, "hvac_action": "idle", "temperature": 44}},
        "sensor.zhi_neng_wang_guan_pump_status": {"entity_id": "sensor.zhi_neng_wang_guan_pump_status", "state": "1"},
        "sensor.zhi_neng_wang_guan_fan_status": {"entity_id": "sensor.zhi_neng_wang_guan_fan_status", "state": "0"},
        "sensor.zhi_neng_wang_guan_fan_speed": {"entity_id": "sensor.zhi_neng_wang_guan_fan_speed", "state": "0"},
        "sensor.zhi_neng_wang_guan_ebus_status": {"entity_id": "sensor.zhi_neng_wang_guan_ebus_status", "state": "0"},
        "sensor.zhi_neng_wang_guan_wi_fi_rssi": {"entity_id": "sensor.zhi_neng_wang_guan_wi_fi_rssi", "state": "-51"},
        "sensor.zhi_neng_wang_guan_fault_list_1": {"entity_id": "sensor.zhi_neng_wang_guan_fault_list_1", "state": "28"},
        "sensor.zhi_neng_wang_guan_fault_list_2": {"entity_id": "sensor.zhi_neng_wang_guan_fault_list_2", "state": "65535"},
        "sensor.zhi_neng_wang_guan_gateway_fault_list_1": {"entity_id": "sensor.zhi_neng_wang_guan_gateway_fault_list_1", "state": "65535"},
        "water_heater.vaillant_plus_test": {"entity_id": "water_heater.vaillant_plus_test", "state": "on", "attributes": {"min_temp": 35.0, "max_temp": 65.0, "temperature": 42.0}},
        # Hex familyconnect sensor must be ignored cleanly in favor of numeric zhi_neng_wang_guan sensor
        "sensor.familyconnect_domestic_hot_water_gas_consumption_today_raw": {"entity_id": "sensor.familyconnect_domestic_hot_water_gas_consumption_today_raw", "state": "00c01544"},
        "sensor.zhi_neng_wang_guan_domestic_hot_water_gas_consumption_today_raw": {"entity_id": "sensor.zhi_neng_wang_guan_domestic_hot_water_gas_consumption_today_raw", "state": "2.0"},
        "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_yearly_raw": {"entity_id": "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_yearly_raw", "state": "1000.0"},
    }
    boiler, _ = engine._parse_boiler_status(states_map)
    assert boiler.pump_running is True
    assert boiler.fan_running is False
    assert boiler.fan_speed == 0
    assert boiler.ebus_ok is False
    assert boiler.wifi_rssi == -51
    assert boiler.boiler_faults == ["F.28"]
    assert boiler.gateway_faults == []
    assert boiler.water_heater_entity == "water_heater.vaillant_plus_test"
    assert boiler.dhw_mode == "on"
    assert boiler.dhw_setpoint == 42.0
    assert boiler.gas_yearly_kwh == 40.0
    assert boiler.dhw_gas_today_kwh == 3.0

    # API test for /api/dhw in demo mode
    app = create_app(db_path=tmp_path / "dhw_api.db", start_background=False)
    client = TestClient(app)
    r_dhw = client.post("/api/dhw", json={"operation_mode": "off", "temperature": 45.0})
    assert r_dhw.status_code == 200
    b = r_dhw.json()["boiler"]
    assert b["dhw_mode"] == "off"
    assert b["dhw_setpoint"] == 45.0
    actions = client.get("/api/actions?limit=5").json()["items"]
    assert any(a["service"] == "water_heater.set_temperature" and a["applied"] is True for a in actions)


def test_vaillant_plus_entities_and_cloud_offline_protection(tmp_path, monkeypatch):
    import asyncio
    from app.database import Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "cloud_offline.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "ha"
    cfg.ha.control_mode = "active"
    cfg.ha.notify_enabled = False
    cfg.entities.climate_entity = "climate.zhi_neng_wang_guan"
    cfg.entities.flow_temp_sensor = "sensor.flow_temperature"
    cfg.entities.return_temp_sensor = "sensor.return_flow_temperature"
    cfg.entities.flame_sensor = "sensor.familyconnect_burner_modulation"
    cfg.entities.weather_entity = None
    db.save_config(cfg)

    engine = HeatingEngine(db)
    cloud_state = {"val": "off"}
    climate_state = {"val": "unavailable"}
    ch_state = {"val": "on"}
    dispatched = []

    async def fake_states():
        return [
            {
                "entity_id": "climate.zhi_neng_wang_guan",
                "state": climate_state["val"],
                "attributes": {"min_temp": 30, "max_temp": 75, "target_temp_step": 0.5, "temperature": 48},
            },
            {"entity_id": "binary_sensor.familyconnect_cloud_connection", "state": cloud_state["val"], "attributes": {}},
            {"entity_id": "binary_sensor.familyconnect_central_heating_burning", "state": ch_state["val"], "attributes": {}},
            {"entity_id": "binary_sensor.familyconnect_domestic_hot_water_burning", "state": "off", "attributes": {}},
            {"entity_id": "binary_sensor.familyconnect_anti_cycling_lock_s_8", "state": "on", "attributes": {}},
            {"entity_id": "sensor.familyconnect_boiler_status", "state": "防频繁启停锁 (S.8)", "attributes": {}},
            {"entity_id": "sensor.familyconnect_reconnect_count", "state": "3", "attributes": {}},
            {"entity_id": "sensor.familyconnect_last_cloud_update", "state": "2026-12-07T11:36:00+08:00", "attributes": {}},
            {"entity_id": "sensor.familyconnect_burner_modulation", "state": "0", "attributes": {"unit_of_measurement": "%"}},
            {"entity_id": "sensor.flow_temperature", "state": "31.0", "attributes": {"unit_of_measurement": "°C"}},
            {"entity_id": "sensor.return_flow_temperature", "state": "29.0", "attributes": {"unit_of_measurement": "°C"}},
            {"entity_id": engine.config.entities.rooms[0].temp_entity, "state": "19.5", "attributes": {}},
        ]

    async def fake_call_service(domain, service, payload):
        dispatched.append((domain, service, payload))

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)
    monkeypatch.setattr(engine.ha_client, "call_service", fake_call_service)

    async def run_scenario():
        # 1) Offline state -> parses new fields, suppresses dispatch, marks telemetry gateway_offline
        snap_off = await engine.step_once(force_telemetry=True)
        assert snap_off.boiler.cloud_connected is False
        assert snap_off.boiler.gateway_offline is True
        assert snap_off.boiler.s08_lockout is True
        assert snap_off.boiler.burn_status_text == "防频繁启停锁 (S.8)"
        assert snap_off.boiler.cloud_reconnect_count == 3
        assert snap_off.boiler.cloud_last_update == "2026-12-07 11:36:00"
        assert snap_off.boiler.burning is True
        assert dispatched == []
        assert "暂缓下发" in snap_off.guard.reason

        # Even when idle offline, dispatch remains blocked
        ch_state["val"] = "off"
        snap_off_idle = await engine.step_once(force_telemetry=True)
        assert snap_off_idle.boiler.gateway_offline is True
        assert dispatched == []

        rows = db.query_telemetry(hours=24)
        assert rows and "gateway_offline" in str(rows[-1].get("data_quality"))

        # 2) Pre-seed a recent command cooldown, then bring gateway back online -> resets cooldown & dispatches
        engine.guard.mark_command_sent(engine._last_telemetry_persist, 99.0)
        cloud_state["val"] = "on"
        climate_state["val"] = "heat"
        snap_on = await engine.step_once(force_telemetry=True)
        assert snap_on.boiler.cloud_connected is True
        assert snap_on.boiler.gateway_offline is False
        assert len(dispatched) == 1

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run_scenario())



def test_cloud_last_update_bare_entity_id_and_foreign_sensor_ignored(tmp_path, monkeypatch):
    import asyncio
    from app.database import Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "last_update.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "ha"
    cfg.ha.control_mode = "shadow"
    cfg.ha.notify_enabled = False
    cfg.entities.climate_entity = "climate.zhi_neng_wang_guan"
    cfg.entities.weather_entity = None
    db.save_config(cfg)

    engine = HeatingEngine(db)

    async def fake_states():
        return [
            {
                "entity_id": "climate.zhi_neng_wang_guan",
                "state": "heat",
                "attributes": {"min_temp": 30, "max_temp": 75, "target_temp_step": 0.5, "temperature": 48},
            },
            # Another integration's timestamp sensor must not be mistaken for the gateway's
            {"entity_id": "sensor.nas_backup_last_update", "state": "2026-01-01T00:00:00+00:00", "attributes": {}},
            # vaillant_plus entities use a bare id (no device name prefix)
            {"entity_id": "sensor.last_update", "state": "2026-12-08T17:57:00+00:00", "attributes": {}},
            {"entity_id": engine.config.entities.rooms[0].temp_entity, "state": "19.5", "attributes": {}},
        ]

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)

    async def run_scenario():
        snap = await engine.step_once(force_telemetry=True)
        # 17:57 UTC -> 01:57 Beijing next day
        assert snap.boiler.cloud_last_update == "2026-12-09 01:57:00"

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run_scenario())
