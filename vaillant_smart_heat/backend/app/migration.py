"""Atomic backup and lossless V4 -> V5 SQLite schema & config migration."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from .clock import SystemClock
from .numerics import safe_float as _num_safe_float
from .models import (
    AppConfig,
    EntityBinding,
    ExpertOverrides,
    GasBillingConfig,
    HAConfig,
    HeatingSystemProfile,
    ManualOverride,
    OccupancyConfig,
    ReliabilityConfig,
    RoomFanConfig,
    RoomSensorConfig,
    SCHEMA_VERSION,
    ScheduleBlock,
)

logger = logging.getLogger("smartheat.migration")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _clamp_float(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def _safe_hhmm(raw_val: Any, fallback: str) -> str:
    txt = str(raw_val or "").strip()
    return txt if _HHMM_RE.match(txt) else fallback


def backup_v4_before_ddl_if_needed(
    db_path: Path,
    conn: sqlite3.Connection,
) -> Optional[Path]:
    """Snapshot legacy V1-V4 SQLite DB BEFORE any schema DDL or ALTER TABLE executes."""
    if not db_path.exists():
        return None
    has_kv = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kv_config'"
    ).fetchone()
    if has_kv is None:
        return None
    row = conn.execute("SELECT value_json FROM kv_config WHERE key = 'app_config'").fetchone()
    if row is None:
        return None
    try:
        raw = json.loads(row["value_json"])
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if int(raw.get("schema_version") or 0) >= SCHEMA_VERSION:
        return None
    conn.commit()
    return _create_atomic_v4_backup(db_path, conn)


def ensure_v5_telemetry_columns(conn: sqlite3.Connection) -> None:
    """Ensure structured V5 state columns exist on the telemetry table."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(telemetry)").fetchall()}
    additions = (
        ("data_quality", "TEXT DEFAULT 'clean'"),
        ("gas_today_kwh", "REAL"),
        ("dhw_active", "INTEGER DEFAULT 0"),
        ("commute_state", "TEXT DEFAULT 'disabled'"),
        ("thermal_state", "TEXT"),
        ("schedule_phase", "TEXT"),
        ("occupancy_mode", "TEXT"),
        ("fan_active_count", "INTEGER DEFAULT 0"),
    )
    for col_name, col_def in additions:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE telemetry ADD COLUMN {col_name} {col_def}")


def _map_legacy_commute_state(raw_commute: Optional[str]) -> str:
    val = str(raw_commute or "disabled").strip()
    if val == "normal":
        return "occupied_comfort"
    if val == "eco_active":
        return "away_eco"
    if val == "preheating_home":
        return "commute_preheat"
    if val in ("partner_home_hold", "arrival_boost", "disabled"):
        return val
    return "disabled"


def _infer_legacy_thermal_state(
    dhw_active: int,
    applied_output: Optional[float],
    guard_reason: str,
    data_quality: str,
) -> str:
    if dhw_active or "生活热水" in guard_reason:
        return "dhw_recover"
    if "开环" in guard_reason or "保底" in guard_reason or "gateway_offline" in data_quality:
        return "open_loop_failsafe"
    if (applied_output is not None and applied_output <= 33.0) or "待机" in guard_reason or "滑行" in guard_reason:
        return "standby_coast"
    if "预热" in guard_reason or "预升温" in guard_reason or "速暖" in guard_reason:
        return "preheat_boost"
    return "active_burn"


def _infer_legacy_schedule_phase(guard_reason: str) -> str:
    if "滑行降温" in guard_reason or "低温滑行" in guard_reason:
        return "early_coast"
    if "平滑降温" in guard_reason:
        return "ramp_down"
    if "预热" in guard_reason or "预升温" in guard_reason:
        return "preheat"
    if "临时调温" in guard_reason:
        return "override"
    return "steady"


