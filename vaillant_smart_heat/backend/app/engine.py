"""Main background heating orchestration engine for Vaillant SmartHeat."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple

from .billing import anchor_gas_billing_config, build_gas_billing_summary
from .boiler_parser import parse_boiler_status
from .controller import DualLoopController
from .database import BEIJING_TZ, Database
from .discovery import _miot_device_key, scan_entities
from .fusion import (
    SensorFusion,
    is_approaching_preheat,
    is_night_schedule_block,
    resolve_coast_floor_temp,
    resolve_next_bedtime_coast_start,
    resolve_schedule_with_ramps,
)
from .gas_ledger import BeijingGasLedgerService, _safe_float
from .guard import AntiShortCycleGuard, is_sensor_lag_guard_active
from .ha_client import HAClient, is_supervisor_env
from .hydronic import analyze_hydronic_balance
from .learner import SelfLearningEngine
from .models import (
    AppConfig,
    BetaBoosterConfig,
    BetaBoosterStatus,
    BoilerStatus,
    ControlSnapshot,
    ControllerParams,
    DiscoveredEntities,
    EntityBinding,
    GasBillingConfig,
    HAConfig,
    HydronicBalanceReport,
    LearningSnapshot,
    ManualOverride,
    ReliabilityConfig,
    ScheduleBlock,
    ShiftEvent,
    WeatherForecastDay,
    WeatherForecastResponse,
    WorkCalendarConfig,
)
from .notifier import AlertNotifier
from .radiator_fan import (
    RadiatorFanController,
    build_fan_service_call,
    is_in_quiet_hours,
    parse_fan_actual_state,
    snap_fan_speed,
)
from .reliability import (
    CommandReconciler,
    HeartbeatManager,
    IntegrationWatchdog,
    build_ha_watchdog_blueprint_yaml,
)
from .weather import (
    aggregate_forecast_to_days,
    estimate_day_gas,
    fit_gas_coefficient,
    schedule_daily_mean_target,
)
from .work_calendar import (
    evaluate_commute_eco,
    fetch_ics_text,
    find_active_shift,
    has_early_departure_shift,
    parse_ics_shifts,
    parse_iso_utc,
    parse_occupancy_state,
)

logger = logging.getLogger("smartheat.engine")


def _resolve_local_time(now_utc: datetime) -> datetime:
    """Resolve local timezone safely, falling back to Beijing CST if container defaults to UTC."""
    local_dt = now_utc.astimezone()
    tz_env = os.environ.get("TZ", "").strip().upper()
    if local_dt.utcoffset() == timedelta(0) and tz_env not in ("UTC", "GMT", "ETC/UTC"):
        return now_utc.astimezone(BEIJING_TZ)
    return local_dt


class HeatingEngine:
    """Coordinates HA sensing/WS events, sensor fusion, dual-loop control, guard, and learning."""

    def __init__(self, db: Database, loop_interval_sec: int = 30) -> None:
        self.db = db
        self.loop_interval_sec = loop_interval_sec
        self.config: AppConfig = self.db.load_config()
        if self.config.ha.connection_mode == "demo":
            self.db.seed_demo_data_if_empty()

        self.ha_client = HAClient(self.config.ha)
        self.ha_client.on_state_change = self._on_ha_entity_state_changed
        self.gas_ledger = BeijingGasLedgerService(self.db)
        self.notifier = AlertNotifier(self.ha_client)
        self.fusion = SensorFusion()
        self.fusion.seed_room_history(self.db.query_telemetry(hours=24))
        self.controller = DualLoopController()
        self.guard = AntiShortCycleGuard()
        self.learner = SelfLearningEngine(self.db)
        self.watchdog = IntegrationWatchdog()
        self.reconciler = CommandReconciler()
        self.heartbeat = HeartbeatManager()
        self.fan_controller = RadiatorFanController()
        self._last_valid_outdoor_temp: Optional[float] = None
        self._last_valid_outdoor_at: Optional[datetime] = None
        self._sensor_cohort_frozen: bool = False

        self.db.prune_old_records(self.config.params.retention_days)
        latest_learn = self.db.query_learning_history(limit=1)
        self._rc_heat_gain = latest_learn[0].estimated_heat_gain if latest_learn else 0.042
        self._rc_loss_u = latest_learn[0].estimated_loss_u if latest_learn else 0.028

        self._latest_snapshot: Optional[ControlSnapshot] = None
        self._last_applied_output: Optional[float] = None
        self._last_applied_at: Optional[str] = None
        self._last_telemetry_persist: Optional[datetime] = None
        self._last_step_utc: Optional[datetime] = None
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
        self._aux_entities_enriched: bool = False
        self._weekly_forecast_cache: Optional[WeatherForecastResponse] = None
        self._weekly_forecast_at: Optional[datetime] = None
        self._cached_shifts: List[ShiftEvent] = []
        self._last_calendar_sync: Optional[datetime] = None
        self._calendar_sync_error: Optional[str] = None
        self._prev_home_occupied: Optional[bool] = None
        self._away_since: Optional[datetime] = None
        self._shift_checked_key: Optional[str] = None
        self._shift_checked_result: Optional[str] = None
        self._shift_away_overridden_key: Optional[str] = None
        self._prev_primary_occupied: Optional[bool] = None
        self._prev_commute_state: str = "disabled"
        self._arrival_boost_until: Optional[datetime] = None
        self._coming_home_until: Optional[datetime] = None
        self._was_gateway_offline: bool = False

        self._step_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        self._debounce_handle: Optional[asyncio.TimerHandle] = None
        self._debounce_step_task: Optional[asyncio.Task] = None
        self._step_rerun_requested: bool = False
        self._fan_test_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._ws_subscribers: List[Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]] = []

        self._restore_runtime_state_if_valid(datetime.now(timezone.utc))
        self._restore_offline_caches()

    @property
    def _gas_ledger(self) -> Optional[Dict[str, Any]]:
        return self.gas_ledger.ch_ledger

    @_gas_ledger.setter
    def _gas_ledger(self, val: Optional[Dict[str, Any]]) -> None:
        self.gas_ledger.ch_ledger = val

    @property
    def _dhw_gas_ledger(self) -> Optional[Dict[str, Any]]:
        return self.gas_ledger.dhw_ledger

    @_dhw_gas_ledger.setter
    def _dhw_gas_ledger(self, val: Optional[Dict[str, Any]]) -> None:
        self.gas_ledger.dhw_ledger = val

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
        if self._debounce_handle is not None:
            self._debounce_handle.cancel()
            self._debounce_handle = None
        if self._debounce_step_task and not self._debounce_step_task.done():
            self._debounce_step_task.cancel()
            try:
                await self._debounce_step_task
            except asyncio.CancelledError:
                pass
        if self._fan_test_task and not self._fan_test_task.done():
            self._fan_test_task.cancel()
            try:
                await self._fan_test_task
            except asyncio.CancelledError:
                pass
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.ha_client.stop_ws_listener()
        try:
            self._persist_runtime_state(datetime.now(timezone.utc))
        except Exception:
            pass
        self.db.close()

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

    def _on_ha_entity_state_changed(
        self,
        entity_id: str,
        old_state: Optional[Dict[str, Any]],
        new_state: Dict[str, Any],
    ) -> None:
        """Schedule a 1.5s debounced evaluation when critical boiler/presence entities flip."""
        if self._stop_event.is_set():
            return
        eid_low = entity_id.lower()
        wcal = self.config.work_calendar
        occ_set = set(wcal.home_occupancy_entities or [])
        if wcal.presence_sensor_entity:
            occ_set.add(wcal.presence_sensor_entity.strip())
        if wcal.illuminance_sensor_entity:
            occ_set.add(wcal.illuminance_sensor_entity.strip())
        flow_sensor_eid = (self.config.entities.flow_temp_sensor or "").strip()
        # Do NOT watch beta_fan_eid here to avoid self-echo triggers while calling fan.turn_on/off.
        watched = (
            "domestic_hot_water_burning" in eid_low
            or eid_low.startswith("water_heater.")
            or "cloud_connection" in eid_low
            or entity_id == self.config.entities.climate_entity
            or (bool(flow_sensor_eid) and entity_id == flow_sensor_eid)
            or entity_id in occ_set
        )
        if not watched:
            return
        self._schedule_debounced_step(1.5)

    def _schedule_debounced_step(self, delay_sec: float = 1.5) -> None:
        """Non-cancelling single-flight debounce: never abort an in-flight step_once()/call_service()."""
        if self._stop_event.is_set():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._step_lock.locked() or (
            self._debounce_step_task is not None and not self._debounce_step_task.done()
        ):
            self._step_rerun_requested = True
            return
        if self._debounce_handle is not None:
            self._debounce_handle.cancel()
        self._debounce_handle = loop.call_later(delay_sec, self._launch_debounced_step)

    def _launch_debounced_step(self) -> None:
        self._debounce_handle = None
        if self._stop_event.is_set():
            return
        if self._step_lock.locked() or (
            self._debounce_step_task is not None and not self._debounce_step_task.done()
        ):
            self._step_rerun_requested = True
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._debounce_step_task = loop.create_task(self._debounced_step())

    async def _debounced_step(self) -> None:
        try:
            if not self._stop_event.is_set():
                await self.step_once(force_telemetry=False)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Debounced WS step failed: %s", exc)
        finally:
            if self._step_rerun_requested and not self._stop_event.is_set():
                self._step_rerun_requested = False
                self._schedule_debounced_step(1.5)

    def _restore_runtime_state_if_valid(self, now_utc: datetime) -> None:
        window_min = int(self.config.params.state_restore_window_minutes)
        if window_min <= 0:
            return
        saved = self.db.load_runtime_state()
        if not saved:
            return
        raw_saved_at = saved.get("saved_at")
        if not raw_saved_at:
            return
        try:
            saved_dt = datetime.fromisoformat(str(raw_saved_at).replace("Z", "+00:00"))
            if saved_dt.tzinfo is None:
                saved_dt = saved_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return
        age_sec = (now_utc - saved_dt).total_seconds()
        if age_sec < 0 or age_sec > float(window_min) * 60.0:
            return

        if saved.get("pid_integral") is not None:
            try:
                self.controller.restore_integral(float(saved["pid_integral"]))
            except (TypeError, ValueError):
                pass
        if isinstance(saved.get("guard"), dict):
            self.guard.restore_state(saved["guard"], now_utc)
        if saved.get("last_applied_output") is not None:
            try:
                self._last_applied_output = float(saved["last_applied_output"])
            except (TypeError, ValueError):
                self._last_applied_output = None
        if saved.get("last_applied_at"):
            self._last_applied_at = str(saved["last_applied_at"])
        if isinstance(saved.get("watchdog"), dict):
            self.watchdog.restore_state(saved["watchdog"], now_utc)

    def _restore_offline_caches(self) -> None:
        """Restore persisted shifts and weather snapshot so restarts during internet outage keep working."""
        shifts_cache = self.db.load_offline_cache("shifts")
        if isinstance(shifts_cache, dict):
            raw_shifts = shifts_cache.get("shifts") or []
            parsed: List[ShiftEvent] = []
            for item in raw_shifts:
                if isinstance(item, dict):
                    try:
                        parsed.append(ShiftEvent.model_validate(item))
                    except Exception:
                        continue
            if parsed:
                self._cached_shifts = parsed
            raw_sync = shifts_cache.get("synced_at")
            if raw_sync:
                try:
                    dt = datetime.fromisoformat(str(raw_sync).replace("Z", "+00:00"))
                    self._last_calendar_sync = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    pass

        weather_cache = self.db.load_offline_cache("weather")
        if isinstance(weather_cache, dict):
            if weather_cache.get("forecast_2h") is not None:
                try:
                    self._cached_forecast_2h = float(weather_cache["forecast_2h"])
                except (TypeError, ValueError):
                    pass
            if weather_cache.get("outdoor_temp") is not None:
                try:
                    self._last_valid_outdoor_temp = float(weather_cache["outdoor_temp"])
                    raw_ot = weather_cache.get("outdoor_at")
                    if raw_ot:
                        dt = datetime.fromisoformat(str(raw_ot).replace("Z", "+00:00"))
                        self._last_valid_outdoor_at = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    pass

    def _persist_runtime_state(self, now_utc: datetime) -> None:
        if int(self.config.params.state_restore_window_minutes) <= 0:
            return
        payload = {
            "saved_at": now_utc.isoformat(),
            "pid_integral": self.controller.export_integral(),
            "guard": self.guard.export_state(),
            "watchdog": self.watchdog.export_state(),
            "last_applied_output": self._last_applied_output,
            "last_applied_at": self._last_applied_at,
        }
        self.db.save_runtime_state(payload)

    def reset_runtime_state(self) -> None:
        """Clear runtime warm-restart checkpoint and reset integral/guard transient state."""
        self.controller.reset_integral()
        self.guard = AntiShortCycleGuard()
        self._last_applied_output = None
        self._last_applied_at = None
        self._last_telemetry_persist = None
        self._last_step_utc = None
        self.db.delete_runtime_state()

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
        self.gas_ledger.reset()

    @staticmethod
    def _is_full_beijing_day(started_iso: Optional[str]) -> bool:
        return BeijingGasLedgerService.is_full_beijing_day(started_iso)

    def _update_beijing_gas_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        factor: float,
    ) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
        return self.gas_ledger.update_ch_ledger(now_utc, raw_today, raw_yesterday, raw_monthly, factor)

    def _update_beijing_dhw_gas_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        return self.gas_ledger.update_dhw_ledger(now_utc, raw_today, raw_yesterday, raw_monthly)

    def _parse_boiler_status(
        self,
        states_map: Dict[str, Dict[str, Any]],
        now_utc: Optional[datetime] = None,
    ) -> Tuple[BoilerStatus, Optional[Dict[str, Any]]]:
        return parse_boiler_status(
            states_map=states_map,
            entities=self.config.entities,
            params=self.config.params,
            connection_mode=self.config.ha.connection_mode,
            gas_service=self.gas_ledger,
            now_utc=now_utc,
        )

    def _evaluate_multi_presence(
        self,
        now_utc: datetime,
        states_map: Dict[str, Dict[str, Any]],
        wcal: WorkCalendarConfig,
        active_shift: Optional[ShiftEvent] = None,
        override_active: bool = False,
    ) -> Tuple[Optional[bool], List[str], int, Dict[str, Any]]:
        """Fuse primary presence entities (OR) with shift-window audit & pet-safe light confirmation."""
        occ_entities = list(wcal.home_occupancy_entities or [])
        if not occ_entities and wcal.home_occupancy_entity:
            occ_entities = [wcal.home_occupancy_entity.strip()]

        occupied_entities: List[str] = []
        valid_states: List[bool] = []
        for eid in occ_entities:
            parsed = parse_occupancy_state(states_map.get(eid))
            if parsed is True:
                occupied_entities.append(eid)
                valid_states.append(True)
            elif parsed is False:
                valid_states.append(False)

        if occupied_entities:
            primary_occupied: Optional[bool] = True
        elif valid_states:
            primary_occupied = False
        else:
            primary_occupied = None

        shift_key = f"{active_shift.start_iso}|{active_shift.summary}" if (wcal.enabled and active_shift is not None) else None
        if shift_key is None or (self._shift_checked_key is not None and self._shift_checked_key != shift_key):
            self._shift_checked_key = None
            self._shift_checked_result = None
            self._shift_away_overridden_key = None

        if self._prev_primary_occupied is False and primary_occupied is True:
            self._shift_away_overridden_key = None
            if self._shift_checked_key == shift_key:
                self._shift_checked_result = "home"
        if primary_occupied is not None:
            self._prev_primary_occupied = primary_occupied

        raw_home_occupied: Optional[bool] = primary_occupied
        bypass_away_debounce = False
        departure_coasting = False
        pending_homekit_sync: Optional[str] = None

        pres_eid = (wcal.presence_sensor_entity or "").strip()
        lux_eid = (wcal.illuminance_sensor_entity or "").strip()
        has_aux_sensors = bool(pres_eid and lux_eid)
        pres_occ: Optional[bool] = parse_occupancy_state(states_map.get(pres_eid)) if pres_eid else None
        lux_val: Optional[float] = _safe_float((states_map.get(lux_eid) or {}).get("state")) if lux_eid else None
        lux_state = "disabled"
        lux_detail = ""

        shift_overridden = bool(shift_key is not None and self._shift_away_overridden_key == shift_key)

        if primary_occupied is False or shift_overridden:
            # Away / Eco state (either HomeKit is off or SmartHeat already confirmed missed departure for this shift)
            short_outing_bright = bool(
                primary_occupied is False
                and not shift_overridden
                and wcal.enabled
                and wcal.away_mode_scope == "any_away"
                and active_shift is None
                and wcal.any_away_require_dark
                and lux_val is not None
                and lux_val >= wcal.light_on_lux_threshold
            )
            if has_aux_sensors:
                if pres_occ is True and lux_val is not None:
                    if lux_val >= wcal.light_on_lux_threshold:
                        self._shift_away_overridden_key = None
                        if shift_key is not None and self._shift_checked_key == shift_key:
                            self._shift_checked_result = "home"
                        raw_home_occupied = True
                        lux_state = "confirmed_human"
                        lux_detail = (
                            f"客厅人在 + 光照 {lux_val:.0f} lux (≥{wcal.light_on_lux_threshold:.0f})，确认有人回家"
                        )
                        if (
                            primary_occupied is False
                            and wcal.sync_homekit_occupancy_switch
                            and self._prev_home_occupied is False
                        ):
                            pending_homekit_sync = "turn_on"
                    else:
                        lux_state = "pet_filtered"
                        lux_detail = (
                            f"客厅触发但光照偏暗 ({lux_val:.0f} lux < {wcal.light_on_lux_threshold:.0f})，"
                            "已过滤防宠物误判"
                        )
                        if shift_overridden:
                            raw_home_occupied = False
                            bypass_away_debounce = True
                elif short_outing_bright:
                    raw_home_occupied = True
                    lux_state = "short_outing_light_hold"
                    lux_detail = (
                        f"短时外出亮灯保持（客厅 {lux_val:.0f} lux ≥ {wcal.light_on_lux_threshold:.0f}），暂不切入离家节能"
                    )
                elif shift_overridden:
                    raw_home_occupied = False
                    bypass_away_debounce = True
                    lux_state = "shift_missed_away_synced"
                    lux_detail = "班表出门核验为离家，温和节能运行中"
                else:
                    lux_state = "sensor_idle"
                    lux_detail = (
                        f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                        if lux_val is not None
                        else "等待人在/光照传感器上报"
                    )
            elif short_outing_bright:
                raw_home_occupied = True
                lux_state = "short_outing_light_hold"
                lux_detail = (
                    f"短时外出亮灯保持（客厅 {lux_val:.0f} lux ≥ {wcal.light_on_lux_threshold:.0f}），暂不切入离家节能"
                )
            elif shift_overridden:
                raw_home_occupied = False
                bypass_away_debounce = True
                lux_state = "shift_missed_away_synced"
                lux_detail = "班表出门核验为离家，温和节能运行中"

        elif (
            wcal.enabled
            and active_shift is not None
            and not override_active
            and primary_occupied is True
        ):
            # Active shift departure window with HomeKit still showing home
            shift_start_dt = parse_iso_utc(active_shift.start_iso)
            shift_end_dt = parse_iso_utc(active_shift.end_iso)
            shift_depart_dt = (
                parse_iso_utc(active_shift.depart_home_iso)
                if active_shift.depart_home_iso
                else (shift_start_dt - timedelta(minutes=max(0, int(wcal.leave_early_minutes))))
            )
            check_before = max(0, int(wcal.shift_away_check_before_min))
            check_at = max(shift_depart_dt, shift_start_dt - timedelta(minutes=check_before))

            if now_utc < check_at:
                if wcal.shift_departure_coast_enabled and self._shift_checked_key != shift_key:
                    departure_coasting = True
                    lux_state = "departure_coasting"
                    check_hhmm = check_at.astimezone(BEIJING_TZ).strftime("%H:%M")
                    lux_detail = (
                        f"出门窗口 30°C 低温滑行中，将于 {check_hhmm} 核验客厅在室与光照"
                        if (has_aux_sensors and check_before > 0)
                        else "出门窗口 30°C 低温滑行中（等待 HomeKit 切离家）"
                    )
                elif has_aux_sensors:
                    lux_state = "sensor_idle"
                    lux_detail = (
                        f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                        if lux_val is not None
                        else "等待人在/光照传感器上报"
                    )
            elif check_before > 0 and now_utc < shift_end_dt and has_aux_sensors:
                if self._shift_checked_key != shift_key:
                    if (
                        pres_occ is False
                        and lux_val is not None
                        and lux_val <= wcal.light_off_lux_threshold
                    ):
                        self._shift_checked_key = shift_key
                        self._shift_checked_result = "missed_away"
                        self._shift_away_overridden_key = shift_key
                        raw_home_occupied = False
                        bypass_away_debounce = True
                        lux_state = "shift_missed_away_synced"
                        lux_detail = (
                            f"上班前核验：客厅无人且关灯 ({lux_val:.0f} lux ≤ {wcal.light_off_lux_threshold:.0f})，"
                            "判定 HomeKit 漏切离家"
                        )
                        if wcal.sync_homekit_occupancy_switch:
                            pending_homekit_sync = "turn_off"
                    elif pres_occ is not None or lux_val is not None:
                        self._shift_checked_key = shift_key
                        self._shift_checked_result = "home"
                        lux_state = "shift_checked_home"
                        lux_val_str = f"{lux_val:.0f} lux" if lux_val is not None else "未知光照"
                        state_desc = "有人" if pres_occ is True else "亮灯/非关灯状态"
                        lux_detail = f"上班前核验：客厅{state_desc} ({lux_val_str})，确认家中有人，维持舒适供暖"
                    else:
                        lux_state = "sensor_idle"
                        lux_detail = "上班前核验：等待客厅人在/光照传感器数据"
                elif self._shift_checked_result == "home":
                    lux_state = "shift_checked_home"
                    lux_detail = "本次班表已核验家中有人，维持正常舒适供暖"
                else:
                    lux_state = (
                        "confirmed_human"
                        if (pres_occ is True and lux_val is not None and lux_val >= wcal.light_on_lux_threshold)
                        else "sensor_idle"
                    )
                    lux_detail = (
                        f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                        if lux_val is not None
                        else "等待人在/光照传感器上报"
                    )
            elif has_aux_sensors:
                lux_state = (
                    "confirmed_human"
                    if (pres_occ is True and lux_val is not None and lux_val >= wcal.light_on_lux_threshold)
                    else "sensor_idle"
                )
                lux_detail = (
                    f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                    if lux_val is not None
                    else "等待人在/光照传感器上报"
                )

        elif has_aux_sensors:
            # Rest days, evenings, or outside shifts: never override HomeKit to away
            lux_state = (
                "confirmed_human"
                if (pres_occ is True and lux_val is not None and lux_val >= wcal.light_on_lux_threshold)
                else "sensor_idle"
            )
            lux_detail = (
                f"非排班时段不触发离家核验（当前 {lux_val:.0f} lux）"
                if lux_val is not None
                else "非排班时段传感器待命"
            )

        debounce_sec = max(0, int(wcal.away_debounce_minutes)) * 60
        away_debounce_remaining_sec = 0
        if raw_home_occupied is True:
            self._away_since = None
            home_occupied: Optional[bool] = True
        elif raw_home_occupied is False:
            if not bypass_away_debounce and self._prev_home_occupied is True and debounce_sec > 0:
                if self._away_since is None:
                    self._away_since = now_utc
                elapsed = (now_utc - self._away_since).total_seconds()
                if elapsed >= debounce_sec:
                    home_occupied = False
                else:
                    home_occupied = True
                    away_debounce_remaining_sec = max(1, int(debounce_sec - elapsed))
            else:
                self._away_since = None
                home_occupied = False
        else:
            home_occupied = None

        lux_meta = {
            "presence_sensor_occupied": pres_occ,
            "current_illuminance_lux": round(lux_val, 1) if lux_val is not None else None,
            "presence_lux_state": lux_state,
            "presence_lux_detail": lux_detail,
            "departure_coasting": departure_coasting,
            "pending_homekit_sync": pending_homekit_sync,
        }
        return home_occupied, occupied_entities, away_debounce_remaining_sec, lux_meta

    async def step_once(self, force_telemetry: bool = False) -> ControlSnapshot:
        """Execute one complete sensing -> fusion -> control -> guard -> actuate cycle."""
        async with self._step_lock:
            now_utc = datetime.now(timezone.utc)
            now_local = _resolve_local_time(now_utc)
            if self._last_step_utc is None:
                dt_seconds = float(self.loop_interval_sec)
            else:
                dt_seconds = max(0.5, min(120.0, (now_utc - self._last_step_utc).total_seconds()))
            self._last_step_utc = now_utc

            conn_ok = True
            conn_msg = "本地演示模拟运行中" if self.config.ha.connection_mode == "demo" else "已连接 Home Assistant"

            states_map: Dict[str, Dict[str, Any]] = {}
            try:
                states_map = await self.ha_client.get_states_map()
                if not self._aux_entities_enriched:
                    self._auto_enrich_aux_entities(list(states_map.values()))
            except Exception as exc:
                conn_ok = False
                conn_msg = f"读取 HA 状态失败: {exc}"
                states_map = self.ha_client.get_cached_states_map()

            if self.config.entities.weather_entity:
                if (
                    self._last_forecast_fetch is None
                    or (now_utc - self._last_forecast_fetch) >= timedelta(minutes=15)
                ):
                    fc = await self.ha_client.get_weather_forecast(self.config.entities.weather_entity)
                    if fc is not None:
                        self._cached_forecast_2h = fc
                        self.db.save_offline_cache(
                            "weather",
                            {
                                "forecast_2h": fc,
                                "outdoor_temp": self._last_valid_outdoor_temp,
                                "outdoor_at": self._last_valid_outdoor_at.isoformat() if self._last_valid_outdoor_at else None,
                            },
                        )
                    self._last_forecast_fetch = now_utc

            outdoor_temp: Optional[float] = None
            if self.config.entities.outdoor_temp_sensor and self.config.entities.outdoor_temp_sensor in states_map:
                outdoor_temp = _safe_float(states_map[self.config.entities.outdoor_temp_sensor].get("state"))
            if outdoor_temp is None and self.config.entities.weather_entity and self.config.entities.weather_entity in states_map:
                outdoor_temp = _safe_float(
                    (states_map[self.config.entities.weather_entity].get("attributes") or {}).get("temperature")
                )
            if outdoor_temp is not None:
                self._last_valid_outdoor_temp = outdoor_temp
                self._last_valid_outdoor_at = now_utc
            elif (
                self._last_valid_outdoor_temp is not None
                and self._last_valid_outdoor_at is not None
                and (now_utc - self._last_valid_outdoor_at) <= timedelta(hours=6)
            ):
                outdoor_temp = self._last_valid_outdoor_temp

            wcal = self.config.work_calendar
            if wcal.enabled and (wcal.ics_url.strip() or self.config.ha.connection_mode == "demo"):
                if self._last_calendar_sync is None or (now_utc - self._last_calendar_sync) >= timedelta(minutes=30):
                    await self._sync_work_calendar_internal(now_utc)

            early_shift_today = bool(
                wcal.enabled
                and not self.config.override.active
                and now_local.hour < 10
                and has_early_departure_shift(now_utc, self._cached_shifts, wcal.leave_early_minutes)
            )
            preheat_cap = 20.1 if early_shift_today else None

            prev_weighted = self._latest_snapshot.weighted_temp if self._latest_snapshot else None
            sched_name, target_temp, sched_weights, new_override, sched_phase, sched_detail = resolve_schedule_with_ramps(
                now_local,
                self.config.schedules,
                self.config.override,
                current_temp=prev_weighted,
                outdoor_temp=outdoor_temp,
                params=self.config.params,
                preheat_target_cap=preheat_cap,
            )
            coast_floor = resolve_coast_floor_temp(
                now_local,
                self.config.schedules,
                self.config.override,
            )
            night_sched_active = is_night_schedule_block(
                now_local,
                self.config.schedules,
                self.config.override,
            )
            approaching_preheat = is_approaching_preheat(
                now_local,
                self.config.schedules,
                self.config.override,
                current_temp=prev_weighted,
                outdoor_temp=outdoor_temp,
                params=self.config.params,
                lead_minutes=20,
            )
            bedtime_coast_local = resolve_next_bedtime_coast_start(now_local, self.config.schedules)
            bedtime_coast_utc = (
                bedtime_coast_local.astimezone(timezone.utc) if bedtime_coast_local is not None else None
            )
            if new_override.active != self.config.override.active:
                self.config.override = new_override
                self.db.save_config(self.config)

            boiler, climate_attrs = self._parse_boiler_status(states_map, now_utc=now_utc)
            if self._was_gateway_offline and not boiler.gateway_offline:
                self.guard.reset_command_cooldown()
                self.reconciler.clear()
            self._was_gateway_offline = boiler.gateway_offline

            frozen_ids = (
                {r.id for r in self.config.entities.rooms if r.enabled and float(sched_weights.get(r.id, r.default_weight)) > 0.0}
                if self._sensor_cohort_frozen
                else set()
            )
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
                dt_seconds=dt_seconds,
                frozen_room_ids=frozen_ids,
            )

            cohort_silence_min, all_primary_unavail, all_primary_sim, primary_entities = (
                self.fusion.get_primary_cohort_status(now_utc, rooms)
            )
            backup_room_names = [r.name for r in rooms if r.active_source == "backup"]
            recent_burn_min_wd = self.guard.get_recent_burn_minutes(now_utc, window_minutes=30)
            boiler_reload_eid = (
                self.config.entities.climate_entity
                or self.config.entities.flow_temp_number
                or self.config.entities.flow_temp_sensor
            )
            wd_decision = self.watchdog.evaluate(
                now=now_utc,
                cfg=self.config.reliability,
                cohort_silence_min=cohort_silence_min,
                all_primary_unavail=all_primary_unavail,
                all_primary_simulated=all_primary_sim,
                primary_entities=primary_entities,
                backup_room_names=backup_room_names,
                in_deadband_hold=self.guard.in_deadband_hold,
                flow_temp=boiler.flow_temp,
                recent_burn_min=recent_burn_min_wd,
                gateway_offline=boiler.gateway_offline,
                boiler_entity=boiler_reload_eid,
            )
            self._sensor_cohort_frozen = wd_decision.sensor_cohort_frozen
            if wd_decision.sensor_cohort_frozen:
                for rd in rooms:
                    if rd.raw_weight > 0.0 and rd.active_source != "backup":
                        rd.frozen = True

            # Execute scheduled HA integration self-healing reloads
            for r_kind, r_eid in wd_decision.reload_targets:
                try:
                    ok_reload = await self.ha_client.reload_config_entry(r_eid)
                    self.watchdog.mark_reload_executed(now_utc, r_kind, r_eid, ok=ok_reload)
                except Exception as exc:
                    self.watchdog.mark_reload_executed(now_utc, r_kind, r_eid, ok=False, detail=str(exc))

            for a_key, a_title, a_msg, a_cd in wd_decision.alerts:
                await self.notifier.send_rate_limited_alert(
                    self.config.ha, a_key, a_title, a_msg, now_utc, cooldown_minutes=a_cd
                )

            active_shift = (
                find_active_shift(
                    now_utc,
                    self._cached_shifts,
                    wcal.leave_early_minutes,
                    wcal.preheat_grace_minutes,
                )
                if wcal.enabled
                else None
            )
            home_occupied, occupied_entities, away_debounce_rem, lux_meta = self._evaluate_multi_presence(
                now_utc,
                states_map,
                wcal,
                active_shift=active_shift,
                override_active=self.config.override.active,
            )

            pending_sync = lux_meta.get("pending_homekit_sync")
            if pending_sync in ("turn_off", "turn_on"):
                ib_entities = [eid for eid in (wcal.home_occupancy_entities or []) if eid.startswith("input_boolean.")]
                for ib_eid in ib_entities:
                    if self.config.ha.control_mode == "active":
                        try:
                            await self.ha_client.call_service("input_boolean", pending_sync, {"entity_id": ib_eid})
                            self.db.insert_action(
                                ts=now_utc.isoformat(),
                                mode="active",
                                driver_mode="presence_sync",
                                entity_id=ib_eid,
                                service=f"input_boolean.{pending_sync}",
                                payload={"entity_id": ib_eid},
                                applied=True,
                                reason=lux_meta["presence_lux_detail"],
                            )
                        except Exception as exc:
                            self.db.insert_action(
                                ts=now_utc.isoformat(),
                                mode="active",
                                driver_mode="presence_sync",
                                entity_id=ib_eid,
                                service=f"input_boolean.{pending_sync}",
                                payload={"entity_id": ib_eid},
                                applied=False,
                                reason=f"同步 HomeKit 开关失败: {exc}",
                            )
                    else:
                        self.db.insert_action(
                            ts=now_utc.isoformat(),
                            mode="shadow",
                            driver_mode="presence_sync",
                            entity_id=ib_eid,
                            service=f"input_boolean.{pending_sync}",
                            payload={"entity_id": ib_eid},
                            applied=False,
                            reason=f"[观察模式未写回] {lux_meta['presence_lux_detail']}",
                        )

            if sched_phase in ("early_coast", "ramp_down"):
                # Nighttime coast / smooth ramp-down strictly overrides arrival boost
                self._arrival_boost_until = None
                self._coming_home_until = None
            elif (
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
                bedtime_coast_start_utc=bedtime_coast_utc,
            )
            commute_status.occupancy_entities = list(wcal.home_occupancy_entities or [])
            commute_status.occupied_entities = occupied_entities
            commute_status.away_debounce_remaining_sec = away_debounce_rem
            commute_status.presence_sensor_occupied = lux_meta["presence_sensor_occupied"]
            commute_status.current_illuminance_lux = lux_meta["current_illuminance_lux"]
            commute_status.presence_lux_state = lux_meta["presence_lux_state"]
            commute_status.presence_lux_detail = lux_meta["presence_lux_detail"]
            if away_debounce_rem > 0 and commute_status.enabled:
                rem_min = max(1, (away_debounce_rem + 59) // 60)
                commute_status.detail = f"{commute_status.detail} · 全员离开防抖确认剩 {rem_min} 分钟"
            if lux_meta.get("departure_coasting") and commute_status.state == "partner_home_hold":
                eff_sched_phase = "early_coast"
                coast_floor = min(eff_target_temp, wcal.eco_target_temp)
                eff_sched_detail = lux_meta["presence_lux_detail"] or eff_sched_detail
                if active_shift is not None:
                    commute_status.detail = f"📅 出门低温滑行中（{active_shift.summary} · 30°C 待机）"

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
            sensor_lag_min = self.fusion.get_weighted_sensor_lag_minutes(now_utc, rooms)
            recent_burn_min = self.guard.get_recent_burn_minutes(now_utc, window_minutes=35)
            beta_cfg = self.config.beta_booster
            deficit_c = (target_temp - weighted_temp) if weighted_temp is not None else 0.0
            fan_assisting = bool(
                beta_cfg.enabled
                and beta_cfg.fan_enabled
                and bool((beta_cfg.fan_entity or "").strip())
                and self.fan_controller.is_actively_assisting
            )
            fan_synergy_configured = bool(
                beta_cfg.enabled
                and beta_cfg.fan_enabled
                and bool((beta_cfg.fan_entity or "").strip())
                and not (
                    beta_cfg.quiet_hours_enabled
                    and is_in_quiet_hours(now_local, beta_cfg.quiet_start, beta_cfg.quiet_end)
                )
            )
            pulse_active = bool(
                beta_cfg.enabled
                and beta_cfg.pulse_burst_enabled
                and not boiler.dhw_active
                and not post_dhw_recovery
                and not wd_decision.open_loop_failsafe
                and sched_phase not in ("early_coast", "ramp_down")
                and not (commute_status.state == "eco_active" and not beta_cfg.allow_in_eco)
                and not self.guard.in_soft_maintain
                and weighted_temp is not None
                and (
                    deficit_c >= beta_cfg.pulse_deficit_c - 1e-9
                    or sched_phase == "preheat"
                    or commute_status.arrival_boost_active
                )
            )
            pulse_boost_c = float(beta_cfg.pulse_flow_boost_c) if pulse_active else 0.0
            if (
                not beta_cfg.enabled
                or boiler.dhw_active
                or wd_decision.open_loop_failsafe
                or (commute_status.state == "eco_active" and not beta_cfg.allow_in_eco)
            ):
                flow_offset_c = 0.0
            elif sched_phase in ("early_coast", "ramp_down"):
                flow_offset_c = float(beta_cfg.ramp_down_fan_flow_offset_c) if fan_synergy_configured else 0.0
            elif pulse_active:
                flow_offset_c = float(beta_cfg.pulse_flow_boost_c)
            elif (
                fan_synergy_configured
                and not self.guard.in_soft_maintain
                and 0.0 < deficit_c < beta_cfg.pulse_deficit_c
            ):
                flow_offset_c = float(beta_cfg.fan_assist_flow_offset_c)
            else:
                flow_offset_c = 0.0
            suppress_lag_hold = bool(
                beta_cfg.enabled
                and beta_cfg.suppress_early_lag_hold_when_fan_on
                and fan_assisting
            )
            lag_freeze_integral = bool(
                weighted_temp is not None
                and weighted_temp < target_temp
                and is_sensor_lag_guard_active(
                    arrival_boost_active=(commute_status.arrival_boost_active or commute_status.coming_home_active),
                    schedule_phase=sched_phase,
                    sensor_lag_minutes=sensor_lag_min,
                    recent_burn_min=recent_burn_min,
                    weighted_temp=weighted_temp,
                    target_temp=target_temp,
                    suppress_lag_hold=suppress_lag_hold,
                    approaching_preheat=approaching_preheat,
                )
            )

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
                dt_seconds=dt_seconds,
                allow_integral=(
                    (not self.guard.in_deadband_hold)
                    and (not boiler.dhw_active)
                    and (not post_dhw_recovery)
                    and (not lag_freeze_integral)
                    and (not wd_decision.open_loop_failsafe)
                ),
                schedule_phase=sched_phase,
                post_dhw_recovery=post_dhw_recovery,
                open_loop_failsafe=wd_decision.open_loop_failsafe,
                failsafe_max_flow_temp=self.config.reliability.failsafe_max_flow_temp,
                pulse_boost_c=pulse_boost_c,
                fan_assisting=fan_assisting,
                flow_offset_c=flow_offset_c,
                soft_maintain_active=self.guard.in_soft_maintain,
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

            current_gw_target = (
                boiler.flow_setpoint
                if breakdown.active_driver_mode == "flow_temp"
                else boiler.climate_target_temp
            )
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
                current_gateway_target=current_gw_target,
                boiler_in_s08=boiler.s08_lockout,
                boiler_burn_status_code=boiler.burn_status_code,
                arrival_boost_active=commute_status.arrival_boost_active or commute_status.coming_home_active,
                return_temp=boiler.return_temp,
                ch_start_count=boiler.ch_start_count,
                eco_active=(commute_status.state == "eco_active"),
                night_schedule_active=(night_sched_active and sched_phase == "steady"),
                sensor_lag_minutes=sensor_lag_min,
                dt_seconds=dt_seconds,
                open_loop_failsafe=wd_decision.open_loop_failsafe,
                weighted_from_simulation=all_primary_sim,
                indoor_slope_c_per_h=slope_c_per_h,
                suppress_lag_hold=suppress_lag_hold,
                approaching_preheat=approaching_preheat,
                daytime_soft_maintain_enabled=bool(
                    beta_cfg.enabled and beta_cfg.daytime_soft_maintain_enabled
                ),
                daytime_overshoot_cut_c=beta_cfg.daytime_overshoot_cut_c,
                daytime_maintain_flow_drop_c=beta_cfg.daytime_maintain_flow_drop_c,
                daytime_maintain_min_flow_c=beta_cfg.daytime_maintain_min_flow_c,
                daytime_maintain_max_flow_c=beta_cfg.daytime_maintain_max_flow_c,
            )
            if boiler.gateway_offline:
                should_send = False
                guard_status.command_throttled = True
                guard_status.reason = "威能云端已断线或主控实体不可用，已暂缓下发等待重连"

            # Command read-back reconciliation (detect cloud drops while respecting external manual edits)
            if self.config.ha.control_mode == "active" and not should_send:
                rec_res = self.reconciler.check(
                    now=now_utc,
                    actual_val=current_gw_target,
                    enabled=self.config.reliability.command_reconcile_enabled,
                    boiler_burning=boiler.burning,
                    dhw_active=boiler.dhw_active,
                    gateway_offline=boiler.gateway_offline,
                    hw_anti_cycle=bool(boiler.s08_lockout or boiler.burn_status_code in (7, 8)),
                )
                if rec_res.action == "retry" and rec_res.command and rec_res.command.get("entity_id"):
                    try:
                        await self.ha_client.call_service(
                            rec_res.command["domain"], rec_res.command["service"], rec_res.command["payload"]
                        )
                        self.watchdog.record_event(now_utc, "reconcile_retry", rec_res.command["entity_id"], rec_res.message, ok=True)
                        self.db.insert_action(
                            ts=now_utc.isoformat(),
                            mode="active",
                            driver_mode=breakdown.active_driver_mode,
                            entity_id=rec_res.command["entity_id"],
                            service=f"{rec_res.command['domain']}.{rec_res.command['service']}",
                            payload=rec_res.command["payload"],
                            applied=True,
                            reason=rec_res.message,
                        )
                    except Exception as exc:
                        self.watchdog.record_event(now_utc, "reconcile_failed", rec_res.command["entity_id"], f"补发失败: {exc}", ok=False)
                elif rec_res.action == "external_override":
                    self.watchdog.record_event(now_utc, "reconcile_external", final_cmd.get("entity_id") or "", rec_res.message, ok=True)
                elif rec_res.action == "failed":
                    self.watchdog.record_event(now_utc, "reconcile_failed", final_cmd.get("entity_id") or "", rec_res.message, ok=False)
                    await self.notifier.send_rate_limited_alert(
                        self.config.ha,
                        "command_reconcile_failed",
                        "威能智能供暖：水温指令下发未生效告警",
                        rec_res.message,
                        now_utc,
                        cooldown_minutes=60,
                    )

            cmd_sent = False
            if should_send and final_cmd.get("entity_id"):
                val = float(final_cmd["value"])
                if self.config.ha.control_mode == "active":
                    try:
                        await self.ha_client.call_service(
                            final_cmd["domain"], final_cmd["service"], final_cmd["payload"]
                        )
                        self.guard.mark_command_sent(now_utc, val)
                        if self.config.reliability.command_reconcile_enabled:
                            self.reconciler.record_dispatch(now_utc, current_gw_target, val, final_cmd)
                        self._last_applied_output = val
                        self._last_applied_at = now_utc.isoformat()
                        cmd_sent = True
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
                    self.guard.mark_command_sent(now_utc, val)
                    cmd_sent = True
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

            eval_fan_eid = (
                self.fan_controller._test_entity
                if self.fan_controller.is_test_active(now_utc)
                else None
            ) or ((beta_cfg.fan_entity or "").strip() or None)
            fan_state_obj = states_map.get(eval_fan_eid) if eval_fan_eid else None
            beta_status, fan_cmd, _fan_emergency = self.fan_controller.evaluate(
                now_utc=now_utc,
                now_local=now_local,
                cfg=beta_cfg,
                boiler=boiler,
                guard_state=guard_status.state,
                schedule_phase=sched_phase,
                commute_state=commute_status.state,
                home_occupied=home_occupied,
                any_open_window=any(r.open_window for r in rooms),
                fan_state_obj=fan_state_obj,
                pulse_boost_active=pulse_active,
                pulse_boost_c=pulse_boost_c,
                suppress_lag_hold_active=suppress_lag_hold,
                control_mode=self.config.ha.control_mode,
                deficit_c=deficit_c,
                night_schedule_active=(night_sched_active and sched_phase == "steady"),
                soft_maintain_active=guard_status.soft_maintain_active,
                soft_maintain_flow_temp=guard_status.soft_maintain_flow_temp,
                flow_offset_c=flow_offset_c,
            )
            if fan_cmd and fan_cmd.get("entity_id"):
                desired_fan_on = fan_cmd["service"] != "turn_off"
                target_fan_pct = beta_status.target_speed_pct
                is_gear_change = fan_cmd["service"] == "set_percentage"
                if self.config.ha.control_mode == "active":
                    try:
                        await self.ha_client.call_service(
                            fan_cmd["domain"], fan_cmd["service"], fan_cmd["payload"]
                        )
                        self.fan_controller.mark_dispatched(
                            now_utc,
                            desired_fan_on,
                            target_fan_pct,
                            beta_status.reason,
                            is_gear_change=is_gear_change,
                        )
                        beta_status.fan_on = desired_fan_on
                        beta_status.last_command_at = now_utc.isoformat()
                        beta_status.last_action_summary = beta_status.reason
                        self.db.insert_action(
                            ts=now_utc.isoformat(),
                            mode="active",
                            driver_mode="radiator_fan",
                            entity_id=fan_cmd["entity_id"],
                            service=f"{fan_cmd['domain']}.{fan_cmd['service']}",
                            payload=fan_cmd["payload"],
                            applied=True,
                            reason=beta_status.reason,
                        )
                    except Exception as exc:
                        self.db.insert_action(
                            ts=now_utc.isoformat(),
                            mode="active",
                            driver_mode="radiator_fan",
                            entity_id=fan_cmd["entity_id"],
                            service=f"{fan_cmd['domain']}.{fan_cmd['service']}",
                            payload=fan_cmd["payload"],
                            applied=False,
                            reason=f"风扇指令下发失败: {exc}",
                        )
                else:
                    self.fan_controller.mark_shadow_logged(
                        now_utc, desired_fan_on, target_fan_pct, beta_status.reason
                    )
                    beta_status.last_command_at = now_utc.isoformat()
                    beta_status.last_action_summary = f"[观察模式] {beta_status.reason}"
                    self.db.insert_action(
                        ts=now_utc.isoformat(),
                        mode="shadow",
                        driver_mode="radiator_fan",
                        entity_id=fan_cmd["entity_id"],
                        service=f"{fan_cmd['domain']}.{fan_cmd['service']}",
                        payload=fan_cmd["payload"],
                        applied=False,
                        reason=f"[观察模式未下发] {beta_status.reason}",
                    )

            persisted_tel = False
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
                    dhw_active=boiler.dhw_active,
                    commute_state=commute_status.state,
                )
                self._last_telemetry_persist = now_utc
                persisted_tel = True

            if cmd_sent or persisted_tel:
                self._persist_runtime_state(now_utc)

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

            await self.notifier.process_notifications(
                self.config.ha, now_utc, rooms, guard_status, boiler, commute_status.calendar_warning
            )

            # Rate-limited external HA heartbeat for Add-on crash watchdog Blueprint
            if self.heartbeat.should_publish(
                now_utc,
                enabled=self.config.reliability.heartbeat_enabled,
                guard_state=guard_status.state,
                degraded_mode=wd_decision.degraded_mode,
                applied_output=self._last_applied_output,
            ):
                hb_ok = await self.ha_client.publish_sensor_state(
                    self.heartbeat.ENTITY_ID,
                    now_utc.isoformat(),
                    {
                        "friendly_name": "SmartHeat 运行心跳",
                        "device_class": "timestamp",
                        "control_mode": self.config.ha.control_mode,
                        "guard_state": guard_status.state,
                        "degraded_mode": wd_decision.degraded_mode,
                        "applied_output": self._last_applied_output,
                        "weighted_temp": weighted_temp,
                    },
                )
                if hb_ok:
                    self.heartbeat.mark_sent(now_utc, guard_status.state, wd_decision.degraded_mode, self._last_applied_output)

            reliability_status = self.watchdog.build_status(
                now=now_utc,
                decision=wd_decision,
                cohort_silence_min=cohort_silence_min,
                reconcile_pending=self.reconciler.is_pending,
                reconcile_retries_today=self.reconciler.retries_today,
                heartbeat_last_sent_at=self.heartbeat.last_sent_iso,
            )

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
                reliability=reliability_status,
                beta_booster_status=beta_status,
                thermal_model={
                    "heat_gain": round(self._rc_heat_gain, 5),
                    "loss_u": round(self._rc_loss_u, 5),
                },
            )
            self._latest_snapshot = snapshot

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
            try:
                return await temp_client.test_connection()
            finally:
                await temp_client.close()
        return await self.ha_client.test_connection()

    async def scan_ha_entities(self) -> DiscoveredEntities:
        states = await self.ha_client.get_states(force_refresh=True)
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
        prev_rooms = {r.id: r for r in self.config.entities.rooms}
        new_rooms = {r.id: r for r in entities.rooms}
        for rid, old_room in prev_rooms.items():
            new_room = new_rooms.get(rid)
            if new_room is None or old_room.temp_entity != new_room.temp_entity:
                self.fusion.clear_room_cache(rid)

        self.config.entities = entities
        enabled_rooms = [r for r in entities.rooms if r.enabled]
        if enabled_rooms:
            enabled_ids = {r.id for r in enabled_rooms}
            total_w = sum(max(0.0, r.default_weight) for r in enabled_rooms)
            for blk in self.config.schedules:
                blk.room_weights = {k: v for k, v in blk.room_weights.items() if k in new_rooms}
                if not any(
                    k in enabled_ids and float(blk.room_weights.get(k, 0.0) or 0.0) > 0.0
                    for k in blk.room_weights.keys()
                ):
                    blk.room_weights = {
                        r.id: round((r.default_weight / total_w) if total_w > 0 else (1.0 / len(enabled_rooms)), 2)
                        for r in enabled_rooms
                    }
        else:
            for blk in self.config.schedules:
                blk.room_weights = {k: v for k, v in blk.room_weights.items() if k in new_rooms}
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
            self.db.save_offline_cache(
                "shifts",
                {
                    "synced_at": now_utc.isoformat(),
                    "shifts": [s.model_dump() for s in self._cached_shifts],
                },
            )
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

    async def update_reliability_config(self, reliability: ReliabilityConfig) -> AppConfig:
        self.config.reliability = reliability
        self.db.save_config(self.config)
        await self.step_once(force_telemetry=False)
        return self.config

    async def _best_effort_stop_fan(self, entity_id: Optional[str], reason: str) -> None:
        eid = (entity_id or "").strip()
        if not eid:
            return
        cmd = build_fan_service_call(eid, False, 0, None, False)
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            await self.ha_client.call_service(cmd["domain"], cmd["service"], cmd["payload"])
            self.db.insert_action(
                ts=now_iso,
                mode=self.config.ha.control_mode,
                driver_mode="radiator_fan",
                entity_id=eid,
                service=f"{cmd['domain']}.{cmd['service']}",
                payload=cmd["payload"],
                applied=True,
                reason=reason,
            )
        except Exception as exc:
            logger.warning("Failed to stop radiator fan %s (%s): %s", eid, reason, exc)
            self.db.insert_action(
                ts=now_iso,
                mode=self.config.ha.control_mode,
                driver_mode="radiator_fan",
                entity_id=eid,
                service=f"{cmd['domain']}.{cmd['service']}",
                payload=cmd["payload"],
                applied=False,
                reason=f"{reason}（停风失败: {exc}）",
            )

    async def update_beta_booster(self, new_cfg: BetaBoosterConfig) -> AppConfig:
        old_cfg = self.config.beta_booster
        old_eid = (old_cfg.fan_entity or "").strip() or None
        new_eid = (new_cfg.fan_entity or "").strip() or None
        disabling_beta = old_cfg.enabled and not new_cfg.enabled
        disabling_fan = old_cfg.enabled and old_cfg.fan_enabled and not new_cfg.fan_enabled
        switching_entity = old_cfg.enabled and old_eid is not None and old_eid != new_eid

        if disabling_beta or disabling_fan or switching_entity:
            if self._fan_test_task and not self._fan_test_task.done():
                self._fan_test_task.cancel()
                try:
                    await self._fan_test_task
                except asyncio.CancelledError:
                    pass
                self._fan_test_task = None
            self.fan_controller.reset()
            if disabling_beta:
                stop_reason = "Beta 已关闭/一键回滚至 v4.1.3，自动停止暖气片风扇"
            elif disabling_fan:
                stop_reason = "风扇联动已关闭，自动停止暖气片风扇"
            else:
                stop_reason = "已更换风扇实体，自动停止原绑定风扇"
            if old_eid:
                await self._best_effort_stop_fan(old_eid, stop_reason)

        self.config.beta_booster = new_cfg
        self.db.save_config(self.config)
        await self.step_once(force_telemetry=False)
        return self.config

    async def _auto_stop_fan_test(self, entity_id: str, duration_sec: int) -> None:
        try:
            await asyncio.sleep(max(1, int(duration_sec)))
            self.fan_controller.stop_test()
            cfg = self.config.beta_booster
            still_managed = bool(
                cfg.enabled
                and cfg.fan_enabled
                and (cfg.fan_entity or "").strip() == entity_id
                and self.config.ha.control_mode == "active"
            )
            if not still_managed:
                await self._best_effort_stop_fan(entity_id, "试转自检结束，自动停风")
            await self.step_once(force_telemetry=False)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Auto-stop fan test failed for %s: %s", entity_id, exc)

    async def test_beta_booster(
        self,
        action: str = "start",
        fan_entity: Optional[str] = None,
        speed_pct: Optional[int] = None,
        duration_sec: int = 15,
    ) -> Dict[str, Any]:
        entity_id = (fan_entity or self.config.beta_booster.fan_entity or "").strip()
        if not entity_id:
            return {"ok": False, "message": "请先选择或填写风扇实体 ID"}

        if self._fan_test_task and not self._fan_test_task.done():
            self._fan_test_task.cancel()
            try:
                await self._fan_test_task
            except asyncio.CancelledError:
                pass
            self._fan_test_task = None

        if action == "stop":
            self.fan_controller.stop_test()
            await self._best_effort_stop_fan(entity_id, "手动点击立即停风")
            await self.step_once(force_telemetry=False)
            return {
                "ok": True,
                "action": "stop",
                "entity_id": entity_id,
                "message": f"已向 {entity_id} 下发停风指令",
            }

        try:
            states_map = await self.ha_client.get_states_map()
        except Exception:
            states_map = self.ha_client.get_cached_states_map()

        domain = entity_id.split(".", 1)[0] if "." in entity_id else "fan"
        _avail, actual_on, _actual_pct, attrs = parse_fan_actual_state(states_map.get(entity_id))
        req_pct = speed_pct if speed_pct is not None else self.config.beta_booster.boost_speed_pct
        snapped_pct, gear_label, step, supports_pct = snap_fan_speed(req_pct, attrs, domain)
        cmd = build_fan_service_call(entity_id, True, snapped_pct, actual_on, supports_pct)
        now_utc = datetime.now(timezone.utc)
        dur = max(5, min(60, int(duration_sec)))

        try:
            await self.ha_client.call_service(cmd["domain"], cmd["service"], cmd["payload"])
        except Exception as exc:
            self.db.insert_action(
                ts=now_utc.isoformat(),
                mode=self.config.ha.control_mode,
                driver_mode="radiator_fan",
                entity_id=entity_id,
                service=f"{cmd['domain']}.{cmd['service']}",
                payload=cmd["payload"],
                applied=False,
                reason=f"手动试转启动失败: {exc}",
            )
            return {"ok": False, "action": "start", "entity_id": entity_id, "message": f"试转指令失败: {exc}"}

        self.fan_controller.start_test(now_utc, entity_id, snapped_pct, dur)
        self.fan_controller.mark_dispatched(now_utc, True, snapped_pct, f"手动试转 {gear_label}（{dur}s）")
        self.db.insert_action(
            ts=now_utc.isoformat(),
            mode=self.config.ha.control_mode,
            driver_mode="radiator_fan",
            entity_id=entity_id,
            service=f"{cmd['domain']}.{cmd['service']}",
            payload=cmd["payload"],
            applied=True,
            reason=f"手动试转自检：{gear_label}（{dur} 秒后自动恢复）",
        )
        try:
            loop = asyncio.get_running_loop()
            self._fan_test_task = loop.create_task(self._auto_stop_fan_test(entity_id, dur))
        except RuntimeError:
            self._fan_test_task = None

        await self.step_once(force_telemetry=False)
        return {
            "ok": True,
            "action": "start",
            "entity_id": entity_id,
            "speed_pct": snapped_pct,
            "gear_label": gear_label,
            "percentage_step": step,
            "duration_sec": dur,
            "message": f"已启动试转：{gear_label}（{dur} 秒后自动恢复）",
        }

    async def trigger_manual_reload(self, target: str) -> Dict[str, Any]:
        """Manually trigger HA config_entry reload for primary sensor or boiler integration."""
        now_utc = datetime.now(timezone.utc)
        if target == "boiler":
            eid = (
                self.config.entities.climate_entity
                or self.config.entities.flow_temp_number
                or self.config.entities.flow_temp_sensor
            )
            kind = "boiler"
        else:
            primary_rooms = [r for r in self.config.entities.rooms if r.enabled and r.default_weight > 0]
            fallback_rooms = [r for r in self.config.entities.rooms if r.enabled]
            chosen = primary_rooms[0] if primary_rooms else (fallback_rooms[0] if fallback_rooms else None)
            eid = chosen.temp_entity if chosen else None
            kind = "sensors"
        if not eid:
            return {"ok": False, "message": "未找到可重载的目标实体，请先完成实体绑定"}
        try:
            ok = await self.ha_client.reload_config_entry(eid)
            self.watchdog.mark_reload_executed(
                now_utc,
                kind,  # type: ignore[arg-type]
                eid,
                ok=ok,
                detail=f"手动触发重载所属集成（{eid}）",
            )
            self._persist_runtime_state(now_utc)
            return {
                "ok": ok,
                "entity_id": eid,
                "message": f"已向 Home Assistant 发送重载指令（目标实体 {eid}），将在 3 分钟内核验恢复状态",
            }
        except Exception as exc:
            self.watchdog.mark_reload_executed(now_utc, kind, eid, ok=False, detail=f"手动重载失败: {exc}")  # type: ignore[arg-type]
            return {"ok": False, "entity_id": eid, "message": f"重载调用失败: {exc}"}

    def get_ha_watchdog_blueprint(self) -> Dict[str, Any]:
        """Return dynamically generated HA native automation YAML for Add-on crash fail-safe."""
        driver_mode = (
            self._latest_snapshot.controller.active_driver_mode
            if self._latest_snapshot is not None
            else "flow_temp"
        )
        control_entity = (
            self.config.entities.flow_temp_number
            if (driver_mode == "flow_temp" and self.config.entities.flow_temp_number)
            else self.config.entities.climate_entity
        )
        yaml_text = build_ha_watchdog_blueprint_yaml(
            control_entity=control_entity,
            driver_mode=driver_mode,
            notify_service=self.config.ha.notify_service,
            safe_flow_temp=self.config.reliability.failsafe_standby_temp,
        )
        return {
            "entity_id": self.heartbeat.ENTITY_ID,
            "control_entity": control_entity,
            "safe_flow_temp": self.config.reliability.failsafe_standby_temp,
            "yaml": yaml_text,
        }

    def get_hydronic_balance(self, hours: int = 72) -> HydronicBalanceReport:
        rows = self.db.query_telemetry(hours=max(6, min(168, hours)))
        return analyze_hydronic_balance(rows, self.config.entities.rooms, self.config.schedules)
