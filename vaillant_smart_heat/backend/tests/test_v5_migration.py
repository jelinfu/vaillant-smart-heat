"""V5 migration tests: atomic V4 backup, lossless config/fan/billing upgrade, telemetry backfill."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.clock import VirtualClock
from app.database import Database
from app.learner import SelfLearningEngine
from app.models import HeatingSystemProfile, SCHEMA_VERSION


def _seed_v4_database(db_path: Path) -> None:
    """Create a realistic V4.2.1 SQLite DB with legacy beta_booster, work_calendar, params, and telemetry."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE kv_config (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            outdoor_temp REAL,
            forecast_temp_2h REAL,
            weighted_temp REAL,
            target_temp REAL,
            indoor_slope_c_per_h REAL,
            flow_temp REAL,
            return_temp REAL,
            boiler_burning INTEGER NOT NULL DEFAULT 0,
            active_driver_mode TEXT NOT NULL,
            recommended_output REAL,
            applied_output REAL,
            control_mode TEXT NOT NULL,
            room_temps_json TEXT NOT NULL,
            guard_reason TEXT NOT NULL,
            data_quality TEXT NOT NULL DEFAULT 'clean',
            gas_today_kwh REAL,
            dhw_active INTEGER NOT NULL DEFAULT 0,
            commute_state TEXT NOT NULL DEFAULT 'disabled'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE control_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            mode TEXT NOT NULL,
            driver_mode TEXT NOT NULL,
            entity_id TEXT,
            service TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            applied INTEGER NOT NULL,
            reason TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE learning_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            rmse REAL NOT NULL,
            max_overshoot REAL NOT NULL,
            cycles_per_hour REAL NOT NULL,
            comfort_score REAL NOT NULL,
            efficiency_score REAL NOT NULL,
            estimated_loss_u REAL NOT NULL,
            estimated_heat_gain REAL NOT NULL,
            old_params_json TEXT NOT NULL,
            new_params_json TEXT NOT NULL,
            summary TEXT NOT NULL,
            applied INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'applied'
        )
        """
    )
    v4_config = {
        "schema_version": 4,
        "ha": {
            "connection_mode": "ha",
            "ha_url": "http://homeassistant.local:8123",
            "ha_token": "dummy-token-not-real",
            "control_mode": "shadow",
            "notify_enabled": True,
            "notify_service": "notify.mobile_app_phone",
        },
        "entities": {
            "climate_entity": "climate.vaillant_boiler",
            "flow_temp_sensor": "sensor.flow_temperature",
            "driver_mode": "flow_temp",
            "rooms": [
                {
                    "id": "living",
                    "name": "客厅",
                    "temp_entity": "sensor.living_temp",
                    "default_weight": 0.4,
                    "enabled": True,
                },
                {
                    "id": "bedroom",
                    "name": "主卧",
                    "temp_entity": "sensor.bedroom_temp",
                    "default_weight": 0.6,
                    "enabled": True,
                },
            ],
        },
        "schedules": [
            {
                "id": "day",
                "name": "日间恒温",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_time": "07:00",
                "end_time": "22:00",
                "target_temp": 20.8,
                "room_weights": {"living": 0.4, "bedroom": 0.6},
            }
        ],
        "params": {
            "curve_slope": 1.15,
            "curve_intercept": 24.0,  # legacy low default -> should upgrade to 40.5
            "max_flow_temp": 62.0,  # legacy low default -> should upgrade to 70.0
            "min_flow_temp": 34.0,  # legacy short-cycling floor -> must be dropped
            "standby_flow_temp": 30.0,
            "hysteresis_c": 0.12,
            "kp": 3.4,
            "kd": 2.8,
            "estimated_warmup_rate_c_per_h": 1.35,
            "gas_calibration_factor": 0.85,
            "dhw_gas_calibration_factor": 1.1,
            "retention_days": 120,
            "auto_apply_learning": False,
        },
        "override": {"active": False, "target_temp": 21.0, "reason": ""},
        "work_calendar": {
            "enabled": True,
            "ics_url": "demo://shifts",
            "work_keywords": "值班",
            "leave_early_minutes": 50,
            "commute_minutes": 40,
            "preheat_grace_minutes": 30,
            "eco_target_temp": 19.9,
            "away_mode_scope": "shift_only",
            "away_debounce_minutes": 15,
            "home_occupancy_entity": "input_boolean.home_occupied",
            "home_occupancy_entities": [],
            "presence_sensor_entity": "binary_sensor.living_presence",
            "illuminance_sensor_entity": "sensor.living_lux",
            "light_on_lux_threshold": 30.0,
            "light_off_lux_threshold": 15.0,
            "shift_departure_coast_enabled": True,  # dropped in V5
            "shift_away_check_before_min": 25,
            "sync_homekit_occupancy_switch": True,
            "any_away_require_dark": True,
            "arrival_boost_minutes": 20,
            "arrival_boost_delta_c": 4.0,
        },
        "beta_booster": {
            "enabled": True,
            "target_room_id": "bedroom",
            "fan_entity": "fan.bedroom_radiator_fan",
            "normal_speed_pct": 25,
            "boost_speed_pct": 50,
            "high_speed_pct": 75,
            "allow_occupied_high_speed": False,
            "quiet_hours_enabled": True,
            "quiet_start": "22:30",
            "quiet_end": "07:00",
            "fan_on_flow_temp": 48.0,
            "fan_off_flow_temp": 40.0,
            "fan_low_flow_confirm_sec": 180,
        },
        "gas_billing": {
            "tier1_price": 3.45,
            "tier2_price": 4.05,
            "tier3_price": 5.05,
            "tier1_limit_m3": 350.0,
            "tier2_limit_m3": 900.0,
            "cycle_used_manual_m3": 120.5,
        },
    }
    now_iso = "2026-12-22T06:00:00+00:00"
    conn.execute(
        "INSERT INTO kv_config (key, value_json, updated_at) VALUES (?, ?, ?)",
        ("app_config", json.dumps(v4_config), now_iso),
    )
    conn.execute(
        "INSERT INTO kv_config (key, value_json, updated_at) VALUES (?, ?, ?)",
        ("runtime_controller_state", json.dumps({"legacy": True}), now_iso),
    )
    # Historical telemetry rows to verify structured enum backfill
    conn.executemany(
        """
        INSERT INTO telemetry (
            ts, outdoor_temp, forecast_temp_2h, weighted_temp, target_temp,
            indoor_slope_c_per_h, flow_temp, return_temp, boiler_burning,
            active_driver_mode, recommended_output, applied_output, control_mode,
            room_temps_json, guard_reason, data_quality, gas_today_kwh, dhw_active, commute_state
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "2026-12-22T04:00:00+00:00",
                6.0,
                5.5,
                20.9,
                20.8,
                -0.1,
                30.0,
                28.0,
                0,
                "flow_temp",
                64.0,
                30.0,
                "active",
                "{}",
                "死区保温休眠中",
                "clean",
                12.0,
                0,
                "eco_active",
            ),
            (
                "2026-12-22T05:00:00+00:00",
                5.5,
                5.0,
                20.6,
                20.8,
                0.2,
                65.0,
                56.0,
                1,
                "flow_temp",
                66.0,
                66.0,
                "active",
                "{}",
                "浴后柔和恢复中",
                "clean",
                14.0,
                1,
                "home_comfort",
            ),
        ],
    )
    conn.commit()
    conn.close()