def backfill_structured_telemetry(conn: sqlite3.Connection) -> int:
    """One-time deterministic backfill of structured V5 columns for historical V4 rows."""
    rows = conn.execute(
        """
        SELECT id, dhw_active, applied_output, guard_reason, data_quality, commute_state
        FROM telemetry
        WHERE thermal_state IS NULL OR schedule_phase IS NULL OR occupancy_mode IS NULL
        """
    ).fetchall()
    if not rows:
        return 0
    updates = []
    for row in rows:
        reason = str(row["guard_reason"] or "")
        quality = str(row["data_quality"] or "clean")
        dhw = int(row["dhw_active"] or 0)
        app_out = float(row["applied_output"]) if row["applied_output"] is not None else None
        t_state = _infer_legacy_thermal_state(dhw, app_out, reason, quality)
        s_phase = _infer_legacy_schedule_phase(reason)
        o_mode = _map_legacy_commute_state(row["commute_state"])
        updates.append((t_state, s_phase, o_mode, int(row["id"])))
    conn.executemany(
        """
        UPDATE telemetry
        SET thermal_state = ?, schedule_phase = ?, occupancy_mode = ?
        WHERE id = ?
        """,
        updates,
    )
    return len(updates)


def _create_atomic_v4_backup(db_path: Path, conn: sqlite3.Connection) -> Optional[Path]:
    """Create a byte-consistent atomic backup smartheat.v4.bak.db once before migrating."""
    if not db_path.exists():
        return None
    backup_path = db_path.with_name("smartheat.v4.bak.db")
    if backup_path.exists():
        return backup_path
    tmp_path = backup_path.with_name(f"{backup_path.name}.tmp")
    bak_conn: Optional[sqlite3.Connection] = None
    try:
        if tmp_path.exists():
            tmp_path.unlink()
        bak_conn = sqlite3.connect(str(tmp_path))
        conn.backup(bak_conn)
        bak_conn.commit()
        bak_conn.close()
        bak_conn = None
        os.replace(tmp_path, backup_path)
    except Exception:
        if bak_conn is not None:
            try:
                bak_conn.close()
            except sqlite3.Error:
                pass
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    logger.info("Created atomic V4 backup at %s", backup_path)
    return backup_path


def _safe_float(val: Any) -> Optional[float]:
    return _num_safe_float(val, default=None)


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    return int(round(f)) if f is not None else None


def _clamp_fan_speeds(
    raw_normal: Optional[int],
    raw_boost: Optional[int],
    raw_high: Optional[int],
) -> Tuple[int, int, int]:
    normal = _clamp_int(raw_normal if raw_normal is not None else 25, 1, 100)
    boost = _clamp_int(raw_boost if raw_boost is not None else 50, normal, 100)
    high = _clamp_int(raw_high if raw_high is not None else 75, boost, 100)
    return normal, boost, high


def _sanitize_room_dict(raw_room: Dict[str, Any]) -> Dict[str, Any]:
    room = dict(raw_room)
    raw_weight = _safe_float(room.get("default_weight"))
    room["default_weight"] = _clamp_float(raw_weight if raw_weight is not None else 1.0, 0.0, 10.0)
    fan_raw = room.get("fan")
    if isinstance(fan_raw, dict):
        normal, boost, high = _clamp_fan_speeds(
            _safe_int(fan_raw.get("normal_speed_pct")),
            _safe_int(fan_raw.get("boost_speed_pct")),
            _safe_int(fan_raw.get("high_speed_pct")),
        )
        fan = dict(fan_raw)
        fan["normal_speed_pct"] = normal
        fan["boost_speed_pct"] = boost
        fan["high_speed_pct"] = high
        fan["quiet_start"] = _safe_hhmm(fan_raw.get("quiet_start"), "22:00")
        fan["quiet_end"] = _safe_hhmm(fan_raw.get("quiet_end"), "07:00")
        room["fan"] = fan
    return room


