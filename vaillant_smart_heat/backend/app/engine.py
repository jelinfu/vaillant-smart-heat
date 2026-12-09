"""Main background heating orchestration engine for Vaillant SmartHeat."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
import re
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set, Tuple

from .controller import DualLoopController, is_flow_temp_climate_attrs
from .database import BEIJING_TZ, Database
from .discovery import _miot_device_key, scan_entities
from .fusion import SensorFusion, resolve_coast_floor_temp, resolve_schedule_with_ramps
from .guard import AntiShortCycleGuard
from .ha_client import HAClient, is_supervisor_env
from .learner import SelfLearningEngine
from .models import (
    AppConfig,
    BoilerStatus,
    CommuteEcoStatus,
    ControlSnapshot,
    ControllerParams,
    DiscoveredEntities,
    EntityBinding,
    GasBillingConfig,
    HAConfig,
    HydronicBalanceReport,
    LearningSnapshot,
    ManualOverride,
    ScheduleBlock,
    ShiftEvent,
    WeatherForecastDay,
    WeatherForecastResponse,
    WorkCalendarConfig,
)
from .billing import anchor_gas_billing_config, build_gas_billing_summary
from .hydronic import analyze_hydronic_balance
from .work_calendar import (
    evaluate_commute_eco,
    fetch_ics_text,
    parse_ics_shifts,
    parse_occupancy_state,
)
from .weather import (
    aggregate_forecast_to_days,
    estimate_day_gas,
    fit_gas_coefficient,
    schedule_daily_mean_target,
)

logger = logging.getLogger("smartheat.engine")


def _safe_float(val: Any) -> Optional[float]:
    try:
        if val in (None, "", "unknown", "unavailable"):
            return None
        return float(val)
    except (ValueError, TypeError):
        return None


def _resolve_local_time(now_utc: datetime) -> datetime:
    """Resolve local timezone safely, falling back to Beijing CST if container defaults to UTC."""
    local_dt = now_utc.astimezone()
    tz_env = os.environ.get("TZ", "").strip().upper()
    if local_dt.utcoffset() == timedelta(0) and tz_env not in ("UTC", "GMT", "ETC/UTC"):
        return now_utc.astimezone(BEIJING_TZ)
    return local_dt


class HeatingEngine:
    """Coordinates HA polling, sensor fusion, dual-loop control, protection guard, and learning."""

    def __init__(self, db: Database, loop_interval_sec: int = 30) -> None:
        self.db = db
        self.loop_interval_sec = loop_interval_sec
        self.config: AppConfig = self.db.load_config()
        if self.config.ha.connection_mode == "demo":
            self.db.seed_demo_data_if_empty()

        self.ha_client = HAClient(self.config.ha)
        self.fusion = SensorFusion()
        self.fusion.seed_room_history(self.db.query_telemetry(hours=24))
        self.controller = DualLoopController()
        self.guard = AntiShortCycleGuard()
        self.learner = SelfLearningEngine(self.db)

        self.db.prune_old_records(self.config.params.retention_days)
        latest_learn = self.db.query_learning_history(limit=1)
        self._rc_heat_gain = latest_learn[0].estimated_heat_gain if latest_learn else 0.042
        self._rc_loss_u = latest_learn[0].estimated_loss_u if latest_learn else 0.028

        self._latest_snapshot: Optional[ControlSnapshot] = None
        self._last_applied_output: Optional[float] = None
        self._last_applied_at: Optional[str] = None
        self._last_telemetry_persist: Optional[datetime] = None
        self._last_learning_run: Optional[datetime] = None
        if latest_learn:
            try:
                parsed_ts = datetime.fromisoformat(latest_learn[0].ts)
                if parsed_ts.tzinfo is None:
                    parsed_ts = parsed_ts.replace(tzinfo=timezone.utc)
                self._last_learning_run = parsed_ts.astimezone(timezone.utc)
            except ValueError:
                self._last_learning_run = None
        self._last_prune_at: Optional[datetime] = datetime.now(timezone.utc)
        self._last_forecast_fetch: Optional[datetime] = None
        self._cached_forecast_2h: Optional[float] = None
        self._notified_at: Dict[str, datetime] = {}
        self._previously_offline_rooms: Set[str] = set()
        self._aux_entities_enriched: bool = False
        self._gas_ledger: Optional[Dict[str, Any]] = self.db.load_gas_ledger()
        self._dhw_gas_ledger: Optional[Dict[str, Any]] = self.db.load_dhw_gas_ledger()
        self._weekly_forecast_cache: Optional[WeatherForecastResponse] = None
        self._weekly_forecast_at: Optional[datetime] = None
        self._cached_shifts: List[ShiftEvent] = []
        self._last_calendar_sync: Optional[datetime] = None
        self._calendar_sync_error: Optional[str] = None
        self._prev_home_occupied: Optional[bool] = None
        self._away_since: Optional[datetime] = None
        self._prev_commute_state: str = "disabled"
        self._arrival_boost_until: Optional[datetime] = None
        self._coming_home_until: Optional[datetime] = None
        self._was_gateway_offline: bool = False

        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._ws_subscribers: List[Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]] = []

    def add_ws_subscriber(self, cb: Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]) -> None:
        self._ws_subscribers.append(cb)

    def remove_ws_subscriber(self, cb: Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]) -> None:
        if cb in self._ws_subscribers:
            self._ws_subscribers.remove(cb)

    async def start(self) -> None:
        self.ha_client.start_ws_listener()
        await self.step_once(force_telemetry=False)
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.ha_client.stop_ws_listener()

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.sleep(self.loop_interval_sec)
                if self._stop_event.is_set():
                    break
                await self.step_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error in heating engine loop: %s", exc)

    def _auto_enrich_aux_entities(self, states: List[Dict[str, Any]]) -> None:
        """Backfill missing gas, refill, and room battery bindings without overwriting user settings."""
        if self._aux_entities_enriched or not states or self.config.ha.connection_mode != "ha":
            return
        self._aux_entities_enriched = True
        scanned = scan_entities(states)
        ent = self.config.entities
        sug = scanned.suggested_binding
        changed = False

        for attr in ("gas_today_sensor", "gas_yesterday_sensor", "gas_monthly_sensor", "boiler_refill_sensor"):
            if getattr(ent, attr) is None and getattr(sug, attr) is not None:
                setattr(ent, attr, getattr(sug, attr))
                changed = True

        by_key = {r.id: r for r in scanned.suggested_rooms}
        for room in ent.rooms:
            if room.battery_entity is None:
                rkey = _miot_device_key(room.temp_entity)
                cand = by_key.get(rkey)
                if cand and cand.battery_entity:
                    room.battery_entity = cand.battery_entity
                    changed = True

        if changed:
            self.db.save_config(self.config)

    def reset_gas_ledger(self) -> None:
        """Reset cached and persisted Beijing-time CH & DHW gas ledgers."""
        self._gas_ledger = None
        self._dhw_gas_ledger = None
        self.db.delete_gas_ledger()
        self.db.delete_dhw_gas_ledger()

    @staticmethod
    def _is_full_beijing_day(started_iso: Optional[str]) -> bool:
        """Return True if recording for that Beijing day started near 00:00 CST."""
        if not started_iso:
            return False
        try:
            dt = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
        except ValueError:
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_bj = dt.astimezone(BEIJING_TZ)
        return dt_bj.hour == 0 and dt_bj.minute <= 30

    def _bootstrap_gas_ledger_from_telemetry(self, factor: float) -> Optional[Dict[str, Any]]:
        """Backfill Beijing-time daily gas totals from existing DB telemetry samples."""
        rows = self.db.query_gas_telemetry_history(days=3)
        if not rows:
            return None

        scale = max(0.01, float(factor))
        daily_raw: Dict[str, float] = {}
        day_started_at: Dict[str, str] = {}
        prev_cal: Optional[float] = None
        last_dt_bj: Optional[datetime] = None

        for r in rows:
            val = _safe_float(r.get("gas_today_kwh"))
            if val is None or val < 0:
                continue
            try:
                dt = datetime.fromisoformat(str(r["ts"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_bj = dt.astimezone(BEIJING_TZ)
            day_bj = dt_bj.strftime("%Y-%m-%d")

            if day_bj not in day_started_at:
                day_started_at[day_bj] = dt_bj.isoformat()
                daily_raw.setdefault(day_bj, 0.0)

            if prev_cal is not None:
                if val >= prev_cal:
                    delta_cal = val - prev_cal
                elif (prev_cal - val) > 0.2:
                    # Vaillant gateway daily counter rolled over mid-day
                    delta_cal = val
                else:
                    delta_cal = 0.0
                daily_raw[day_bj] = round(daily_raw[day_bj] + (delta_cal / scale), 4)

            prev_cal = val
            last_dt_bj = dt_bj

        if prev_cal is None or last_dt_bj is None:
            return None

        return {
            "last_raw_today": round(prev_cal / scale, 4),
            "last_day_bj": last_dt_bj.strftime("%Y-%m-%d"),
            "last_month_bj": last_dt_bj.strftime("%Y-%m"),
            "daily_raw": daily_raw,
            "day_started_at": day_started_at,
            "monthly_raw": {},
        }

    def _step_beijing_gas_ledger(
        self,
        ledger: Optional[Dict[str, Any]],
        save_fn: Callable[[Dict[str, Any]], None],
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        reset_drop_threshold: float,
        bootstrap_fn: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Advance a Beijing-time daily/monthly gas ledger regardless of gateway clock."""
        if raw_today is None or raw_today < 0:
            return ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday

        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        now_bj = now_utc.astimezone(BEIJING_TZ)
        today_bj = now_bj.strftime("%Y-%m-%d")
        yesterday_bj = (now_bj - timedelta(days=1)).strftime("%Y-%m-%d")
        month_bj = now_bj.strftime("%Y-%m")

        if ledger is None:
            boot = bootstrap_fn() if bootstrap_fn is not None else None
            if boot is not None:
                ledger = boot
            else:
                monthly_init = {month_bj: round(raw_monthly, 4)} if raw_monthly is not None else {}
                new_ledger: Dict[str, Any] = {
                    "last_raw_today": round(raw_today, 4),
                    "last_day_bj": today_bj,
                    "last_month_bj": month_bj,
                    "daily_raw": {today_bj: round(raw_today, 4)},
                    "day_started_at": {today_bj: now_bj.isoformat()},
                    "monthly_raw": monthly_init,
                }
                save_fn(new_ledger)
                return new_ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday

        daily_raw: Dict[str, float] = dict(ledger.get("daily_raw") or {})
        day_started_at: Dict[str, str] = dict(ledger.get("day_started_at") or {})
        monthly_raw: Dict[str, float] = dict(ledger.get("monthly_raw") or {})

        prev = _safe_float(ledger.get("last_raw_today"))
        if prev is None:
            delta = 0.0
        elif raw_today >= prev:
            delta = raw_today - prev
        elif (prev - raw_today) > reset_drop_threshold:
            # Vaillant counter reset mid-day (e.g. ~13:20 CST)
            delta = raw_today
        else:
            delta = 0.0

        day_rolled = today_bj != ledger.get("last_day_bj")
        month_rolled = month_bj != ledger.get("last_month_bj")
        seeded_month = False

        if day_rolled:
            daily_raw[today_bj] = round(delta, 4)
            day_started_at[today_bj] = now_bj.isoformat()
        else:
            if today_bj not in day_started_at:
                day_started_at[today_bj] = now_bj.isoformat()
            daily_raw[today_bj] = round(float(daily_raw.get(today_bj, 0.0)) + delta, 4)

        if month_rolled:
            monthly_raw[month_bj] = round(delta, 4)
        elif month_bj not in monthly_raw:
            if raw_monthly is not None:
                monthly_raw[month_bj] = round(raw_monthly, 4)
                seeded_month = True
        else:
            monthly_raw[month_bj] = round(float(monthly_raw.get(month_bj, 0.0)) + delta, 4)

        # Prune older keys (keep last 40 days, last 13 months)
        if len(daily_raw) > 40:
            keep_days = sorted(daily_raw.keys())[-40:]
            daily_raw = {k: daily_raw[k] for k in keep_days}
            day_started_at = {k: day_started_at[k] for k in keep_days if k in day_started_at}
        if len(monthly_raw) > 13:
            keep_months = sorted(monthly_raw.keys())[-13:]
            monthly_raw = {k: monthly_raw[k] for k in keep_months}

        ledger["last_raw_today"] = round(raw_today, 4)
        ledger["last_day_bj"] = today_bj
        ledger["last_month_bj"] = month_bj
        ledger["daily_raw"] = daily_raw
        ledger["day_started_at"] = day_started_at
        ledger["monthly_raw"] = monthly_raw

        if delta > 0 or day_rolled or month_rolled or seeded_month:
            save_fn(ledger)

        today_out = float(daily_raw.get(today_bj, 0.0))
        if yesterday_bj in daily_raw and self._is_full_beijing_day(day_started_at.get(yesterday_bj)):
            yesterday_out: Optional[float] = float(daily_raw[yesterday_bj])
        else:
            yesterday_out = raw_yesterday

        monthly_out: Optional[float] = (
            float(monthly_raw[month_bj]) if month_bj in monthly_raw else raw_monthly
        )
        return ledger, today_out, yesterday_out, monthly_out, yesterday_out

    def _update_beijing_gas_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        factor: float,
    ) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Track CH gas totals with exact Beijing 00:00 daily/monthly resets."""
        ledger, today_out, yest_out, mon_out, cal_yest = self._step_beijing_gas_ledger(
            self._gas_ledger,
            self.db.save_gas_ledger,
            now_utc,
            raw_today,
            raw_yesterday,
            raw_monthly,
            reset_drop_threshold=0.5,
            bootstrap_fn=lambda: self._bootstrap_gas_ledger_from_telemetry(factor),
        )
        self._gas_ledger = ledger
        return today_out, yest_out, mon_out, cal_yest

    def _update_beijing_dhw_gas_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        """Track DHW gas totals with exact Beijing 00:00 daily/monthly resets."""
        ledger, today_out, yest_out, mon_out, _ = self._step_beijing_gas_ledger(
            self._dhw_gas_ledger,
            self.db.save_dhw_gas_ledger,
            now_utc,
            raw_today,
            raw_yesterday,
            raw_monthly,
            reset_drop_threshold=0.2,
            bootstrap_fn=None,
        )
        self._dhw_gas_ledger = ledger
        return today_out, yest_out, mon_out

    def _parse_boiler_status(
        self,
        states_map: Dict[str, Dict[str, Any]],
        now_utc: Optional[datetime] = None,
    ) -> Tuple[BoilerStatus, Optional[Dict[str, Any]]]:
        ent = self.config.entities
        climate_state = states_map.get(ent.climate_entity) if ent.climate_entity else None
        climate_attrs = (climate_state.get("attributes") or {}) if climate_state else None

        flow_num_state = states_map.get(ent.flow_temp_number) if ent.flow_temp_number else None
        curve_num_state = states_map.get(ent.heating_curve_number) if ent.heating_curve_number else None
        flow_sens_state = states_map.get(ent.flow_temp_sensor) if ent.flow_temp_sensor else None
        ret_sens_state = states_map.get(ent.return_temp_sensor) if ent.return_temp_sensor else None
        flame_state = states_map.get(ent.flame_sensor) if ent.flame_sensor else None
        press_state = states_map.get(ent.pressure_sensor) if ent.pressure_sensor else None
        refill_state = states_map.get(ent.boiler_refill_sensor) if ent.boiler_refill_sensor else None

        burner_on = False
        modulation_pct: Optional[float] = None
        if flame_state:
            raw_flame = str(flame_state.get("state", "")).lower()
            flame_unit = str((flame_state.get("attributes") or {}).get("unit_of_measurement", ""))
            flame_eid = str(flame_state.get("entity_id", "")).lower()
            if flame_unit == "%" or "modulation" in flame_eid or "火力" in flame_eid:
                m_val = _safe_float(raw_flame)
                if m_val is not None:
                    modulation_pct = max(0.0, min(100.0, round(m_val, 1)))
            if raw_flame in ("on", "true", "heating", "burning"):
                burner_on = True
            elif "burn_status" in flame_eid and flame_unit != "%":
                # Raw Vaillant eBUS burn_status codes (e.g. 7 = pump overrun/idle, 4 = active burner)
                if raw_flame == "4":
                    burner_on = True
                elif climate_attrs:
                    burner_on = str(climate_attrs.get("hvac_action", "")).lower() == "heating"
            else:
                num_flame = _safe_float(raw_flame)
                if num_flame is not None and num_flame > 0:
                    burner_on = True
        elif climate_attrs:
            burner_on = str(climate_attrs.get("hvac_action", "")).lower() == "heating"

        # Detect Vaillant eBUS burn_status code to distinguish DHW (S.14/S.24) from space heating
        burn_code: Optional[int] = None
        if flame_state:
            f_eid = str(flame_state.get("entity_id", "")).lower()
            f_unit = str((flame_state.get("attributes") or {}).get("unit_of_measurement", ""))
            if "burn_status" in f_eid and f_unit != "%":
                bc_val = _safe_float(flame_state.get("state"))
                if bc_val is not None:
                    burn_code = int(round(bc_val))
        if burn_code is None:
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if eid_low.startswith("sensor.") and "burn_status" in eid_low:
                    st_unit = str((st.get("attributes") or {}).get("unit_of_measurement", ""))
                    if st_unit != "%":
                        bc_val = _safe_float(st.get("state"))
                        if bc_val is not None:
                            burn_code = int(round(bc_val))
                            break

        dhw_active = False
        if burn_code is not None and (burn_code in (14, 24) or (burner_on and 10 <= burn_code <= 29)):
            dhw_active = True
        elif burner_on and burn_code != 4 and climate_attrs is not None:
            hvac_action = str(climate_attrs.get("hvac_action", "")).strip().lower()
            if hvac_action and hvac_action not in ("heating", "unknown", "unavailable", "none"):
                dhw_active = True

        burning = burner_on and not dhw_active
        s08_lockout = burn_code == 8

        flow_setpoint = _safe_float(flow_num_state.get("state")) if flow_num_state else None
        if flow_setpoint is None and climate_attrs and is_flow_temp_climate_attrs(climate_attrs):
            flow_setpoint = _safe_float(climate_attrs.get("temperature"))

        pressure_bar = _safe_float(press_state.get("state")) if press_state else None
        need_refill = False
        if refill_state and str(refill_state.get("state", "")).lower() in ("on", "true", "problem", "1"):
            need_refill = True
        elif pressure_bar is not None and pressure_bar < 0.8:
            need_refill = True

        def _read_gas_raw(eid: Optional[str]) -> Optional[float]:
            if not eid or eid not in states_map:
                return None
            return _safe_float(states_map[eid].get("state"))

        factor = float(self.config.params.gas_calibration_factor)
        dhw_factor = float(self.config.params.dhw_gas_calibration_factor)
        raw_today = _read_gas_raw(ent.gas_today_sensor)
        raw_yesterday = _read_gas_raw(ent.gas_yesterday_sensor)
        raw_monthly = _read_gas_raw(ent.gas_monthly_sensor)
        today_bj_raw, yesterday_bj_raw, monthly_bj_raw, raw_yesterday_for_cal = self._update_beijing_gas_ledger(
            now_utc or datetime.now(timezone.utc),
            raw_today,
            raw_yesterday,
            raw_monthly,
            factor,
        )

        def _parse_bool_sensor(substr: str) -> Optional[bool]:
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if eid_low.startswith("sensor.") and substr in eid_low:
                    raw = str(st.get("state", "")).strip().lower()
                    if raw in ("on", "true"):
                        return True
                    if raw in ("off", "false"):
                        return False
                    val = _safe_float(raw)
                    if val is not None:
                        return val >= 1.0
            return None

        def _parse_int_sensor(*substrs: str) -> Optional[int]:
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if eid_low.startswith("sensor.") and any(sub in eid_low for sub in substrs):
                    val = _safe_float(st.get("state"))
                    if val is not None:
                        return int(round(val))
            return None

        def _find_numeric_gas(*keywords: str) -> Optional[float]:
            candidates: List[Tuple[int, float]] = []
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if eid_low.startswith("sensor.") and all(kw in eid_low for kw in keywords):
                    val = _safe_float(st.get("state"))
                    if val is not None:
                        prio = 0 if "zhi_neng_wang_guan" in eid_low else 1
                        candidates.append((prio, val))
            if not candidates:
                return None
            candidates.sort(key=lambda x: x[0])
            return candidates[0][1]

        def _parse_binary_sensor(*substrs: str) -> Optional[bool]:
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if eid_low.startswith("binary_sensor.") and any(sub in eid_low for sub in substrs):
                    raw = str(st.get("state", "")).strip().lower()
                    if raw in ("on", "true"):
                        return True
                    if raw in ("off", "false"):
                        return False
            return None

        def _parse_vaillant_text_sensor(*substrs: str, require_vaillant: bool = False) -> Optional[str]:
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if not eid_low.startswith("sensor."):
                    continue
                if require_vaillant and not any(
                    v in eid_low for v in ("vaillant", "familyconnect", "zhi_neng_wang_guan")
                ):
                    continue
                if any(sub in eid_low for sub in substrs):
                    raw = str(st.get("state", "")).strip()
                    if raw and raw.lower() not in ("unknown", "unavailable", "none"):
                        return raw
            return None

        def _parse_cloud_last_update() -> Optional[str]:
            """Find the vaillant_plus `last_update` timestamp sensor (entity id may lack the device name)."""
            best: Optional[Tuple[int, str]] = None
            for eid, st in states_map.items():
                eid_low = eid.lower()
                if not eid_low.startswith("sensor.") or ("last_cloud_update" not in eid_low and "last_update" not in eid_low):
                    continue
                raw = str(st.get("state", "")).strip()
                if not raw or raw.lower() in ("unknown", "unavailable", "none"):
                    continue
                try:
                    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if any(v in eid_low for v in ("vaillant", "familyconnect", "zhi_neng_wang_guan")):
                    prio = 0
                elif re.fullmatch(r"sensor\.(last_cloud_update|last_update)(_\d+)?", eid_low):
                    prio = 1
                else:
                    continue
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                text = dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
                if best is None or prio < best[0]:
                    best = (prio, text)
            return best[1] if best else None

        ch_burning_bin = _parse_binary_sensor("central_heating_burning")
        dhw_burning_bin = _parse_binary_sensor("domestic_hot_water_burning")
        s08_bin = _parse_binary_sensor("anti_cycling_lock")
        cloud_connected = _parse_binary_sensor("cloud_connection")
        burn_status_text = _parse_vaillant_text_sensor("boiler_status")
        cloud_last_update = _parse_cloud_last_update()
        cloud_reconnect_count = _parse_int_sensor("reconnect_count")

        if dhw_burning_bin is not None:
            dhw_active = dhw_burning_bin
        if ch_burning_bin is not None:
            burning = ch_burning_bin and not dhw_active
        if s08_bin is not None:
            s08_lockout = s08_bin

        climate_unavailable = (
            climate_state is not None
            and str(climate_state.get("state", "")).strip().lower() in ("unavailable", "unknown")
        )
        gateway_offline = bool(
            (cloud_connected is False)
            or (self.config.ha.connection_mode != "demo" and climate_unavailable)
        )

        fan_speed = _parse_int_sensor("fan_speed")
        pump_running = _parse_bool_sensor("pump_status")
        fan_running = _parse_bool_sensor("fan_status")
        if fan_running is None and fan_speed is not None:
            fan_running = fan_speed > 0
        ebus_ok = _parse_bool_sensor("ebus_status")
        wifi_rssi = _parse_int_sensor("wi_fi_rssi", "wifi_rssi")

        boiler_fault_set: Set[str] = set()
        gateway_fault_set: Set[str] = set()
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if eid_low.startswith("sensor.") and "fault_list" in eid_low:
                fval = _safe_float(st.get("state"))
                if fval is None:
                    continue
                code = int(round(fval))
                if code in (0, 65535):
                    continue
                if "gateway_fault_list" in eid_low:
                    gateway_fault_set.add(f"G.{code}")
                else:
                    boiler_fault_set.add(f"F.{code}")

        # Resolve water_heater entity for DHW control
        wh_eid = ent.water_heater_entity if (ent.water_heater_entity and ent.water_heater_entity in states_map) else None
        if wh_eid is None:
            wh_candidates = [eid for eid in states_map if eid.lower().startswith("water_heater.")]
            wh_candidates.sort(key=lambda e: (0 if "vaillant" in e.lower() else 1, e))
            if wh_candidates:
                wh_eid = wh_candidates[0]

        wh_state = states_map.get(wh_eid) if wh_eid else None
        wh_attrs = (wh_state.get("attributes") or {}) if wh_state else {}
        dhw_mode: Optional[str] = None
        if wh_state:
            raw_wh_state = str(wh_state.get("state", "")).strip().lower()
            if raw_wh_state and raw_wh_state not in ("unknown", "unavailable", "none"):
                dhw_mode = raw_wh_state
        dhw_setpoint = _safe_float(wh_attrs.get("temperature")) if wh_attrs else None
        if dhw_setpoint is None:
            for eid, st in states_map.items():
                el = eid.lower()
                if el.startswith("sensor.") and "domestic_hot_water" in el and "setpoint" in el:
                    dhw_setpoint = _safe_float(st.get("state"))
                    if dhw_setpoint is not None:
                        break
        dhw_min_temp = _safe_float(wh_attrs.get("min_temp")) or 35.0
        dhw_max_temp = _safe_float(wh_attrs.get("max_temp")) or 65.0

        raw_ch_yearly = _find_numeric_gas("central_heating", "gas_consumption", "yearly")
        raw_dhw_today = _find_numeric_gas("domestic_hot_water", "gas_consumption", "today")
        raw_dhw_yesterday = _find_numeric_gas("domestic_hot_water", "gas_consumption", "yesterday")
        raw_dhw_monthly = _find_numeric_gas("domestic_hot_water", "gas_consumption", "monthly")
        raw_dhw_yearly = _find_numeric_gas("domestic_hot_water", "gas_consumption", "yearly")
        dhw_today_bj_raw, dhw_yesterday_bj_raw, dhw_monthly_bj_raw = self._update_beijing_dhw_gas_ledger(
            now_utc or datetime.now(timezone.utc),
            raw_dhw_today,
            raw_dhw_yesterday,
            raw_dhw_monthly,
        )

        boiler = BoilerStatus(
            burning=burning,
            dhw_active=dhw_active,
            s08_lockout=s08_lockout,
            burn_status_code=burn_code,
            modulation_pct=modulation_pct,
            flow_temp=_safe_float(flow_sens_state.get("state")) if flow_sens_state else None,
            return_temp=_safe_float(ret_sens_state.get("state")) if ret_sens_state else None,
            pressure_bar=pressure_bar,
            need_refill_water=need_refill,
            gas_today_kwh=round(today_bj_raw * factor, 1) if today_bj_raw is not None else None,
            gas_yesterday_kwh=round(yesterday_bj_raw * factor, 1) if yesterday_bj_raw is not None else None,
            gas_monthly_kwh=round(monthly_bj_raw * factor, 1) if monthly_bj_raw is not None else None,
            gas_raw_yesterday_kwh=round(raw_yesterday_for_cal, 1) if raw_yesterday_for_cal is not None else None,
            gas_calibration_factor=round(factor, 3),
            climate_current_temp=_safe_float(climate_attrs.get("current_temperature")) if climate_attrs else None,
            climate_target_temp=_safe_float(climate_attrs.get("temperature")) if climate_attrs else None,
            climate_hvac_action=str(climate_attrs.get("hvac_action")) if climate_attrs and climate_attrs.get("hvac_action") else None,
            flow_setpoint=flow_setpoint,
            heating_curve=_safe_float(curve_num_state.get("state")) if curve_num_state else None,
            pump_running=pump_running,
            fan_running=fan_running,
            fan_speed=fan_speed,
            ebus_ok=ebus_ok,
            wifi_rssi=wifi_rssi,
            boiler_faults=sorted(boiler_fault_set),
            gateway_faults=sorted(gateway_fault_set),
            water_heater_entity=wh_eid,
            dhw_mode=dhw_mode,
            dhw_setpoint=dhw_setpoint,
            dhw_min_temp=dhw_min_temp,
            dhw_max_temp=dhw_max_temp,
            gas_yearly_kwh=round(raw_ch_yearly * factor, 1) if raw_ch_yearly is not None else None,
            dhw_gas_today_kwh=round(dhw_today_bj_raw * dhw_factor, 1) if dhw_today_bj_raw is not None else None,
            dhw_gas_yesterday_kwh=round(dhw_yesterday_bj_raw * dhw_factor, 1) if dhw_yesterday_bj_raw is not None else None,
            dhw_gas_monthly_kwh=round(dhw_monthly_bj_raw * dhw_factor, 1) if dhw_monthly_bj_raw is not None else None,
            dhw_gas_yearly_kwh=round(raw_dhw_yearly * dhw_factor, 1) if raw_dhw_yearly is not None else None,
            dhw_gas_calibration_factor=round(dhw_factor, 3),
            burn_status_text=burn_status_text,
            cloud_connected=cloud_connected,
            cloud_last_update=cloud_last_update,
            cloud_reconnect_count=cloud_reconnect_count,
            gateway_offline=gateway_offline,
        )
        return boiler, climate_attrs

    async def step_once(self, force_telemetry: bool = False) -> ControlSnapshot:
        """Execute one complete sensing -> fusion -> control -> guard -> actuate cycle."""
        now_utc = datetime.now(timezone.utc)
        now_local = _resolve_local_time(now_utc)
        conn_ok = True
        conn_msg = "本地演示模拟运行中" if self.config.ha.connection_mode == "demo" else "已连接 Home Assistant"

        states_map: Dict[str, Dict[str, Any]] = {}
        try:
            states = await self.ha_client.get_states()
            states_map = {s["entity_id"]: s for s in states}
            self._auto_enrich_aux_entities(states)
        except Exception as exc:
            conn_ok = False
            conn_msg = f"读取 HA 状态失败: {exc}"
            states_map = self.ha_client.get_cached_states_map()

        # Fetch weather forecast every 15 minutes
        if self.config.entities.weather_entity:
            if (
                self._last_forecast_fetch is None
                or (now_utc - self._last_forecast_fetch) >= timedelta(minutes=15)
            ):
                fc = await self.ha_client.get_weather_forecast(self.config.entities.weather_entity)
                if fc is not None:
                    self._cached_forecast_2h = fc
                self._last_forecast_fetch = now_utc

        outdoor_temp: Optional[float] = None
        if self.config.entities.outdoor_temp_sensor and self.config.entities.outdoor_temp_sensor in states_map:
            outdoor_temp = _safe_float(states_map[self.config.entities.outdoor_temp_sensor].get("state"))
        if outdoor_temp is None and self.config.entities.weather_entity and self.config.entities.weather_entity in states_map:
            outdoor_temp = _safe_float(
                (states_map[self.config.entities.weather_entity].get("attributes") or {}).get("temperature")
            )

        prev_weighted = self._latest_snapshot.weighted_temp if self._latest_snapshot else None
        sched_name, target_temp, sched_weights, new_override, sched_phase, sched_detail = resolve_schedule_with_ramps(
            now_local,
            self.config.schedules,
            self.config.override,
            current_temp=prev_weighted,
            outdoor_temp=outdoor_temp,
            params=self.config.params,
        )
        coast_floor = resolve_coast_floor_temp(
            now_local,
            self.config.schedules,
            self.config.override,
        )
        if new_override.active != self.config.override.active:
            self.config.override = new_override
            self.db.save_config(self.config)

        boiler, climate_attrs = self._parse_boiler_status(states_map, now_utc=now_utc)
        if self._was_gateway_offline and not boiler.gateway_offline:
            self.guard.reset_command_cooldown()
        self._was_gateway_offline = boiler.gateway_offline

        # Sync Apple Calendar ICS every 30 min when enabled
        wcal = self.config.work_calendar
        if wcal.enabled and (wcal.ics_url.strip() or self.config.ha.connection_mode == "demo"):
            if self._last_calendar_sync is None or (now_utc - self._last_calendar_sync) >= timedelta(minutes=30):
                await self._sync_work_calendar_internal(now_utc)

        weighted_temp, slope_c_per_h, rooms = self.fusion.compute(
            now_utc,
            states_map,
            self.config.entities.rooms,
            sched_weights,
            self.config.params,
            boiler_burning=boiler.burning,
            flow_temp=boiler.flow_temp,
            outdoor_temp=outdoor_temp,
            heat_gain=self._rc_heat_gain,
            loss_u=self._rc_loss_u,
            dt_seconds=float(self.loop_interval_sec),
        )

        occ_entity = (wcal.home_occupancy_entity or "").strip()
        raw_home_occupied = parse_occupancy_state(states_map.get(occ_entity)) if occ_entity else None
        if raw_home_occupied is True:
            self._away_since = None
            home_occupied: Optional[bool] = True
        elif raw_home_occupied is False:
            if self._prev_home_occupied is True:
                if self._away_since is None:
                    self._away_since = now_utc
                if (now_utc - self._away_since) >= timedelta(minutes=10):
                    home_occupied = False
                else:
                    home_occupied = True
            else:
                home_occupied = False
        else:
            home_occupied = None

        if (
            wcal.enabled
            and home_occupied is True
            and self._prev_home_occupied is False
            and self._prev_commute_state == "eco_active"
            and (weighted_temp is None or weighted_temp < target_temp - 0.25)
        ):
            self._arrival_boost_until = now_utc + timedelta(minutes=wcal.arrival_boost_minutes)
            self._coming_home_until = None
            self.guard._in_deadband_hold = False
            self.guard.reset_command_cooldown()
        if home_occupied is not None:
            self._prev_home_occupied = home_occupied

        eff_target_temp, eff_sched_phase, eff_sched_detail, commute_status = evaluate_commute_eco(
            now_utc=now_utc,
            base_target=target_temp,
            base_phase=sched_phase,
            base_detail=sched_detail,
            current_temp=weighted_temp,
            outdoor_temp=outdoor_temp,
            params=self.config.params,
            cfg=wcal,
            shifts=self._cached_shifts,
            home_occupied=home_occupied,
            coming_home_until=self._coming_home_until,
            arrival_boost_until=self._arrival_boost_until,
            last_sync_at=self._last_calendar_sync.astimezone(BEIJING_TZ).isoformat() if self._last_calendar_sync else None,
            sync_error=self._calendar_sync_error,
            override_active=self.config.override.active,
        )
        self._prev_commute_state = commute_status.state
        if not commute_status.arrival_boost_active and self._arrival_boost_until is not None:
            if weighted_temp is not None and weighted_temp >= target_temp - 0.12:
                self._arrival_boost_until = None
            elif now_utc >= self._arrival_boost_until:
                self._arrival_boost_until = None
        if self._coming_home_until is not None and (
            now_utc >= self._coming_home_until
            or (weighted_temp is not None and weighted_temp >= target_temp - 0.12)
        ):
            self._coming_home_until = None

        target_temp = eff_target_temp
        sched_phase = eff_sched_phase
        sched_detail = eff_sched_detail

        self.guard.update_dhw_state(
            now_utc,
            boiler.dhw_active,
            min_duration_sec=float(self.config.params.dhw_recovery_min_duration_min) * 60.0,
            session_gap_sec=float(self.config.params.dhw_recovery_session_gap_min) * 60.0,
            recovery_window_sec=float(self.config.params.dhw_recovery_window_min) * 60.0,
        )
        post_dhw_recovery = self.guard.is_post_dhw_recovery(now_utc)

        breakdown, command_spec = self.controller.compute(
            weighted_temp=weighted_temp,
            target_temp=target_temp,
            indoor_slope_c_per_h=slope_c_per_h,
            outdoor_temp=outdoor_temp,
            forecast_temp_2h=self._cached_forecast_2h,
            params=self.config.params,
            entities=self.config.entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=float(self.loop_interval_sec),
            allow_integral=(not self.guard.in_deadband_hold) and (not boiler.dhw_active) and (not post_dhw_recovery),
            schedule_phase=sched_phase,
            post_dhw_recovery=post_dhw_recovery,
        )
        if commute_status.arrival_boost_active and breakdown.active_driver_mode == "flow_temp":
            boosted_flow = min(
                float(self.config.params.max_flow_temp),
                breakdown.desired_flow_temp + float(wcal.arrival_boost_delta_c),
            )
            step = float((climate_attrs or {}).get("target_temp_step", 0.5) or 0.5)
            max_hw = float((climate_attrs or {}).get("max_temp", self.config.params.max_flow_temp))
            clamped_flow = round(round(min(max_hw, boosted_flow) / step) * step, 1)
            breakdown.desired_flow_temp = round(boosted_flow, 1)
            breakdown.recommended_command_value = clamped_flow
            if command_spec.get("entity_id"):
                self.guard._set_flow_payload(command_spec, clamped_flow)

        guard_status, should_send, final_cmd = self.guard.evaluate(
            now=now_utc,
            weighted_temp=weighted_temp,
            target_temp=target_temp,
            boiler_burning=boiler.burning,
            flow_temp=boiler.flow_temp,
            breakdown=breakdown,
            command_spec=command_spec,
            params=self.config.params,
            schedule_phase=sched_phase,
            boiler_min_flow_temp=_safe_float((climate_attrs or {}).get("min_temp")),
            coast_floor_temp=coast_floor,
            dhw_active=boiler.dhw_active,
            current_gateway_target=(
                boiler.flow_setpoint
                if breakdown.active_driver_mode == "flow_temp"
                else boiler.climate_target_temp
            ),
            boiler_in_s08=boiler.s08_lockout,
            boiler_burn_status_code=boiler.burn_status_code,
            arrival_boost_active=commute_status.arrival_boost_active or commute_status.coming_home_active,
            return_temp=boiler.return_temp,
        )
        if boiler.gateway_offline:
            should_send = False
            guard_status.command_throttled = True
            guard_status.reason = "威能云端已断线或主控实体不可用，已暂缓下发等待重连"

        # Execute only in active mode; in shadow mode record simulated recommendation when unthrottled
        if should_send and final_cmd.get("entity_id"):
            val = float(final_cmd["value"])
            if self.config.ha.control_mode == "active":
                try:
                    await self.ha_client.call_service(
                        final_cmd["domain"], final_cmd["service"], final_cmd["payload"]
                    )
                    self.guard.mark_command_sent(now_utc, val)
                    self._last_applied_output = val
                    self._last_applied_at = now_utc.isoformat()
                    self.db.insert_action(
                        ts=now_utc.isoformat(),
                        mode="active",
                        driver_mode=breakdown.active_driver_mode,
                        entity_id=final_cmd["entity_id"],
                        service=f"{final_cmd['domain']}.{final_cmd['service']}",
                        payload=final_cmd["payload"],
                        applied=True,
                        reason=guard_status.reason,
                    )
                except Exception as exc:
                    conn_ok = False
                    conn_msg = f"下发 HA 指令失败: {exc}"
                    self.db.insert_action(
                        ts=now_utc.isoformat(),
                        mode="active",
                        driver_mode=breakdown.active_driver_mode,
                        entity_id=final_cmd["entity_id"],
                        service=f"{final_cmd['domain']}.{final_cmd['service']}",
                        payload=final_cmd["payload"],
                        applied=False,
                        reason=f"指令下发失败: {exc}",
                    )
            else:
                # Shadow mode: record virtual recommendation without touching real boiler
                self.guard.mark_command_sent(now_utc, val)
                self.db.insert_action(
                    ts=now_utc.isoformat(),
                    mode="shadow",
                    driver_mode=breakdown.active_driver_mode,
                    entity_id=final_cmd["entity_id"],
                    service=f"{final_cmd['domain']}.{final_cmd['service']}",
                    payload=final_cmd["payload"],
                    applied=False,
                    reason=f"[观察模式未下发] {guard_status.reason}",
                )

        # Persist telemetry every 5 minutes (or on forced startup check)
        if force_telemetry or self._last_telemetry_persist is None or (
            now_utc - self._last_telemetry_persist
        ) >= timedelta(minutes=5):
            quality_flags: List[str] = []
            if any(r.simulated for r in rooms):
                quality_flags.append("simulated")
            if any(r.open_window for r in rooms):
                quality_flags.append("open_window")
            if any(r.spike_rejected for r in rooms):
                quality_flags.append("spike")
            if boiler.gateway_offline:
                quality_flags.append("gateway_offline")
            data_quality = ",".join(quality_flags) if quality_flags else "clean"
            self.db.insert_telemetry(
                ts=now_utc.isoformat(),
                outdoor_temp=outdoor_temp,
                forecast_temp_2h=self._cached_forecast_2h,
                weighted_temp=weighted_temp,
                target_temp=target_temp,
                indoor_slope_c_per_h=slope_c_per_h,
                flow_temp=boiler.flow_temp,
                return_temp=boiler.return_temp,
                boiler_burning=boiler.burning,
                active_driver_mode=breakdown.active_driver_mode,
                recommended_output=breakdown.recommended_command_value,
                applied_output=self._last_applied_output,
                control_mode=self.config.ha.control_mode,
                room_temps={r.id: r.temperature for r in rooms},
                guard_reason=guard_status.reason,
                data_quality=data_quality,
                gas_today_kwh=boiler.gas_today_kwh,
            )
            self._last_telemetry_persist = now_utc

        # Daily automatic self-learning review & 90-day DB retention pruning
        if self._last_learning_run is None:
            self._last_learning_run = now_utc
        elif (now_utc - self._last_learning_run) >= timedelta(hours=24):
            snap_learn = self.run_learning(apply_changes=self.config.params.auto_apply_learning)
            self._rc_heat_gain = snap_learn.estimated_heat_gain
            self._rc_loss_u = snap_learn.estimated_loss_u
            self._last_learning_run = now_utc

        if self._last_prune_at is None or (now_utc - self._last_prune_at) >= timedelta(hours=24):
            self.db.prune_old_records(self.config.params.retention_days)
            self._last_prune_at = now_utc

        simulated_rooms = [r for r in rooms if r.simulated]
        sensor_fallback_active = bool(simulated_rooms)
        sensor_fallback_message = ""
        if simulated_rooms:
            names = "、".join(r.name for r in simulated_rooms)
            if len(simulated_rooms) == len(rooms):
                sensor_fallback_message = (
                    f"全部房间传感器掉线（{names}），已启用基于近期曲线与锅炉热力学的虚拟室温推演"
                )
            else:
                sensor_fallback_message = (
                    f"部分传感器掉线（{names}），已自动按近期温差曲线模拟室温并提醒检查电池/连接"
                )

        await self._process_notifications(now_utc, rooms, guard_status, boiler, commute_status.calendar_warning)

        billing_summary = build_gas_billing_summary(
            self.config.gas_billing,
            boiler,
            now_utc.astimezone(BEIJING_TZ),
        )

        snapshot = ControlSnapshot(
            timestamp=now_utc.isoformat(),
            connection_mode=self.config.ha.connection_mode,
            connection_ok=conn_ok,
            connection_message=conn_msg,
            control_mode=self.config.ha.control_mode,
            supervisor_detected=is_supervisor_env(),
            active_schedule_name=sched_name,
            schedule_phase=sched_phase,
            schedule_phase_detail=sched_detail,
            manual_override=self.config.override,
            weighted_temp=weighted_temp,
            target_temp=target_temp,
            indoor_slope_c_per_h=slope_c_per_h,
            outdoor_temp=outdoor_temp,
            forecast_temp_2h=self._cached_forecast_2h,
            rooms=rooms,
            boiler=boiler,
            controller=breakdown,
            guard=guard_status,
            last_applied_output=self._last_applied_output,
            last_applied_at=self._last_applied_at,
            sensor_fallback_active=sensor_fallback_active,
            sensor_fallback_message=sensor_fallback_message,
            commute_status=commute_status,
            gas_billing_summary=billing_summary,
            thermal_model={
                "heat_gain": round(self._rc_heat_gain, 5),
                "loss_u": round(self._rc_loss_u, 5),
            },
        )
        self._latest_snapshot = snapshot

        # Broadcast to WebSocket subscribers
        if self._ws_subscribers:
            payload = snapshot.model_dump()
            for cb in list(self._ws_subscribers):
                try:
                    await cb(payload)
                except Exception:
                    pass

        return snapshot

    def get_latest_snapshot(self) -> Optional[ControlSnapshot]:
        return self._latest_snapshot

    async def _send_rate_limited_alert(
        self,
        key: str,
        title: str,
        message: str,
        now_utc: datetime,
        cooldown_minutes: int = 120,
    ) -> None:
        if not self.config.ha.notify_enabled or not self.config.ha.notify_service:
            return
        last_sent = self._notified_at.get(key)
        if last_sent is not None and (now_utc - last_sent) < timedelta(minutes=cooldown_minutes):
            return
        try:
            await self.ha_client.send_notification(self.config.ha.notify_service, title, message)
            self._notified_at[key] = now_utc
        except Exception as exc:
            logger.warning("Failed to send HA notification (%s): %s", key, exc)

    async def _process_notifications(
        self,
        now_utc: datetime,
        rooms: List[Any],
        guard_status: Any,
        boiler: BoilerStatus,
        calendar_warning: Optional[str] = None,
    ) -> None:
        if calendar_warning:
            await self._send_rate_limited_alert(
                "calendar_warning",
                "威能智能供暖：排班日历订阅提醒",
                calendar_warning,
                now_utc,
                cooldown_minutes=1440,
            )
        current_offline = {r.name for r in rooms if r.simulated}
        newly_offline = sorted(current_offline - self._previously_offline_rooms)
        recovered = sorted(self._previously_offline_rooms - current_offline)
        self._previously_offline_rooms = current_offline

        if newly_offline:
            await self._send_rate_limited_alert(
                "sensor_offline",
                "威能智能供暖：传感器掉线（已启用曲线模拟）",
                f"{'、'.join(newly_offline)} 温湿度计已离线，系统已按近期曲线自动模拟室温维持供暖，请有空检查电池或网关连接。",
                now_utc,
            )
        if recovered:
            await self._send_rate_limited_alert(
                "sensor_recovered",
                "威能智能供暖：传感器已恢复在线",
                f"{'、'.join(recovered)} 温湿度计已恢复数据上报，系统已自动切回真实传感器测温。",
                now_utc,
            )
        if guard_status.trv_choking_alert and guard_status.trv_alert_message:
            await self._send_rate_limited_alert(
                "trv_choking",
                "威能智能供暖：暖气片水路预警",
                guard_status.trv_alert_message,
                now_utc,
            )
        if boiler.gateway_offline:
            await self._send_rate_limited_alert(
                "gateway_cloud_offline",
                "威能智能供暖：威能云端断线（已暂缓下发）",
                "检测到威能网关云端离线或主控实体不可用，系统已自动暂缓水温下发并隔离该时段数据，重连后将自动恢复同步。",
                now_utc,
                cooldown_minutes=60,
            )
        if boiler.need_refill_water:
            press_hint = f"（当前水压 {boiler.pressure_bar:.2f} bar）" if boiler.pressure_bar is not None else ""
            await self._send_rate_limited_alert(
                "boiler_refill",
                "威能智能供暖：锅炉缺水/水压预警",
                f"检测到威能锅炉需要补水或系统水压偏低{press_hint}，请及时检查补水阀以免锅炉停机保护。",
                now_utc,
                cooldown_minutes=120,
            )
        if boiler.boiler_faults:
            await self._send_rate_limited_alert(
                "boiler_fault",
                "威能智能供暖：锅炉硬件故障报警",
                f"威能网关上报锅炉故障代码：{'、'.join(boiler.boiler_faults)}，请尽快检查锅炉面板。",
                now_utc,
                cooldown_minutes=60,
            )
        if boiler.gateway_faults:
            await self._send_rate_limited_alert(
                "gateway_fault",
                "威能智能供暖：网关通信故障报警",
                f"威能 familyCONNECT 网关上报故障代码：{'、'.join(boiler.gateway_faults)}，请检查网关状态。",
                now_utc,
                cooldown_minutes=60,
            )
        if boiler.ebus_ok is False:
            await self._send_rate_limited_alert(
                "ebus_offline",
                "威能智能供暖：eBUS 总线通信中断",
                "威能网关与锅炉 eBUS 通信状态异常（断开），下发水温可能失效，请检查网关接线或供电。",
                now_utc,
                cooldown_minutes=60,
            )
        for r in rooms:
            if r.battery_pct is not None and r.battery_pct <= 15.0:
                await self._send_rate_limited_alert(
                    f"low_battery_{r.id}",
                    "威能智能供暖：传感器低电量提醒",
                    f"{r.name} 温湿度计电量仅剩 {r.battery_pct:.0f}%，建议尽快更换电池以防掉线。",
                    now_utc,
                    cooldown_minutes=720,
                )

    async def list_notify_services(self) -> List[str]:
        return await self.ha_client.list_notify_services()

    async def send_test_notification(self) -> Dict[str, Any]:
        if not self.config.ha.notify_service:
            return {"ok": False, "message": "请先选择或填写 Home Assistant 通知服务（如 notify.mobile_app_...）"}
        try:
            await self.ha_client.send_notification(
                self.config.ha.notify_service,
                "威能智能供暖 · 通知测试",
                "通知链路测试成功！当房间传感器掉线启用曲线模拟、恢复在线或检测到水路异常时，你会在此收到提醒。",
            )
            return {"ok": True, "message": f"已向 {self.config.ha.notify_service} 发送测试通知"}
        except Exception as exc:
            return {"ok": False, "message": f"发送失败: {exc}"}

    async def test_ha_connection(self, candidate: Optional[HAConfig] = None) -> Dict[str, Any]:
        if candidate is not None:
            temp_client = HAClient(candidate)
            return await temp_client.test_connection()
        return await self.ha_client.test_connection()

    async def scan_ha_entities(self) -> DiscoveredEntities:
        states = await self.ha_client.get_states()
        return scan_entities(states)

    async def update_ha_config(self, ha_cfg: HAConfig) -> AppConfig:
        prev_mode = self.config.ha.connection_mode
        prev_control_mode = self.config.ha.control_mode
        self.config.ha = ha_cfg
        self.ha_client.update_config(ha_cfg)
        if prev_mode != "ha" and ha_cfg.connection_mode == "ha":
            self.db.clear_demo_data()
        if prev_control_mode != "active" and ha_cfg.control_mode == "active":
            self.guard.reset_command_cooldown()
        self.db.save_config(self.config)
        self._last_forecast_fetch = None
        await self.step_once(force_telemetry=False)
        return self.config

    async def update_entities(self, entities: EntityBinding) -> AppConfig:
        self.config.entities = entities
        enabled_rooms = [r for r in entities.rooms if r.enabled]
        if enabled_rooms:
            enabled_ids = {r.id for r in enabled_rooms}
            total_w = sum(max(0.0, r.default_weight) for r in enabled_rooms)
            for blk in self.config.schedules:
                if not any(k in enabled_ids for k in blk.room_weights.keys()):
                    blk.room_weights = {
                        r.id: round((r.default_weight / total_w) if total_w > 0 else (1.0 / len(enabled_rooms)), 2)
                        for r in enabled_rooms
                    }
        self.db.save_config(self.config)
        self._weekly_forecast_cache = None
        await self.step_once(force_telemetry=False)
        return self.config

    async def update_schedules(self, schedules: List[ScheduleBlock]) -> AppConfig:
        self.config.schedules = schedules
        self.db.save_config(self.config)
        self._weekly_forecast_cache = None
        await self.step_once(force_telemetry=False)
        return self.config

    async def get_weekly_forecast(self, force: bool = False) -> WeatherForecastResponse:
        """7-day forecast with degree-day heating gas estimate learned from real daily usage."""
        now_utc = datetime.now(timezone.utc)
        if (
            not force
            and self._weekly_forecast_cache is not None
            and self._weekly_forecast_at is not None
            and (now_utc - self._weekly_forecast_at) < timedelta(minutes=30)
        ):
            return self._weekly_forecast_cache

        entity = self.config.entities.weather_entity
        updated_at = now_utc.isoformat()
        if not entity:
            return WeatherForecastResponse(
                available=False,
                message="未绑定天气预报实体，请在「连接与实体向导」中选择",
                updated_at=updated_at,
            )
        try:
            raw, source = await self.ha_client.get_forecast_list(entity)
            if not raw or not source:
                return WeatherForecastResponse(
                    available=False,
                    message=f"天气实体 {entity} 未返回预报数据",
                    weather_entity=entity,
                    updated_at=updated_at,
                )

            now_bj = now_utc.astimezone(BEIJING_TZ)
            today_iso = now_bj.strftime("%Y-%m-%d")
            days_raw = aggregate_forecast_to_days(raw, source, now_bj.date(), max_days=7)

            factor = max(0.0, float(self.config.params.gas_calibration_factor or 1.0))
            ledger = self._gas_ledger or {}
            daily_raw: Dict[str, float] = dict(ledger.get("daily_raw") or {})
            started: Dict[str, str] = dict(ledger.get("day_started_at") or {})
            daily_gas_m3 = {
                d: float(v) * factor / 10.0
                for d, v in daily_raw.items()
                if d != today_iso and self._is_full_beijing_day(started.get(d))
            }
            climate = self.db.query_daily_climate(days=15)
            k, basis = fit_gas_coefficient(daily_gas_m3, climate, exclude_day=today_iso)

            days: List[WeatherForecastDay] = []
            for row in days_raw:
                target_avg = schedule_daily_mean_target(self.config.schedules, int(row["weekday"]))
                is_today = row["date"] == today_iso
                actual = None
                if is_today and today_iso in daily_raw:
                    actual = round(float(daily_raw[today_iso]) * factor / 10.0, 2)
                days.append(
                    WeatherForecastDay(
                        **row,
                        target_avg=target_avg,
                        est_gas_m3=estimate_day_gas(k, target_avg, row.get("temp_mean")),
                        is_today=is_today,
                        actual_gas_m3=actual,
                    )
                )

            ests = [d.est_gas_m3 for d in days if d.est_gas_m3 is not None]
            resp = WeatherForecastResponse(
                available=bool(days),
                message=None if days else "预报数据为空",
                source=source,
                weather_entity=entity,
                days=days,
                gas_k_m3_per_cday=k,
                gas_basis_days=basis,
                week_total_m3=round(sum(ests), 1) if (k is not None and ests) else None,
                updated_at=updated_at,
            )
            self._weekly_forecast_cache = resp
            self._weekly_forecast_at = now_utc
            return resp
        except Exception as exc:
            logger.warning("Weekly forecast failed: %s", exc)
            return WeatherForecastResponse(
                available=False,
                message=f"获取天气预报失败: {exc}",
                weather_entity=entity,
                updated_at=updated_at,
            )

    async def update_params(self, params: ControllerParams) -> AppConfig:
        self.config.params = params
        self.db.save_config(self.config)
        self.db.save_params_updated_at(datetime.now(timezone.utc).isoformat())
        self._weekly_forecast_cache = None
        await self.step_once(force_telemetry=False)
        return self.config

    async def set_override(self, active: bool, target_temp: float, duration_minutes: int, reason: str) -> AppConfig:
        if not active:
            self.config.override = ManualOverride(active=False)
        else:
            exp = (datetime.now(timezone.utc) + timedelta(minutes=duration_minutes)).isoformat()
            self.config.override = ManualOverride(
                active=True,
                target_temp=target_temp,
                expires_at=exp,
                reason=reason,
            )
        self.db.save_config(self.config)
        self.guard.reset_command_cooldown()
        await self.step_once(force_telemetry=False)
        return self.config

    async def control_dhw(
        self,
        operation_mode: Optional[str] = None,
        temperature: Optional[float] = None,
    ) -> ControlSnapshot:
        """Manually switch DHW on/off or adjust DHW target temperature via water_heater.*."""
        wh_eid = self.config.entities.water_heater_entity
        d_min = 35.0
        d_max = 65.0
        if self._latest_snapshot is not None:
            wh_eid = wh_eid or self._latest_snapshot.boiler.water_heater_entity
            d_min = self._latest_snapshot.boiler.dhw_min_temp
            d_max = self._latest_snapshot.boiler.dhw_max_temp
        if not wh_eid:
            states = await self.ha_client.get_states()
            wh_cands = sorted(
                (s["entity_id"] for s in states if str(s.get("entity_id", "")).startswith("water_heater.")),
                key=lambda e: (0 if "vaillant" in e.lower() else 1, e),
            )
            if wh_cands:
                wh_eid = wh_cands[0]
        if not wh_eid:
            raise ValueError("未发现威能生活热水控制实体（water_heater.*）")

        now_iso = datetime.now(timezone.utc).isoformat()
        if operation_mode is not None:
            payload = {"entity_id": wh_eid, "operation_mode": operation_mode}
            await self.ha_client.call_service("water_heater", "set_operation_mode", payload)
            self.db.insert_action(
                ts=now_iso,
                mode=self.config.ha.control_mode,
                driver_mode="dhw",
                entity_id=wh_eid,
                service="water_heater.set_operation_mode",
                payload=payload,
                applied=True,
                reason=f"手动切换生活热水状态为 {operation_mode}",
            )
        if temperature is not None:
            clamped = round(max(d_min, min(d_max, float(temperature))) * 2.0) / 2.0
            payload = {"entity_id": wh_eid, "temperature": clamped}
            await self.ha_client.call_service("water_heater", "set_temperature", payload)
            self.db.insert_action(
                ts=now_iso,
                mode=self.config.ha.control_mode,
                driver_mode="dhw",
                entity_id=wh_eid,
                service="water_heater.set_temperature",
                payload=payload,
                applied=True,
                reason=f"手动设置生活热水目标温度 {clamped:.1f}°C",
            )
        return await self.step_once(force_telemetry=False)

    def run_learning(self, apply_changes: Optional[bool] = None) -> LearningSnapshot:
        effective_apply = (
            self.config.params.auto_apply_learning if apply_changes is None else bool(apply_changes)
        )
        since_ts = self.db.load_params_updated_at()
        snap, updated_params = self.learner.run_review(
            self.config.params, hours=24, apply_changes=effective_apply, since_ts=since_ts
        )
        self._rc_heat_gain = snap.estimated_heat_gain
        self._rc_loss_u = snap.estimated_loss_u
        if effective_apply:
            self.config.params = updated_params
            self.db.save_config(self.config)
            if snap.status == "applied":
                self.db.save_params_updated_at(datetime.now(timezone.utc).isoformat())
        return snap

    def apply_learning(self, snapshot_id: int) -> Optional[ControllerParams]:
        snap = self.db.get_learning_snapshot(snapshot_id)
        if snap is None:
            return None
        updated = self.learner.apply_param_dict(self.config.params, snap.new_params)
        self.config.params = updated
        self.db.save_config(self.config)
        self.db.save_params_updated_at(datetime.now(timezone.utc).isoformat())
        self.db.update_learning_status(snapshot_id, applied=True, status="applied")
        return updated

    def dismiss_learning(self, snapshot_id: int) -> bool:
        snap = self.db.get_learning_snapshot(snapshot_id)
        if snap is None:
            return False
        self.db.update_learning_status(snapshot_id, applied=False, status="dismissed")
        return True

    def rollback_learning(self, snapshot_id: int) -> Optional[ControllerParams]:
        snap = self.db.get_learning_snapshot(snapshot_id)
        if snap is None:
            return None
        restored = self.learner.apply_param_dict(self.config.params, snap.old_params)
        self.config.params = restored
        self.db.save_config(self.config)
        self.db.save_params_updated_at(datetime.now(timezone.utc).isoformat())
        self.db.update_learning_status(snapshot_id, applied=False, status="rolled_back")
        return restored

    async def _sync_work_calendar_internal(self, now_utc: datetime) -> None:
        wcal = self.config.work_calendar
        try:
            text = await fetch_ics_text(
                wcal.ics_url,
                demo_mode=(self.config.ha.connection_mode == "demo"),
            )
            self._cached_shifts = parse_ics_shifts(
                text,
                wcal.work_keywords,
                now_utc,
                commute_minutes=wcal.commute_minutes,
                leave_early_minutes=wcal.leave_early_minutes,
            )
            self._calendar_sync_error = None
        except Exception as exc:
            self._calendar_sync_error = str(exc)
        self._last_calendar_sync = now_utc

    async def update_work_calendar(self, work_calendar: WorkCalendarConfig) -> AppConfig:
        self.config.work_calendar = work_calendar
        self.db.save_config(self.config)
        self._last_calendar_sync = None
        if work_calendar.enabled and (work_calendar.ics_url.strip() or self.config.ha.connection_mode == "demo"):
            await self._sync_work_calendar_internal(datetime.now(timezone.utc))
        else:
            self._cached_shifts = []
            self._calendar_sync_error = None
        await self.step_once(force_telemetry=False)
        return self.config

    async def sync_work_calendar(self) -> ControlSnapshot:
        await self._sync_work_calendar_internal(datetime.now(timezone.utc))
        return await self.step_once(force_telemetry=False)

    async def trigger_coming_home(self) -> ControlSnapshot:
        now_utc = datetime.now(timezone.utc)
        mins = max(15, int(self.config.work_calendar.arrival_boost_minutes))
        self._coming_home_until = now_utc + timedelta(minutes=mins)
        self._arrival_boost_until = now_utc + timedelta(minutes=mins)
        self.guard._in_deadband_hold = False
        self.guard.reset_command_cooldown()
        return await self.step_once(force_telemetry=False)

    async def cancel_arrival_boost(self) -> ControlSnapshot:
        self._arrival_boost_until = None
        self._coming_home_until = None
        self.guard.reset_command_cooldown()
        return await self.step_once(force_telemetry=False)

    async def update_gas_billing(self, gas_billing: GasBillingConfig) -> AppConfig:
        boiler = self._latest_snapshot.boiler if self._latest_snapshot else BoilerStatus()
        anchored = anchor_gas_billing_config(
            gas_billing,
            self.config.gas_billing,
            boiler,
            datetime.now(timezone.utc).astimezone(BEIJING_TZ),
        )
        self.config.gas_billing = anchored
        self.db.save_config(self.config)
        await self.step_once(force_telemetry=False)
        return self.config

    def get_hydronic_balance(self, hours: int = 72) -> HydronicBalanceReport:
        rows = self.db.query_telemetry(hours=max(6, min(168, hours)))
        return analyze_hydronic_balance(rows, self.config.entities.rooms, self.config.schedules)