def test_v4_to_v5_migration_creates_backup_and_preserves_state(tmp_path: Path):
    db_path = tmp_path / "smartheat.db"
    _seed_v4_database(db_path)
    original_bytes = db_path.read_bytes()

    clock = VirtualClock(datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc))
    db = Database(db_path, clock=clock)

    backup_path = tmp_path / "smartheat.v4.bak.db"
    assert backup_path.exists(), "Atomic V4 backup must be created before mutation"
    # Verify backup is a valid SQLite DB with original untouched V4 schema (no V5 columns)
    bak_conn = sqlite3.connect(str(backup_path))
    bak_cfg = json.loads(
        bak_conn.execute("SELECT value_json FROM kv_config WHERE key = 'app_config'").fetchone()[0]
    )
    bak_tel_cols = {r[1] for r in bak_conn.execute("PRAGMA table_info(telemetry)").fetchall()}
    bak_conn.close()
    assert bak_cfg["schema_version"] == 4
    assert bak_cfg["beta_booster"]["fan_entity"] == "fan.bedroom_radiator_fan"
    assert "thermal_state" not in bak_tel_cols
    assert "schedule_phase" not in bak_tel_cols
    assert "occupancy_mode" not in bak_tel_cols
    assert len(original_bytes) > 0

    cfg = db.load_config()
    assert cfg.schema_version == SCHEMA_VERSION
    assert cfg.profile.boiler_type == "standard_radiator"
    assert cfg.profile.comfort_preset == "balanced"
    assert cfg.profile.curve_intercept == 40.5
    assert cfg.profile.estimated_warmup_rate_c_per_h == 1.35
    assert cfg.profile.gas_calibration_factor == 0.85
    assert cfg.profile.dhw_gas_calibration_factor == 1.1
    assert cfg.profile.retention_days == 120
    # Legacy short-cycling min_flow_temp=34.0 and max_flow_temp=62.0 must NOT be carried over
    assert cfg.profile.expert_overrides.min_active_flow_temp is None
    assert cfg.profile.expert_overrides.max_flow_temp is None
    # Non-default fan thresholds migrated into expert_overrides
    assert cfg.profile.expert_overrides.fan_on_flow_temp == 48.0
    assert cfg.profile.expert_overrides.fan_low_flow_confirm_sec == 180

    # beta_booster migrated directly onto bedroom RoomSensorConfig.fan
    living = next(r for r in cfg.entities.rooms if r.id == "living")
    bedroom = next(r for r in cfg.entities.rooms if r.id == "bedroom")
    assert living.fan.enabled is False
    assert bedroom.fan.enabled is True
    assert bedroom.fan.fan_entity == "fan.bedroom_radiator_fan"
    assert bedroom.fan.allow_occupied_high_speed is False
    assert bedroom.fan.quiet_start == "22:30"

    # work_calendar migrated into occupancy without blind departure coasting
    assert cfg.occupancy.enabled is True
    assert cfg.occupancy.home_occupancy_entities == ["input_boolean.home_occupied"]
    assert cfg.occupancy.presence_sensor_entity == "binary_sensor.living_presence"
    assert cfg.occupancy.eco_target_temp == 19.9
    assert not hasattr(cfg.occupancy, "shift_departure_coast_enabled")

    # Gas billing preserved
    assert cfg.gas_billing.tier1_price == 3.45
    assert cfg.gas_billing.cycle_used_manual_m3 == 120.5

    # Telemetry rows backfilled with structured enums
    rows = db.query_telemetry(hours=48)
    assert len(rows) == 2
    assert rows[0]["thermal_state"] == "standby_coast"
    assert rows[0]["occupancy_mode"] == "away_eco"
    assert rows[1]["thermal_state"] == "dhw_recover"

    # Incompatible V4 runtime checkpoint removed
    assert db._load_json_kv("runtime_controller_state") is None

    db.close()