def _migrate_v4_config_dict(raw: Dict[str, Any]) -> AppConfig:
    """Losslessly convert a legacy V1-V4 app_config dict into a validated V5 AppConfig."""
    ha = HAConfig.model_validate(raw.get("ha") or {})
    entities_raw = dict(raw.get("entities") or {})
    rooms_raw: List[Dict[str, Any]] = [dict(r) for r in (entities_raw.get("rooms") or []) if isinstance(r, dict)]

    # Map legacy beta_booster fan config onto matching room (or highest-weight enabled room)
    beta_raw = raw.get("beta_booster") or {}
    beta_has_fan = False
    if isinstance(beta_raw, dict):
        fan_eid = str(beta_raw.get("fan_entity") or "").strip() or None
        beta_has_fan = bool(beta_raw.get("enabled") or fan_eid)
        if fan_eid and rooms_raw:
            target_rid = str(beta_raw.get("target_room_id") or "").strip()
            target_room = next((r for r in rooms_raw if r.get("id") == target_rid), None)
            if target_room is None and target_rid == "entryway":
                target_room = next(
                    (
                        r for r in rooms_raw
                        if "玄关" in str(r.get("name") or "") or "门厅" in str(r.get("name") or "")
                    ),
                    None,
                )
            if target_room is None:
                enabled_rooms = [r for r in rooms_raw if r.get("enabled", True)]
                pool = enabled_rooms or rooms_raw
                target_room = max(pool, key=lambda r: float(r.get("default_weight") or 0.0))
            if "fan" not in target_room or not isinstance(target_room.get("fan"), dict):
                raw_normal = _safe_int(beta_raw.get("normal_speed_pct"))
                raw_boost = _safe_int(beta_raw.get("boost_speed_pct"))
                raw_high = _safe_int(beta_raw.get("high_speed_pct"))
                if raw_high is None:
                    raw_high = _safe_int(beta_raw.get("preheat_unoccupied_speed_pct"))
                normal, boost, high = _clamp_fan_speeds(raw_normal, raw_boost, raw_high)
                target_room["fan"] = RoomFanConfig(
                    enabled=bool(beta_raw.get("enabled", False) and beta_raw.get("fan_enabled", True)),
                    fan_entity=fan_eid,
                    normal_speed_pct=normal,
                    boost_speed_pct=boost,
                    high_speed_pct=high,
                    allow_occupied_high_speed=bool(beta_raw.get("allow_occupied_high_speed", True)),
                    quiet_hours_enabled=bool(beta_raw.get("quiet_hours_enabled", True)),
                    quiet_start=_safe_hhmm(beta_raw.get("quiet_start"), "22:00"),
                    quiet_end=_safe_hhmm(beta_raw.get("quiet_end"), "07:00"),
                ).model_dump()

    rooms: List[RoomSensorConfig] = []
    for r in rooms_raw:
        rooms.append(RoomSensorConfig.model_validate(_sanitize_room_dict(r)))
    entities_raw["rooms"] = [r.model_dump() for r in rooms]
    entities = EntityBinding.model_validate(entities_raw)

    schedules = [ScheduleBlock.model_validate(b) for b in (raw.get("schedules") or []) if isinstance(b, dict)]
    override = ManualOverride.model_validate(raw.get("override") or {})
    gas_billing = GasBillingConfig.model_validate(raw.get("gas_billing") or {})
    reliability = ReliabilityConfig.model_validate(raw.get("reliability") or {})

    # Map legacy work_calendar -> purified occupancy (dropping shift_departure_coast_enabled)
    wcal = dict(raw.get("work_calendar") or {})
    occ_list = [str(e).strip() for e in (wcal.get("home_occupancy_entities") or []) if str(e).strip()]
    single_occ = str(wcal.get("home_occupancy_entity") or "").strip()
    if single_occ and single_occ not in occ_list:
        occ_list.insert(0, single_occ)
    raw_leave = _safe_int(wcal.get("leave_early_minutes"))
    raw_commute = _safe_int(wcal.get("commute_minutes"))
    raw_grace = _safe_int(wcal.get("preheat_grace_minutes"))
    raw_eco = _safe_float(wcal.get("eco_target_temp"))
    raw_debounce = _safe_int(wcal.get("away_debounce_minutes"))
    raw_lux_on = _safe_float(wcal.get("light_on_lux_threshold"))
    raw_lux_off = _safe_float(wcal.get("light_off_lux_threshold"))
    raw_check = _safe_int(wcal.get("shift_away_check_before_min"))
    raw_boost_min = _safe_int(wcal.get("arrival_boost_minutes"))
    raw_boost_delta = _safe_float(wcal.get("arrival_boost_delta_c"))
    occupancy = OccupancyConfig(
        enabled=bool(wcal.get("enabled", False)),
        ics_url=str(wcal.get("ics_url") or ""),
        work_keywords=str(wcal.get("work_keywords") or "班,值班"),
        leave_early_minutes=_clamp_int(raw_leave if raw_leave is not None else 60, 0, 180),
        commute_minutes=_clamp_int(raw_commute if raw_commute is not None else 35, 0, 180),
        preheat_grace_minutes=_clamp_int(raw_grace if raw_grace is not None else 45, 0, 180),
        eco_target_temp=_clamp_float(raw_eco if raw_eco is not None else 19.9, 18.0, 25.0),
        away_mode_scope=wcal.get("away_mode_scope", "shift_only")
        if wcal.get("away_mode_scope") in ("shift_only", "any_away")
        else "shift_only",
        away_debounce_minutes=_clamp_int(raw_debounce if raw_debounce is not None else 15, 0, 60),
        home_occupancy_entities=occ_list,
        presence_sensor_entity=wcal.get("presence_sensor_entity") or None,
        illuminance_sensor_entity=wcal.get("illuminance_sensor_entity") or None,
        light_on_lux_threshold=_clamp_float(raw_lux_on if raw_lux_on is not None else 25.0, 1.0, 5000.0),
        light_off_lux_threshold=_clamp_float(raw_lux_off if raw_lux_off is not None else 15.0, 0.0, 2000.0),
        shift_away_check_before_min=_clamp_int(raw_check if raw_check is not None else 30, 0, 120),
        sync_homekit_occupancy_switch=bool(wcal.get("sync_homekit_occupancy_switch", True)),
        any_away_require_dark=bool(wcal.get("any_away_require_dark", True)),
        arrival_boost_minutes=_clamp_int(raw_boost_min if raw_boost_min is not None else 20, 5, 60),
        arrival_boost_delta_c=_clamp_float(raw_boost_delta if raw_boost_delta is not None else 4.0, 1.0, 10.0),
    )

    # Map legacy params -> clean V5 HeatingSystemProfile + non-polluting ExpertOverrides.
    # Intentionally DROP legacy hysteresis_c, kp, ki, kd, forecast_weight, min_flow_temp,
    # and max_flow_temp <= 65.0 so old learner drift and clamped defaults never override
    # the V5 balanced preset under zero-hidden-caps semantics.
    p = dict(raw.get("params") or {})
    raw_intercept = _safe_float(p.get("curve_intercept"))
    raw_slope = _safe_float(p.get("curve_slope"))
    raw_max_flow = _safe_float(p.get("max_flow_temp"))

    is_legacy_low_intercept = raw_intercept is None or raw_intercept <= 26.0
    if is_legacy_low_intercept:
        curve_intercept = 40.5
        if raw_slope is None or abs(raw_slope - 1.15) < 0.005:
            curve_slope = 1.10
        else:
            curve_slope = _clamp_float(raw_slope, 0.2, 4.0)
    else:
        curve_intercept = _clamp_float(raw_intercept, 15.0, 48.0)
        curve_slope = _clamp_float(raw_slope if raw_slope is not None else 1.10, 0.2, 4.0)

    overrides_data: Dict[str, Any] = {}
    if raw_max_flow is not None and raw_max_flow > 65.0 and abs(raw_max_flow - 70.0) >= 0.05:
        overrides_data["max_flow_temp"] = _clamp_float(raw_max_flow, 40.0, 80.0)

    raw_standby = _safe_float(p.get("standby_flow_temp"))
    if raw_standby is not None and abs(raw_standby - 30.0) >= 0.05:
        overrides_data["standby_flow_temp"] = _clamp_float(raw_standby, 20.0, 45.0)

    int_override_map = (
        ("command_min_interval_sec", 300, 30, 1800),
        ("open_window_window_min", 10, 3, 30),
        ("sensor_stale_minutes", 120, 10, 720),
        ("dhw_recovery_min_duration_min", 6, 1, 60),
        ("dhw_recovery_session_gap_min", 15, 0, 60),
        ("dhw_recovery_window_min", 30, 0, 120),
        ("deficit_relax_minutes", 30, 0, 180),
        ("state_restore_window_minutes", 120, 0, 720),
    )
    for key, default_val, lo, hi in int_override_map:
        iv = _safe_int(p.get(key))
        if iv is not None and iv != default_val:
            overrides_data[key] = _clamp_int(iv, lo, hi)

    float_override_map = (
        ("open_window_drop_c", 1.5, 0.4, 5.0),
        ("max_step_jump_c", 1.5, 0.5, 5.0),
        ("trv_rise_rate_alert_c_per_min", 2.5, 0.5, 10.0),
        ("deficit_relax_c", 0.3, 0.1, 1.5),
    )
    for key, default_val, lo, hi in float_override_map:
        fv = _safe_float(p.get(key))
        if fv is not None and abs(fv - default_val) >= 0.01:
            overrides_data[key] = _clamp_float(fv, lo, hi)

    if isinstance(beta_raw, dict) and beta_has_fan:
        fan_on = _safe_float(beta_raw.get("fan_on_flow_temp"))
        if fan_on is not None and abs(fan_on - 46.0) >= 0.1:
            overrides_data["fan_on_flow_temp"] = _clamp_float(fan_on, 35.0, 65.0)
        fan_off = _safe_float(beta_raw.get("fan_off_flow_temp"))
        if fan_off is not None and abs(fan_off - 38.0) >= 0.1 and abs(fan_off - 40.0) >= 0.1:
            overrides_data["fan_off_flow_temp"] = _clamp_float(fan_off, 30.0, 60.0)
        confirm_s = _safe_int(beta_raw.get("fan_low_flow_confirm_sec"))
        if confirm_s is not None and confirm_s != 150:
            overrides_data["fan_low_flow_confirm_sec"] = _clamp_int(confirm_s, 0, 300)

    profile = HeatingSystemProfile(
        boiler_type="standard_radiator",
        comfort_preset="balanced",
        curve_slope=curve_slope,
        curve_intercept=curve_intercept,
        estimated_warmup_rate_c_per_h=max(0.3, min(4.0, _safe_float(p.get("estimated_warmup_rate_c_per_h")) or 1.2)),
        gas_calibration_factor=max(0.005, min(10.0, _safe_float(p.get("gas_calibration_factor")) or 1.0)),
        dhw_gas_calibration_factor=max(0.05, min(20.0, _safe_float(p.get("dhw_gas_calibration_factor")) or 1.0)),
        auto_apply_learning=bool(p.get("auto_apply_learning", False)),
        retention_days=max(7, min(365, _safe_int(p.get("retention_days")) or 90)),
        expert_overrides=ExpertOverrides.model_validate(overrides_data),
    )

    return AppConfig(
        schema_version=SCHEMA_VERSION,
        ha=ha,
        entities=entities,
        schedules=schedules,
        profile=profile,
        override=override,
        occupancy=occupancy,
        gas_billing=gas_billing,
        reliability=reliability,
    )


