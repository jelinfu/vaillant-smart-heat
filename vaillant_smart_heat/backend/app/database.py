"""Clean-slate V5 SQLite persistence layer for Vaillant SmartHeat."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger("smartheat.database")

from .clock import BEIJING_TZ, Clock, SystemClock
from .migration import backup_v4_before_ddl_if_needed, migrate_v4_to_v5_if_needed
from .models import (
    AppConfig,
    EntityBinding,
    HAConfig,
    HeatingSystemProfile,
    LearningSnapshot,
    RoomSensorConfig,
    SCHEMA_VERSION,
    ScheduleBlock,
)


def default_data_dir() -> Path:
    """Resolve persistent storage directory for config and telemetry DB."""
    env_dir = os.environ.get("SMARTHEAT_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    if Path("/data").exists() and os.environ.get("SUPERVISOR_TOKEN"):
        return Path("/data")
    return Path(__file__).resolve().parent.parent.parent / "data"


def build_default_config() -> AppConfig:
    """Construct clean V5 default config with demo 4-room radiator setup."""
    rooms = [
        RoomSensorConfig(
            id="living_room",
            name="客厅",
            temp_entity="sensor.xiaomi_living_room_temperature",
            humidity_entity="sensor.xiaomi_living_room_humidity",
            default_weight=0.55,
            enabled=True,
        ),
        RoomSensorConfig(
            id="master_bedroom",
            name="主卧",
            temp_entity="sensor.aqara_master_bedroom_temperature",
            humidity_entity="sensor.aqara_master_bedroom_humidity",
            default_weight=0.25,
            enabled=True,
        ),
        RoomSensorConfig(
            id="study",
            name="书房",
            temp_entity="sensor.aqara_study_temperature",
            humidity_entity="sensor.aqara_study_humidity",
            default_weight=0.20,
            enabled=True,
        ),
        RoomSensorConfig(
            id="guest_bedroom",
            name="次卧",
            temp_entity="sensor.xiaomi_guest_bedroom_temperature",
            humidity_entity="sensor.xiaomi_guest_bedroom_humidity",
            default_weight=0.0,
            enabled=True,
        ),
    ]
    entities = EntityBinding(
        climate_entity="climate.vaillant_home_heating",
        flow_temp_number="number.vaillant_flow_temperature_setpoint",
        heating_curve_number="number.vaillant_heating_curve",
        flow_temp_sensor="sensor.vaillant_flow_temperature",
        return_temp_sensor="sensor.vaillant_return_temperature",
        flame_sensor="binary_sensor.vaillant_burner_flame",
        pressure_sensor="sensor.vaillant_water_pressure",
        outdoor_temp_sensor="sensor.vaillant_outdoor_temperature",
        weather_entity="weather.home",
        driver_mode="auto",
        rooms=rooms,
    )
    schedules = [
        ScheduleBlock(
            id="daytime_comfort",
            name="白天活动（客厅与书房优先）",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="07:30",
            end_time="22:00",
            target_temp=20.8,
            room_weights={
                "living_room": 0.55,
                "study": 0.30,
                "master_bedroom": 0.15,
                "guest_bedroom": 0.0,
            },
            preheat_enabled=True,
            max_preheat_minutes=120,
            ramp_down_minutes=0,
            early_coast_minutes=0,
        ),
        ScheduleBlock(
            id="night_sleep",
            name="夜间睡眠（卧室优先与温和降温）",
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time="22:00",
            end_time="07:30",
            target_temp=19.8,
            room_weights={
                "master_bedroom": 0.70,
                "guest_bedroom": 0.20,
                "living_room": 0.10,
                "study": 0.0,
            },
            preheat_enabled=False,
            max_preheat_minutes=0,
            ramp_down_minutes=120,
            early_coast_minutes=25,
        ),
    ]
    return AppConfig(
        schema_version=SCHEMA_VERSION,
        ha=HAConfig(
            connection_mode="demo",
            ha_url="http://homeassistant.local:8123",
            ha_token="",
            control_mode="shadow",
        ),
        entities=entities,
        schedules=schedules,
        profile=HeatingSystemProfile(),
    )


class Database:
    """Thread-safe SQLite store for V5 SmartHeat config, telemetry, actions, and learning."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        clock: Optional[Clock] = None,
    ) -> None:
        if db_path is None:
            data_dir = default_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = data_dir / "smartheat.db"
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.clock: Clock = clock or SystemClock()
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self.migrated_from_v4: bool = False
        self._init_schema()

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA cache_size=-4000;")
            conn.execute("PRAGMA busy_timeout=15000;")
            self._conn = conn
        return self._conn

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._ensure_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def close(self) -> None:
        """Close the pooled persistent SQLite connection cleanly."""
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def _init_schema(self) -> None:
        with self._connect() as conn:
            # Snapshot untouched V1-V4 DB BEFORE any CREATE/ALTER TABLE mutates columns
            backup_v4_before_ddl_if_needed(self.db_path, conn)
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv_config (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    outdoor_temp REAL,
                    forecast_temp_2h REAL,
                    weighted_temp REAL,
                    target_temp REAL,
                    indoor_slope_c_per_h REAL,
                    flow_temp REAL,
                    return_temp REAL,
                    boiler_burning INTEGER DEFAULT 0,
                    active_driver_mode TEXT,
                    recommended_output REAL,
                    applied_output REAL,
                    control_mode TEXT,
                    room_temps_json TEXT,
                    guard_reason TEXT,
                    data_quality TEXT DEFAULT 'clean',
                    gas_today_kwh REAL,
                    dhw_active INTEGER DEFAULT 0,
                    commute_state TEXT DEFAULT 'disabled',
                    thermal_state TEXT,
                    schedule_phase TEXT,
                    occupancy_mode TEXT,
                    fan_active_count INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(ts);

                CREATE TABLE IF NOT EXISTS control_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    driver_mode TEXT NOT NULL,
                    entity_id TEXT,
                    service TEXT,
                    payload_json TEXT,
                    applied INTEGER DEFAULT 0,
                    reason TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_actions_ts ON control_actions(ts);

                CREATE TABLE IF NOT EXISTS learning_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    rmse REAL,
                    max_overshoot REAL,
                    cycles_per_hour REAL,
                    comfort_score REAL,
                    efficiency_score REAL,
                    estimated_loss_u REAL,
                    estimated_heat_gain REAL,
                    old_params_json TEXT NOT NULL,
                    new_params_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    applied INTEGER DEFAULT 1,
                    status TEXT NOT NULL DEFAULT ''
                );
                """
            )
            learn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(learning_history)").fetchall()}
            if "status" not in learn_cols:
                conn.execute("ALTER TABLE learning_history ADD COLUMN status TEXT NOT NULL DEFAULT ''")
            self.migrated_from_v4 = migrate_v4_to_v5_if_needed(
                self.db_path, conn, now_utc=self.clock.now_utc()
            )

    def load_config(self) -> AppConfig:
        """Load persisted V5 AppConfig or initialize defaults."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM kv_config WHERE key = 'app_config'"
            ).fetchone()
        if row is None:
            cfg = build_default_config()
            self.save_config(cfg)
            return cfg
        data = json.loads(row["value_json"])
        return AppConfig.model_validate(data)

    def save_config(self, cfg: AppConfig) -> None:
        """Persist V5 AppConfig as JSON."""
        cfg.schema_version = SCHEMA_VERSION
        now = self.clock.now_utc().isoformat()
        payload = cfg.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_config (key, value_json, updated_at)
                VALUES ('app_config', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (payload, now),
            )
            conn.execute(
                """
                INSERT INTO kv_config (key, value_json, updated_at)
                VALUES ('schema_version', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (json.dumps(SCHEMA_VERSION), now),
            )

    def _load_json_kv(self, key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM kv_config WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["value_json"])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None

    def _save_json_kv(self, key: str, value: Dict[str, Any]) -> None:
        now = self.clock.now_utc().isoformat()
        payload = json.dumps(value, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_config (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, payload, now),
            )

    def _delete_kv(self, key: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM kv_config WHERE key = ?", (key,))

    def load_gas_ledger(self) -> Optional[Dict[str, Any]]:
        return self._load_json_kv("gas_ledger")

    def save_gas_ledger(self, ledger: Dict[str, Any]) -> None:
        self._save_json_kv("gas_ledger", ledger)

    def delete_gas_ledger(self) -> None:
        self._delete_kv("gas_ledger")

    def load_dhw_gas_ledger(self) -> Optional[Dict[str, Any]]:
        return self._load_json_kv("dhw_gas_ledger")

    def save_dhw_gas_ledger(self, ledger: Dict[str, Any]) -> None:
        self._save_json_kv("dhw_gas_ledger", ledger)

    def delete_dhw_gas_ledger(self) -> None:
        self._delete_kv("dhw_gas_ledger")

    def load_runtime_state(self) -> Optional[Dict[str, Any]]:
        return self._load_json_kv("runtime_fsm_state")

    def save_runtime_state(self, state: Dict[str, Any]) -> None:
        self._save_json_kv("runtime_fsm_state", state)

    def delete_runtime_state(self) -> None:
        self._delete_kv("runtime_fsm_state")

    def load_offline_cache(self, name: str) -> Optional[Dict[str, Any]]:
        return self._load_json_kv(f"offline_cache_{name}")

    def save_offline_cache(self, name: str, payload: Dict[str, Any]) -> None:
        self._save_json_kv(f"offline_cache_{name}", payload)

    def load_params_updated_at(self) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM kv_config WHERE key = 'params_updated_at'"
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["value_json"])
            return str(data) if data else None
        except json.JSONDecodeError:
            return None

    def save_params_updated_at(self, ts_iso: str) -> None:
        now = self.clock.now_utc().isoformat()
        payload = json.dumps(ts_iso)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_config (key, value_json, updated_at)
                VALUES ('params_updated_at', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (payload, now),
            )

    def insert_telemetry(
        self,
        ts: str,
        outdoor_temp: Optional[float],
        forecast_temp_2h: Optional[float],
        weighted_temp: Optional[float],
        target_temp: float,
        indoor_slope_c_per_h: float,
        flow_temp: Optional[float],
        return_temp: Optional[float],
        boiler_burning: bool,
        active_driver_mode: str,
        recommended_output: Optional[float],
        applied_output: Optional[float],
        control_mode: str,
        room_temps: Dict[str, Optional[float]],
        guard_reason: str,
        data_quality: str = "clean",
        gas_today_kwh: Optional[float] = None,
        dhw_active: bool = False,
        commute_state: str = "disabled",
        thermal_state: str = "active_burn",
        schedule_phase: str = "steady",
        occupancy_mode: str = "disabled",
        fan_active_count: int = 0,
    ) -> None:
        """Insert a single structured V5 telemetry row."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO telemetry (
                    ts, outdoor_temp, forecast_temp_2h, weighted_temp, target_temp,
                    indoor_slope_c_per_h, flow_temp, return_temp, boiler_burning,
                    active_driver_mode, recommended_output, applied_output,
                    control_mode, room_temps_json, guard_reason, data_quality, gas_today_kwh,
                    dhw_active, commute_state, thermal_state, schedule_phase, occupancy_mode,
                    fan_active_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    outdoor_temp,
                    forecast_temp_2h,
                    weighted_temp,
                    target_temp,
                    indoor_slope_c_per_h,
                    flow_temp,
                    return_temp,
                    1 if boiler_burning else 0,
                    active_driver_mode,
                    recommended_output,
                    applied_output,
                    control_mode,
                    json.dumps(room_temps, ensure_ascii=False),
                    guard_reason,
                    data_quality,
                    gas_today_kwh,
                    1 if dhw_active else 0,
                    commute_state,
                    thermal_state,
                    schedule_phase,
                    occupancy_mode,
                    int(fan_active_count),
                ),
            )

    @staticmethod
    def _parse_telemetry_rows(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["boiler_burning"] = bool(item["boiler_burning"])
            item["dhw_active"] = bool(item.get("dhw_active", 0))
            item["commute_state"] = str(item.get("commute_state") or "disabled")
            item["thermal_state"] = str(item.get("thermal_state") or "active_burn")
            item["schedule_phase"] = str(item.get("schedule_phase") or "steady")
            item["occupancy_mode"] = str(item.get("occupancy_mode") or "disabled")
            item["fan_active_count"] = int(item.get("fan_active_count") or 0)
            try:
                item["room_temps"] = json.loads(item.pop("room_temps_json") or "{}")
            except json.JSONDecodeError:
                item["room_temps"] = {}
            result.append(item)
        return result

    def query_telemetry(self, hours: int = 24) -> List[Dict[str, Any]]:
        cutoff = (self.clock.now_utc() - timedelta(hours=hours)).isoformat()
        return self.query_telemetry_since(cutoff)

    def query_telemetry_since(self, since_iso: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM telemetry WHERE ts >= ? ORDER BY ts ASC",
                (since_iso,),
            ).fetchall()
        return self._parse_telemetry_rows(rows)

    def query_gas_telemetry_history(self, days: int = 3) -> List[Dict[str, Any]]:
        cutoff = (self.clock.now_utc() - timedelta(days=max(1, days))).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ts, gas_today_kwh FROM telemetry WHERE ts >= ? AND gas_today_kwh IS NOT NULL ORDER BY ts ASC",
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_daily_climate(self, days: int = 15) -> Dict[str, Dict[str, float]]:
        cutoff = (self.clock.now_utc() - timedelta(days=max(1, days))).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ts, outdoor_temp, target_temp FROM telemetry "
                "WHERE ts >= ? AND outdoor_temp IS NOT NULL AND target_temp IS NOT NULL ORDER BY ts ASC",
                (cutoff,),
            ).fetchall()
        acc: Dict[str, List[float]] = {}
        for r in rows:
            try:
                dt = datetime.fromisoformat(str(r["ts"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            day = dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d")
            a = acc.setdefault(day, [0.0, 0.0, 0.0])
            a[0] += float(r["outdoor_temp"])
            a[1] += float(r["target_temp"])
            a[2] += 1.0
        return {
            day: {
                "outdoor_avg": round(a[0] / a[2], 2),
                "target_avg": round(a[1] / a[2], 2),
                "samples": a[2],
            }
            for day, a in acc.items()
            if a[2] > 0
        }

    def count_telemetry(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM telemetry").fetchone()
        return int(row["cnt"]) if row else 0

    def clear_demo_data(self) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM telemetry WHERE guard_reason LIKE '%观察模式演示数据%'"
            )
            conn.execute(
                "DELETE FROM learning_history WHERE summary LIKE '%基于过去 24 小时暖气片工况辨识：低温段升温略偏慢%'"
            )

    def clear_all_telemetry(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM telemetry")
            conn.execute("DELETE FROM control_actions")
            conn.execute("DELETE FROM learning_history")
            conn.execute("DELETE FROM kv_config WHERE key IN ('gas_ledger', 'dhw_gas_ledger', 'runtime_fsm_state')")

    def prune_old_records(self, retention_days: int = 90) -> Dict[str, int]:
        cutoff = (self.clock.now_utc() - timedelta(days=max(7, retention_days))).isoformat()
        with self._connect() as conn:
            cur1 = conn.execute("DELETE FROM telemetry WHERE ts < ?", (cutoff,))
            cur2 = conn.execute("DELETE FROM control_actions WHERE ts < ?", (cutoff,))
            conn.execute(
                """
                DELETE FROM learning_history
                WHERE id NOT IN (
                    SELECT id FROM learning_history ORDER BY id DESC LIMIT 30
                )
                """
            )
            tel_del = int(cur1.rowcount or 0)
            act_del = int(cur2.rowcount or 0)
            conn.execute("PRAGMA optimize;")
        try:
            with self._connect() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except sqlite3.OperationalError:
            pass
        if (tel_del + act_del) > 500:
            try:
                with self._connect() as conn:
                    conn.execute("VACUUM;")
            except sqlite3.OperationalError as exc:
                logger.warning("SQLite VACUUM skipped due to operational error: %s", exc)
        return {"telemetry_deleted": tel_del, "actions_deleted": act_del}

    def insert_action(
        self,
        ts: str,
        mode: str,
        driver_mode: str,
        entity_id: Optional[str],
        service: str,
        payload: Dict[str, Any],
        applied: bool,
        reason: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO control_actions (
                    ts, mode, driver_mode, entity_id, service, payload_json, applied, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    mode,
                    driver_mode,
                    entity_id,
                    service,
                    json.dumps(payload, ensure_ascii=False),
                    1 if applied else 0,
                    reason,
                ),
            )

    def query_actions(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM control_actions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["applied"] = bool(item["applied"])
            try:
                item["payload"] = json.loads(item.pop("payload_json") or "{}")
            except json.JSONDecodeError:
                item["payload"] = {}
            out.append(item)
        return out

    @staticmethod
    def _resolve_learning_status(
        raw_status: Optional[str],
        applied: bool,
        old_params: Dict[str, float],
        new_params: Dict[str, float],
    ) -> str:
        if raw_status in ("pending", "applied", "dismissed", "rolled_back", "no_change"):
            return raw_status
        if applied:
            return "applied"
        return "no_change" if old_params == new_params else "pending"

    @classmethod
    def _row_to_learning_snapshot(cls, row: sqlite3.Row) -> LearningSnapshot:
        old_params = json.loads(row["old_params_json"])
        new_params = json.loads(row["new_params_json"])
        applied = bool(row["applied"])
        raw_status = row["status"] if "status" in row.keys() else ""
        status = cls._resolve_learning_status(raw_status, applied, old_params, new_params)
        return LearningSnapshot(
            id=int(row["id"]),
            ts=row["ts"],
            rmse=float(row["rmse"]),
            max_overshoot=float(row["max_overshoot"]),
            cycles_per_hour=float(row["cycles_per_hour"]),
            comfort_score=float(row["comfort_score"]),
            efficiency_score=float(row["efficiency_score"]),
            estimated_loss_u=float(row["estimated_loss_u"]),
            estimated_heat_gain=float(row["estimated_heat_gain"]),
            old_params=old_params,
            new_params=new_params,
            summary=row["summary"],
            applied=applied,
            status=status,  # type: ignore[arg-type]
        )

    def insert_learning_snapshot(self, snap: LearningSnapshot) -> int:
        status = self._resolve_learning_status(snap.status, snap.applied, snap.old_params, snap.new_params)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO learning_history (
                    ts, rmse, max_overshoot, cycles_per_hour, comfort_score,
                    efficiency_score, estimated_loss_u, estimated_heat_gain,
                    old_params_json, new_params_json, summary, applied, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap.ts,
                    snap.rmse,
                    snap.max_overshoot,
                    snap.cycles_per_hour,
                    snap.comfort_score,
                    snap.efficiency_score,
                    snap.estimated_loss_u,
                    snap.estimated_heat_gain,
                    json.dumps(snap.old_params, ensure_ascii=False),
                    json.dumps(snap.new_params, ensure_ascii=False),
                    snap.summary,
                    1 if snap.applied else 0,
                    status,
                ),
            )
            return int(cur.lastrowid)

    def update_learning_snapshot(self, snapshot_id: int, snap: LearningSnapshot) -> None:
        status = self._resolve_learning_status(snap.status, snap.applied, snap.old_params, snap.new_params)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE learning_history
                SET ts = ?, rmse = ?, max_overshoot = ?, cycles_per_hour = ?,
                    comfort_score = ?, efficiency_score = ?, estimated_loss_u = ?,
                    estimated_heat_gain = ?, old_params_json = ?, new_params_json = ?,
                    summary = ?, applied = ?, status = ?
                WHERE id = ?
                """,
                (
                    snap.ts,
                    snap.rmse,
                    snap.max_overshoot,
                    snap.cycles_per_hour,
                    snap.comfort_score,
                    snap.efficiency_score,
                    snap.estimated_loss_u,
                    snap.estimated_heat_gain,
                    json.dumps(snap.old_params, ensure_ascii=False),
                    json.dumps(snap.new_params, ensure_ascii=False),
                    snap.summary,
                    1 if snap.applied else 0,
                    status,
                    snapshot_id,
                ),
            )

    def query_learning_history(self, limit: int = 30) -> List[LearningSnapshot]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM learning_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_learning_snapshot(row) for row in rows]

    def get_learning_snapshot(self, snapshot_id: int) -> Optional[LearningSnapshot]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM learning_history WHERE id = ?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_learning_snapshot(row)

    def update_learning_status(self, snapshot_id: int, applied: bool, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE learning_history SET applied = ?, status = ? WHERE id = ?",
                (1 if applied else 0, status, snapshot_id),
            )

    def seed_demo_data_if_empty(self) -> None:
        """Populate 24 hours of realistic V5 high-penetration radiator demo telemetry."""
        if self.count_telemetry() > 0:
            return
        now = self.clock.now_utc()
        rows = []
        room_temp = 20.6
        standby = False
        for step in range(288):
            t = now - timedelta(minutes=5 * (287 - step))
            local_dt = t.astimezone(BEIJING_TZ)
            local_hour = local_dt.hour + local_dt.minute / 60.0
            outdoor = 5.0 + 3.8 * math.sin((local_hour - 9.0) * math.pi / 12.0)
            forecast_2h = 5.0 + 3.8 * math.sin((local_hour - 7.0) * math.pi / 12.0)
            is_day = 7.5 <= local_hour < 22.0
            target = 20.8 if is_day else 19.8

            if room_temp >= target + 0.12:
                standby = True
            elif room_temp <= target - 0.10:
                standby = False

            dhw_active = (21.5 <= local_hour <= 21.75)
            burning = (not standby) and (not dhw_active)
            cmd_flow = 30.0 if standby else round(max(64.0, min(70.0, 40.5 + 1.10 * max(0.0, target - outdoor) * 1.45)), 1)
            heat_in = 0.036 * max(0.0, cmd_flow - room_temp) if burning else 0.0
            heat_loss = 0.030 * (room_temp - outdoor)
            prev_temp = room_temp
            room_temp = room_temp + (heat_in - heat_loss) * (5.0 / 60.0)
            slope_c_per_h = (room_temp - prev_temp) * 12.0
            flow_temp = cmd_flow if burning else max(room_temp + 3.0, 32.0)
            return_temp = flow_temp - (8.0 if burning else 1.5)
            t_state = "dhw_recover" if dhw_active else ("standby_coast" if standby else "active_burn")
            s_phase = "steady" if (is_day or local_hour < 6.5) else ("preheat" if local_hour < 7.5 else "ramp_down")

            room_temps = {
                "living_room": round(room_temp + 0.12, 2),
                "master_bedroom": round(room_temp - 0.25, 2),
                "study": round(room_temp + 0.05, 2),
                "guest_bedroom": round(room_temp - 0.55, 2),
            }
            rows.append(
                (
                    t.isoformat(),
                    round(outdoor, 2),
                    round(forecast_2h, 2),
                    round(room_temp, 2),
                    target,
                    round(slope_c_per_h, 3),
                    round(flow_temp, 1),
                    round(return_temp, 1),
                    1 if burning else 0,
                    "flow_temp",
                    cmd_flow,
                    cmd_flow,
                    "shadow",
                    json.dumps(room_temps, ensure_ascii=False),
                    "观察模式演示数据（V5 高水温穿透 + 零耗气休眠）",
                    "clean",
                    None,
                    1 if dhw_active else 0,
                    "occupied_comfort",
                    t_state,
                    s_phase,
                    "occupied_comfort",
                    0,
                )
            )
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO telemetry (
                    ts, outdoor_temp, forecast_temp_2h, weighted_temp, target_temp,
                    indoor_slope_c_per_h, flow_temp, return_temp, boiler_burning,
                    active_driver_mode, recommended_output, applied_output,
                    control_mode, room_temps_json, guard_reason, data_quality,
                    gas_today_kwh, dhw_active, commute_state, thermal_state,
                    schedule_phase, occupancy_mode, fan_active_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

            baseline_old = {
                "curve_slope": 1.06,
                "curve_intercept": 40.0,
                "estimated_warmup_rate_c_per_h": 1.15,
            }
            baseline_new = {
                "curve_slope": 1.10,
                "curve_intercept": 40.5,
                "estimated_warmup_rate_c_per_h": 1.20,
            }
            conn.execute(
                """
                INSERT INTO learning_history (
                    ts, rmse, max_overshoot, cycles_per_hour, comfort_score,
                    efficiency_score, estimated_loss_u, estimated_heat_gain,
                    old_params_json, new_params_json, summary, applied, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (now - timedelta(hours=1)).isoformat(),
                    0.16,
                    0.14,
                    1.85,
                    94.6,
                    92.8,
                    0.030,
                    0.036,
                    json.dumps(baseline_old, ensure_ascii=False),
                    json.dumps(baseline_new, ensure_ascii=False),
                    "基于过去 24 小时暖气片工况辨识：低温段升温略偏慢，微调气候补偿曲线截距至 40.5°C、斜率至 1.10。",
                    1,
                    "applied",
                ),
            )