def test_v4_online_and_polluted_params_migrate_cleanly_without_drift(tmp_path: Path):
    """Verify V4.2.1 online config (40.5/1.10/0.15/0.85/70/19.8) and legacy polluted config
    (hysteresis=0.30, kd=3.04, max_flow=65.0) never leak into V5 expert_overrides, while
    gas_ledger/dhw_gas_ledger persist and legacy learning rollbacks clamp safely."""
    for idx, case in enumerate(
        (
            {
                "params": {
                    "curve_slope": 1.10,
                    "curve_intercept": 40.5,
                    "hysteresis_c": 0.15,
                    "ki": 0.85,
                    "kp": 3.4,
                    "kd": 2.8,
                    "max_flow_temp": 70.0,
                },
                "expected_slope": 1.10,
                "expected_intercept": 40.5,
                "expected_eco": 19.8,
                "fan_target": "entryway",
            },
            {
                "params": {
                    "curve_slope": 1.15,
                    "curve_intercept": 24.0,
                    "hysteresis_c": 0.30,
                    "ki": 0.45,
                    "kp": 2.9,
                    "kd": 3.04,
                    "max_flow_temp": 65.0,
                    "min_flow_temp": 34.0,
                    "forecast_weight": 0.35,
                },
                "expected_slope": 1.10,
                "expected_intercept": 40.5,
                "expected_eco": 19.8,
                "fan_target": "entryway",
            },
        )
    ):
        case_dir = tmp_path / f"case_{idx}"
        case_dir.mkdir()
        db_path = case_dir / "smartheat.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE kv_config (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute(
            """
            CREATE TABLE telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, outdoor_temp REAL, forecast_temp_2h REAL,
                weighted_temp REAL, target_temp REAL, indoor_slope_c_per_h REAL, flow_temp REAL,
                return_temp REAL, boiler_burning INTEGER DEFAULT 0, active_driver_mode TEXT,
                recommended_output REAL, applied_output REAL, control_mode TEXT,
                room_temps_json TEXT, guard_reason TEXT
            )
            """
        )
        raw_cfg = {
            "ha": {"connection_mode": "ha", "ha_url": "http://example.local:8123", "ha_token": "x", "control_mode": "shadow"},
            "entities": {
                "driver_mode": "flow_temp",
                "rooms": [
                    {"id": "living", "name": "客厅", "temp_entity": "sensor.living", "default_weight": 0.8, "enabled": True},
                    {"id": "hall", "name": "玄关", "temp_entity": "sensor.hall", "default_weight": 0.0, "enabled": True},
                ],
            },
            "schedules": [{"id": "day", "name": "白天", "target_temp": 20.8, "room_weights": {"living": 1.0}}],
            "params": case["params"],
            "work_calendar": {
                "enabled": True,
                "eco_target_temp": case["expected_eco"],
                "leave_early_minutes": 999,  # out-of-range legacy value must clamp safely
                "home_occupancy_entities": ["input_boolean.home_flag"],
            },
            "beta_booster": {
                "enabled": True,
                "target_room_id": case["fan_target"],
                "fan_entity": "fan.hall_fan",
                "preheat_unoccupied_speed_pct": 75,
                "quiet_start": "bad-time",
                "quiet_end": "07:00",
            },
        }
        now_iso = "2026-12-23T01:00:00+00:00"
        conn.execute(
            "INSERT INTO kv_config VALUES ('app_config', ?, ?)",
            (json.dumps(raw_cfg), now_iso),
        )
        conn.execute(
            "INSERT INTO kv_config VALUES ('gas_ledger', ?, ?)",
            (json.dumps({"today_date": "2026-12-23", "today_kwh": 18.5}), now_iso),
        )
        conn.execute(
            "INSERT INTO kv_config VALUES ('dhw_gas_ledger', ?, ?)",
            (json.dumps({"today_date": "2026-12-23", "today_kwh": 3.2}), now_iso),
        )
        conn.commit()
        conn.close()

        db = Database(db_path, clock=VirtualClock(datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc)))
        bak = case_dir / "smartheat.v4.bak.db"
        assert bak.exists()
        cfg = db.load_config()
        assert cfg.profile.curve_slope == case["expected_slope"]
        assert cfg.profile.curve_intercept == case["expected_intercept"]
        assert cfg.occupancy.eco_target_temp == case["expected_eco"]
        assert cfg.occupancy.leave_early_minutes == 180
        # Zero deadband / PID / low max_flow_temp drift in expert_overrides
        ov = cfg.profile.expert_overrides
        assert ov.upper_deadband_c is None
        assert ov.kp is None
        assert ov.ki is None
        assert ov.kd is None
        assert ov.forecast_weight is None
        assert ov.min_active_flow_temp is None
        assert ov.max_flow_temp is None
        # Entryway fallback matched Chinese room name "玄关" & sanitized invalid quiet_start
        hall = next(r for r in cfg.entities.rooms if r.id == "hall")
        assert hall.fan.enabled is True
        assert hall.fan.fan_entity == "fan.hall_fan"
        assert hall.fan.high_speed_pct == 75
        assert hall.fan.quiet_start == "22:00"
        # Gas ledgers untouched
        assert db.load_gas_ledger()["today_kwh"] == 18.5
        assert db.load_dhw_gas_ledger()["today_kwh"] == 3.2
        # Legacy learning snapshot rollback clamps safely
        clamped = SelfLearningEngine.apply_param_dict(
            HeatingSystemProfile(),
            {"curve_intercept": 10.0, "curve_slope": 9.9, "estimated_warmup_rate_c_per_h": 0.1},
        )
        assert clamped.curve_intercept == 15.0
        assert clamped.curve_slope == 4.0
        assert clamped.estimated_warmup_rate_c_per_h == 0.3
        db.close()