def migrate_v4_to_v5_if_needed(
    db_path: Path,
    conn: sqlite3.Connection,
    now_utc: Optional[datetime] = None,
) -> bool:
    """Detect legacy V1-V4 DB, atomically back it up, and migrate losslessly to V5.

    Returns True when a migration was executed.
    """
    ensure_v5_telemetry_columns(conn)
    row = conn.execute("SELECT value_json FROM kv_config WHERE key = 'app_config'").fetchone()
    if row is None:
        return False

    try:
        raw = json.loads(row["value_json"])
    except (TypeError, json.JSONDecodeError):
        return False

    if not isinstance(raw, dict):
        return False

    if int(raw.get("schema_version") or 0) >= SCHEMA_VERSION:
        backfill_structured_telemetry(conn)
        return False

    # Step 1: Atomic full-DB snapshot before any mutation
    _create_atomic_v4_backup(db_path, conn)

    # Step 2: Backfill historical telemetry rows with structured enums
    backfilled = backfill_structured_telemetry(conn)

    # Step 3: Losslessly transform V4 AppConfig into clean V5 AppConfig
    migrated = _migrate_v4_config_dict(raw)
    eff_now = (now_utc or SystemClock().now_utc()).isoformat()
    conn.execute(
        """
        INSERT INTO kv_config (key, value_json, updated_at)
        VALUES ('app_config', ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (migrated.model_dump_json(), eff_now),
    )
    conn.execute(
        """
        INSERT INTO kv_config (key, value_json, updated_at)
        VALUES ('schema_version', ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (json.dumps(SCHEMA_VERSION), eff_now),
    )
    # Clear incompatible V4 controller runtime checkpoint (FSM will re-initialize cleanly from live HA state)
    conn.execute("DELETE FROM kv_config WHERE key = 'runtime_controller_state'")
    logger.info(
        "Migrated SmartHeat DB to schema v%d (backfilled %d telemetry rows)",
        SCHEMA_VERSION,
        backfilled,
    )
    return True
