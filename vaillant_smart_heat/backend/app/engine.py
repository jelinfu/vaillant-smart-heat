"""V5.1 unidirectional heating orchestration pipeline (sensing -> FSM -> actuators -> fans)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable, Coroutine, Dict, List, Optional

from .billing import anchor_gas_billing_config, build_gas_billing_summary
from .boiler_parser import is_boiler_entity_in_scope, parse_boiler_status
from .boiler_strategy import resolve_control_profile
from .clock import BEIJING_TZ, Clock, SystemClock
from .database import Database
from .discovery import _miot_device_key, scan_entities
from .fan_synergy import (
    MultiRoomFanSynergy,
    build_fan_service_call,
    parse_fan_actual_state,
    snap_fan_speed,
)
from .fusion import SensorFusion
from .gas_ledger import BeijingGasLedgerService
from .ha_client import HAClient, is_supervisor_env
from .hydronic import analyze_hydronic_balance
from .learner import SelfLearningEngine
from .numerics import safe_elapsed_sec, safe_float, sanitize_sensitive_text
from .models import (
    AppConfig,
    BoilerStatus,
    ControlSnapshot,
    DiscoveredEntities,
    EntityBinding,
    FanTestRequest,
    GasBillingConfig,
    HAConfig,
    HeatingSystemProfile,
    HydronicBalanceReport,
    LearningSnapshot,
    ManualOverride,
    OccupancyConfig,
    ReliabilityConfig,
    ReplayReport,
    ReplayRequest,
    ScheduleBlock,
    ShiftEvent,
    WeatherForecastDay,
    WeatherForecastResponse,
)
from .notifier import AlertNotifier
from .occupancy import OccupancyEngine, fetch_ics_text, has_early_departure_shift, parse_ics_shifts
from .reliability import (
    CommandReconciler,
    HeartbeatManager,
    IntegrationWatchdog,
    build_ha_watchdog_blueprint_yaml,
)
from .replay import ThermalReplayEngine
from .schedule_engine import evaluate_schedule, resolve_next_bedtime_coast_start
from .thermal_fsm import ThermalFSM
from .version import APP_VERSION
from .weather import (
    aggregate_forecast_to_days,
    estimate_day_gas,
    fit_gas_coefficient,
    schedule_daily_mean_target,
)

logger = logging.getLogger("smartheat.engine")


class HeatingEngine:
    """Thin unidirectional orchestrator wiring sensing -> FSM -> actuators -> fan synergy."""

    def __init__(self, db: Database, loop_interval_sec: int = 30, clock: Optional[Clock] = None) -> None:
        self.db = db
        self.clock: Clock = clock or db.clock or SystemClock()
        self.loop_interval_sec = loop_interval_sec
        self.config: AppConfig = self.db.load_config()
        if self.config.ha.connection_mode == "demo":
            self.db.seed_demo_data_if_empty()

        self.ha_client = HAClient(self.config.ha, clock=self.clock)
        self.ha_client.on_state_change = self._on_ha_entity_state_changed
        self.gas_ledger = BeijingGasLedgerService(self.db)
        self.notifier = AlertNotifier(self.ha_client)
        self.fusion = SensorFusion()
        self.fusion.seed_room_history(self.db.query_telemetry(hours=24))
        self.occupancy = OccupancyEngine()
        self.fsm = ThermalFSM(boiler_type=self.config.profile.boiler_type)
        self.fans = MultiRoomFanSynergy()
        self.learner = SelfLearningEngine(self.db, clock=self.clock)
        self.watchdog = IntegrationWatchdog()
        self.reconciler = CommandReconciler()
        self.heartbeat = HeartbeatManager()

        latest_learn = self.db.query_learning_history(limit=1)
        self._rc_heat_gain = latest_learn[0].estimated_heat_gain if latest_learn else 0.036
        self._rc_loss_u = latest_learn[0].estimated_loss_u if latest_learn else 0.028
        self._last_learning_run: Optional[datetime] = None
        if latest_learn:
            try:
                p_ts = datetime.fromisoformat(latest_learn[0].ts.replace("Z", "+00:00"))
                self._last_learning_run = p_ts if p_ts.tzinfo else p_ts.replace(tzinfo=timezone.utc)
            except ValueError:
                pass

        now_init = self.clock.now_utc()
        self._last_valid_outdoor_temp: Optional[float] = None
        self._last_valid_outdoor_at: Optional[datetime] = None
        self._sensor_cohort_frozen = False
        self._latest_snapshot: Optional[ControlSnapshot] = None
        self._last_applied_output: Optional[float] = None
        self._last_applied_at: Optional[str] = None
        self._last_telemetry_persist: Optional[datetime] = None
        self._last_step_utc: Optional[datetime] = None
        self._last_prune_at: Optional[datetime] = now_init
        self._last_forecast_fetch: Optional[datetime] = None
        self._forecast_retry_after: Optional[datetime] = None
        self._cached_forecast_2h: Optional[float] = None
        self._aux_entities_enriched = False
        self._weekly_forecast_cache: Optional[WeatherForecastResponse] = None
        self._weekly_forecast_at: Optional[datetime] = None
        self._cached_shifts: List[ShiftEvent] = []
        self._last_calendar_sync: Optional[datetime] = None
        self._calendar_sync_error: Optional[str] = None
        self._was_gateway_offline = False
        self._preheat_latch: Dict[str, Any] = {}

        self._step_lock: Optional[asyncio.Lock] = None
        self._step_lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional[asyncio.Task] = None
        self._debounce_handle: Optional[asyncio.TimerHandle] = None
        self._debounce_step_task: Optional[asyncio.Task] = None
        self._step_rerun_requested = False
        self._fan_test_tasks: Dict[str, asyncio.Task] = {}
        self._stopped: bool = False
        self._ws_subscribers: List[Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]] = []

        self.db.prune_old_records(self.config.profile.retention_days)
        self._restore_runtime_state(now_init)
        self._restore_offline_caches()

    def _get_step_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._step_lock is None or self._step_lock_loop is not loop:
            self._step_lock = asyncio.Lock()
            self._step_lock_loop = loop
        return self._step_lock

    def add_ws_subscriber(self, cb: Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]) -> None:
        self._ws_subscribers.append(cb)

    def remove_ws_subscriber(self, cb: Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]) -> None:
        if cb in self._ws_subscribers:
            self._ws_subscribers.remove(cb)

    async def start(self) -> None:
        self.ha_client.start_ws_listener()
        await self.step_once(force_telemetry=False)
        if self._task is None or self._task.done():
            self._stopped = False
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stopped = True
        if self._debounce_handle is not None:
            self._debounce_handle.cancel()
            self._debounce_handle = None
        for task in [self._debounce_step_task, self._task] + list(self._fan_test_tasks.values()):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._fan_test_tasks.clear()
        await self.ha_client.stop_ws_listener()
        try:
            self._persist_runtime_state(self.clock.now_utc())
        except Exception:
            pass
        self.db.close()

    async def _run_loop(self) -> None:
        while not self._stopped:
            try:
                await asyncio.sleep(self.loop_interval_sec)
                if not self._stopped:
                    await self.step_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Heating loop error: %s", exc)

    def _on_ha_entity_state_changed(
        self,
        entity_id: str,
        old_state: Optional[Dict[str, Any]],
        new_state: Dict[str, Any],
    ) -> None:
        if self._stopped:
            return
        # Never re-trigger on managed fan actuator echoes
        if entity_id in self.fans.managed_entity_ids(self.config.entities.rooms):
            return
        eid_low = entity_id.lower()
        occ = self.config.occupancy
        occ_set = set(occ.home_occupancy_entities or [])
        if occ.presence_sensor_entity:
            occ_set.add(occ.presence_sensor_entity.strip())
        if occ.illuminance_sensor_entity:
            occ_set.add(occ.illuminance_sensor_entity.strip())
        flow_eid = (self.config.entities.flow_temp_sensor or "").strip()
        flame_eid = (self.config.entities.flame_sensor or "").strip()
        watched = (
            ("domestic_hot_water_burning" in eid_low and is_boiler_entity_in_scope(entity_id, self.config.entities))
            or eid_low.startswith("water_heater.")
            or ("cloud_connection" in eid_low and is_boiler_entity_in_scope(entity_id, self.config.entities))
            or entity_id == self.config.entities.climate_entity
            or (bool(flow_eid) and entity_id == flow_eid)
            or (bool(flame_eid) and entity_id == flame_eid)
            or entity_id in occ_set
        )
        if watched:
            self._schedule_debounced_step(1.5)

    def _schedule_debounced_step(self, delay_sec: float = 1.5) -> None:
        """Non-cancelling single-flight debounce protecting in-flight HTTP & SQLite writes."""
        if self._stopped:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if bool(self._step_lock is not None and self._step_lock.locked()) or (
            self._debounce_step_task is not None and not self._debounce_step_task.done()
        ):
            self._step_rerun_requested = True
            return
        if self._debounce_handle is not None:
            self._debounce_handle.cancel()
        self._debounce_handle = loop.call_later(delay_sec, self._launch_debounced_step)

    def _launch_debounced_step(self) -> None:
        self._debounce_handle = None
        if self._stopped:
            return
        if bool(self._step_lock is not None and self._step_lock.locked()) or (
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
            if not self._stopped:
                self._step_rerun_requested = False
                await self.step_once(force_telemetry=False)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Debounced WS step failed: %s", sanitize_sensitive_text(str(exc)))
        finally:
            current_task = asyncio.current_task()
            if self._debounce_step_task is current_task:
                self._debounce_step_task = None
            if self._step_rerun_requested and not self._stopped:
                self._step_rerun_requested = False
                self._schedule_debounced_step(1.5)

    def _restore_runtime_state(self, now_utc: datetime) -> None:
        resolved = resolve_control_profile(self.config.profile)
        if resolved.state_restore_window_minutes <= 0:
            return
        saved = self.db.load_runtime_state()
        if not saved or not saved.get("saved_at"):
            return
        try:
            saved_dt = datetime.fromisoformat(str(saved["saved_at"]).replace("Z", "+00:00"))
            saved_dt = saved_dt if saved_dt.tzinfo else saved_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return
        raw_age_sec = (now_utc - saved_dt).total_seconds()
        if raw_age_sec < -300.0:
            return
        age_sec = safe_elapsed_sec(now_utc.timestamp(), saved_dt.timestamp())
        if age_sec > float(resolved.state_restore_window_minutes) * 60.0:
            return
        if isinstance(saved.get("fsm"), dict):
            self.fsm.restore_state(saved["fsm"], now_utc)
        if isinstance(saved.get("occupancy"), dict):
            self.occupancy.restore_state(saved["occupancy"], now_utc)
        if isinstance(saved.get("preheat_latch"), dict):
            self._preheat_latch = dict(saved["preheat_latch"])
        if saved.get("last_applied_output") is not None:
            self._last_applied_output = safe_float(saved.get("last_applied_output"))
        if saved.get("last_applied_at"):
            self._last_applied_at = str(saved["last_applied_at"])
        if isinstance(saved.get("watchdog"), dict):
            self.watchdog.restore_state(saved["watchdog"], now_utc)
        if isinstance(saved.get("notifier_cooldowns"), dict):
            self.notifier.restore_cooldown_state(saved["notifier_cooldowns"])

    def _persist_runtime_state(self, now_utc: datetime) -> None:
        resolved = resolve_control_profile(self.config.profile)
        if resolved.state_restore_window_minutes <= 0:
            return
        self.db.save_runtime_state(
            {
                "saved_at": now_utc.isoformat(),
                "fsm": self.fsm.export_state(),
                "occupancy": self.occupancy.export_state(),
                "preheat_latch": dict(self._preheat_latch),
                "watchdog": self.watchdog.export_state(),
                "notifier_cooldowns": self.notifier.export_cooldown_state(),
                "last_applied_output": self._last_applied_output,
                "last_applied_at": self._last_applied_at,
            }
        )

    def _restore_offline_caches(self) -> None:
        sc = self.db.load_offline_cache("shifts")
        if isinstance(sc, dict):
            parsed = []
            for item in sc.get("shifts") or []:
                if isinstance(item, dict):
                    try:
                        parsed.append(ShiftEvent.model_validate(item))
                    except Exception:
                        continue
            if parsed:
                self._cached_shifts = parsed
            if sc.get("synced_at"):
                try:
                    dt = datetime.fromisoformat(str(sc["synced_at"]).replace("Z", "+00:00"))
                    self._last_calendar_sync = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
        wc = self.db.load_offline_cache("weather")
        if isinstance(wc, dict):
            self._cached_forecast_2h = safe_float(wc.get("forecast_2h"))
            self._last_valid_outdoor_temp = safe_float(wc.get("outdoor_temp"))
            if wc.get("outdoor_at"):
                try:
                    dt = datetime.fromisoformat(str(wc["outdoor_at"]).replace("Z", "+00:00"))
                    self._last_valid_outdoor_at = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    pass

    def reset_runtime_state(self) -> None:
        self.fsm.reset_all()
        self.occupancy.reset_state()
        self._preheat_latch.clear()
        self._last_applied_output = None
        self._last_applied_at = None
        self._last_telemetry_persist = None
        self._last_step_utc = None
        self.db.delete_runtime_state()

    def reset_gas_ledger(self) -> None:
        self.gas_ledger.reset()

    def _auto_enrich_aux_entities(self, states: List[Dict[str, Any]]) -> None:
        if self._aux_entities_enriched or not states or self.config.ha.connection_mode != "ha":
            return
        self._aux_entities_enriched = True
        scanned = scan_entities(states)
        ent, sug, changed = self.config.entities, scanned.suggested_binding, False
        for attr in ("gas_today_sensor", "gas_yesterday_sensor", "gas_monthly_sensor", "boiler_refill_sensor"):
            if getattr(ent, attr) is None and getattr(sug, attr) is not None:
                setattr(ent, attr, getattr(sug, attr))
                changed = True
        by_key = {r.id: r for r in scanned.suggested_rooms}
        for room in ent.rooms:
            if room.battery_entity is None:
                cand = by_key.get(_miot_device_key(room.temp_entity))
                if cand and cand.battery_entity:
                    room.battery_entity = cand.battery_entity
                    changed = True
        if changed:
            self.db.save_config(self.config)

    async def step_once(self, force_telemetry: bool = False) -> ControlSnapshot:
        try:
            async with self._get_step_lock():
                return await self._step_once_locked(force_telemetry=force_telemetry)
        finally:
            if (
                self._step_rerun_requested
                and not self._stopped
                and (self._debounce_step_task is None or self._debounce_step_task.done())
            ):
                self._step_rerun_requested = False
                self._schedule_debounced_step(1.5)

    async def _step_once_locked(self, force_telemetry: bool = False) -> ControlSnapshot:
        if True:
            now_utc = self.clock.now_utc()
            now_local = self.clock.now_local()
            dt_sec = float(self.loop_interval_sec) if self._last_step_utc is None else max(
                0.5, min(120.0, safe_elapsed_sec(now_utc.timestamp(), self._last_step_utc.timestamp()))
            )
            self._last_step_utc = now_utc
            resolved = resolve_control_profile(self.config.profile)

            conn_ok = True
            conn_msg = "本地演示模拟运行中" if self.config.ha.connection_mode == "demo" else "已连接 Home Assistant"
            try:
                states_map = await self.ha_client.get_states_map()
                if not self._aux_entities_enriched:
                    self._auto_enrich_aux_entities(list(states_map.values()))
            except Exception as exc:
                conn_ok, conn_msg = False, f"读取 HA 状态失败: {sanitize_sensitive_text(str(exc))[:200]}"
                states_map = self.ha_client.get_cached_states_map()

            should_fetch_fc = bool(
                self.config.entities.weather_entity
                and (
                    self._forecast_retry_after is None
                    or now_utc >= self._forecast_retry_after
                    or (self._last_forecast_fetch is not None and now_utc < self._last_forecast_fetch - timedelta(minutes=5))
                )
            )
            if should_fetch_fc and self.config.entities.weather_entity:
                try:
                    fc = await self.ha_client.get_weather_forecast(self.config.entities.weather_entity)
                except Exception as exc:
                    logger.debug("Weather forecast fetch failed: %s", sanitize_sensitive_text(str(exc)))
                    fc = None
                if fc is not None:
                    self._cached_forecast_2h = safe_float(fc)
                    if self._cached_forecast_2h is not None:
                        self.db.save_offline_cache("weather", {"forecast_2h": self._cached_forecast_2h, "outdoor_temp": self._last_valid_outdoor_temp, "outdoor_at": self._last_valid_outdoor_at.isoformat() if self._last_valid_outdoor_at else None})
                        self._forecast_retry_after = now_utc + timedelta(minutes=15)
                    else:
                        self._forecast_retry_after = now_utc + timedelta(minutes=2)
                else:
                    # Keep previous cached forecast and back off only 2 minutes on transient failure
                    self._forecast_retry_after = now_utc + timedelta(minutes=2)
                self._last_forecast_fetch = now_utc

            outdoor_temp = safe_float(states_map.get(self.config.entities.outdoor_temp_sensor or "", {}).get("state")) if self.config.entities.outdoor_temp_sensor else None
            if outdoor_temp is None and self.config.entities.weather_entity:
                outdoor_temp = safe_float((states_map.get(self.config.entities.weather_entity, {}).get("attributes") or {}).get("temperature"))
            if outdoor_temp is not None:
                self._last_valid_outdoor_temp, self._last_valid_outdoor_at = outdoor_temp, now_utc
            elif self._last_valid_outdoor_temp is not None and self._last_valid_outdoor_at and safe_elapsed_sec(now_utc.timestamp(), self._last_valid_outdoor_at.timestamp()) <= 6 * 3600.0:
                outdoor_temp = self._last_valid_outdoor_temp

            occ_cfg = self.config.occupancy
            if occ_cfg.enabled and (occ_cfg.ics_url.strip() or self.config.ha.connection_mode == "demo"):
                if self._last_calendar_sync is None or (now_utc - self._last_calendar_sync) >= timedelta(minutes=30):
                    await self._sync_calendar_internal(now_utc)

            early_shift = bool(
                occ_cfg.enabled and not self.config.override.active and now_local.hour < 10
                and has_early_departure_shift(now_utc, self._cached_shifts, occ_cfg.leave_early_minutes)
            )
            prev_w = self._latest_snapshot.weighted_temp if self._latest_snapshot else None
            sched_eval = evaluate_schedule(
                now_local=now_local,
                now_utc=now_utc,
                schedules=self.config.schedules,
                override=self.config.override,
                current_temp=prev_w,
                outdoor_temp=outdoor_temp,
                warmup_rate_c_per_h=resolved.estimated_warmup_rate_c_per_h,
                preheat_target_cap=20.1 if early_shift else None,
                preheat_latch=self._preheat_latch,
            )
            if sched_eval.override.active != self.config.override.active:
                self.config.override = sched_eval.override
                self.db.save_config(self.config)

            boiler, climate_attrs = parse_boiler_status(
                states_map=states_map, entities=self.config.entities, profile=self.config.profile,
                connection_mode=self.config.ha.connection_mode, gas_service=self.gas_ledger, now_utc=now_utc,
            )
            if self._was_gateway_offline and not boiler.gateway_offline:
                self.fsm.reset_command_cooldown()
                self.reconciler.clear()
            self._was_gateway_offline = boiler.gateway_offline

            frozen_ids = {r.id for r in self.config.entities.rooms if r.enabled and float(sched_eval.room_weights.get(r.id, r.default_weight)) > 0.0} if self._sensor_cohort_frozen else set()
            weighted_temp, slope_c_per_h, rooms = self.fusion.compute(
                now_utc, states_map, self.config.entities.rooms, sched_eval.room_weights, resolved,
                boiler_burning=boiler.burning, flow_temp=boiler.flow_temp, outdoor_temp=outdoor_temp,
                heat_gain=self._rc_heat_gain, loss_u=self._rc_loss_u, dt_seconds=dt_sec, frozen_room_ids=frozen_ids,
            )

            silence_min, all_unavail, all_sim, primary_eids = self.fusion.get_primary_cohort_status(now_utc, rooms)
            boiler_eid = self.config.entities.climate_entity or self.config.entities.flow_temp_number or self.config.entities.flow_temp_sensor
            wd = self.watchdog.evaluate(
                now=now_utc, cfg=self.config.reliability, cohort_silence_min=silence_min,
                all_primary_unavail=all_unavail, all_primary_simulated=all_sim, primary_entities=primary_eids,
                backup_room_names=[r.name for r in rooms if r.active_source == "backup"],
                in_deadband_hold=self.fsm.in_standby, flow_temp=boiler.flow_temp,
                recent_burn_min=self.fsm.get_recent_burn_minutes(now_utc, 30),
                gateway_offline=boiler.gateway_offline, boiler_entity=boiler_eid,
            )
            self._sensor_cohort_frozen = wd.sensor_cohort_frozen
            for r_kind, r_eid in wd.reload_targets:
                try:
                    ok = await self.ha_client.reload_config_entry(r_eid)
                    self.watchdog.mark_reload_executed(now_utc, r_kind, r_eid, ok=ok)
                except Exception as exc:
                    self.watchdog.mark_reload_executed(now_utc, r_kind, r_eid, ok=False, detail=str(exc))
            for a_key, a_title, a_msg, a_cd in wd.alerts:
                await self.notifier.send_rate_limited_alert(
                    self.config.ha, a_key, a_title, a_msg, now_utc, cooldown_minutes=a_cd, background=True
                )

            bed_coast = resolve_next_bedtime_coast_start(now_local, self.config.schedules)
            occ_dec = self.occupancy.evaluate(
                now_utc=now_utc, base_target=sched_eval.target_temp, base_phase=sched_eval.phase,
                base_detail=sched_eval.detail, current_temp=weighted_temp, outdoor_temp=outdoor_temp,
                warmup_rate_c_per_h=resolved.estimated_warmup_rate_c_per_h, cfg=occ_cfg,
                shifts=self._cached_shifts, states_map=states_map,
                last_sync_at=self._last_calendar_sync.astimezone(BEIJING_TZ).isoformat() if self._last_calendar_sync else None,
                sync_error=self._calendar_sync_error, override_active=sched_eval.override.active,
                bedtime_coast_start_utc=bed_coast.astimezone(timezone.utc) if bed_coast else None,
            )
            if occ_dec.trigger_arrival_wake:
                self.fsm.wake_for_override_or_arrival()
            if occ_dec.pending_homekit_sync in ("turn_off", "turn_on"):
                await self._sync_homekit_switches(now_utc, occ_dec.pending_homekit_sync, occ_dec.status.presence_lux_detail)

            # Single authoritative ThermalFSM step
            sensor_lag_min = self.fusion.get_weighted_sensor_lag_minutes(now_utc, rooms)
            primary_candidates = [
                r for r in rooms
                if r.effective_weight > 0.0
                and r.temperature is not None
                and not r.stale
                and not r.open_window
                and not r.spike_rejected
            ]
            primary_room_temp = (
                min(
                    primary_candidates,
                    key=lambda r: (-r.effective_weight, r.temperature if r.temperature is not None else 999.0),
                ).temperature
                if primary_candidates
                else None
            )
            res = self.fsm.evaluate(
                now=now_utc, weighted_temp=weighted_temp, target_temp=occ_dec.effective_target,
                indoor_slope_c_per_h=slope_c_per_h, outdoor_temp=outdoor_temp,
                forecast_temp_2h=self._cached_forecast_2h, resolved=resolved,
                entities=self.config.entities, boiler=boiler, climate_attrs=climate_attrs,
                schedule_phase=occ_dec.effective_phase, occupancy_mode=occ_dec.status.mode,
                coast_floor_temp=sched_eval.coast_floor_temp, sensor_lag_minutes=sensor_lag_min,
                dt_seconds=dt_sec, open_loop_failsafe=wd.open_loop_failsafe,
                failsafe_max_flow_temp=self.config.reliability.failsafe_max_flow_temp,
                weighted_from_simulation=all_sim, approaching_preheat=sched_eval.approaching_preheat,
                arrival_boost_delta_c=occ_cfg.arrival_boost_delta_c,
                primary_room_temp=primary_room_temp,
            )

            if res.breakdown.active_driver_mode == "flow_temp":
                current_gw_target = boiler.flow_setpoint
            elif res.breakdown.active_driver_mode == "heating_curve":
                current_gw_target = boiler.heating_curve
            else:
                current_gw_target = boiler.climate_target_temp
            if self.config.ha.control_mode == "active" and not res.should_send:
                await self._run_reconciler(now_utc, current_gw_target, boiler, res.breakdown.active_driver_mode)

            cmd_sent = False
            if res.should_send and res.command.get("entity_id"):
                cmd_sent = await self._dispatch_boiler_command(now_utc, res.command, current_gw_target, res.breakdown.active_driver_mode, res.status.reason)
                if not cmd_sent and self.config.ha.control_mode == "active":
                    conn_ok = False

            # Strictly unidirectional downstream multi-room fan synergy
            fan_statuses, fan_cmds = self.fans.evaluate_all(
                rooms_cfg=self.config.entities.rooms, room_readings=rooms,
                target_temp=occ_dec.effective_target, now_utc=now_utc, now_local=now_local,
                thermal_state=res.status.state, schedule_phase=occ_dec.effective_phase,
                occupancy_mode=occ_dec.status.mode, boiler=boiler, resolved=resolved,
                states_map=states_map, control_mode=self.config.ha.control_mode,
            )
            for fc in fan_cmds:
                dispatched_ok = await self._dispatch_fan_command(now_utc, fc)
                if dispatched_ok:
                    cmd_ts_iso = now_utc.isoformat()
                    for fst in fan_statuses:
                        if fst.room_id == fc["room_id"]:
                            fst.fan_on = bool(fc["desired_on"])
                            fst.last_command_at = cmd_ts_iso
                    for rd in rooms:
                        if rd.id == fc["room_id"] and rd.fan_status is not None:
                            rd.fan_status.fan_on = bool(fc["desired_on"])
                            rd.fan_status.last_command_at = cmd_ts_iso

            persisted_tel = False
            if force_telemetry or self._last_telemetry_persist is None or (now_utc - self._last_telemetry_persist) >= timedelta(minutes=5):
                q_flags = [f for f, cond in (("simulated", any(r.simulated for r in rooms)), ("open_window", any(r.open_window for r in rooms)), ("spike", any(r.spike_rejected for r in rooms)), ("gateway_offline", boiler.gateway_offline)) if cond]
                self.db.insert_telemetry(
                    ts=now_utc.isoformat(), outdoor_temp=outdoor_temp, forecast_temp_2h=self._cached_forecast_2h,
                    weighted_temp=weighted_temp, target_temp=occ_dec.effective_target, indoor_slope_c_per_h=slope_c_per_h,
                    flow_temp=boiler.flow_temp, return_temp=boiler.return_temp, boiler_burning=boiler.burning,
                    active_driver_mode=res.breakdown.active_driver_mode, recommended_output=res.breakdown.recommended_command_value,
                    applied_output=self._last_applied_output, control_mode=self.config.ha.control_mode,
                    room_temps={r.id: r.temperature for r in rooms}, guard_reason=res.status.reason,
                    data_quality=",".join(q_flags) if q_flags else "clean", gas_today_kwh=boiler.gas_today_kwh,
                    dhw_active=boiler.dhw_active, commute_state=occ_dec.status.mode,
                    thermal_state=res.status.state, schedule_phase=occ_dec.effective_phase,
                    occupancy_mode=occ_dec.status.mode, fan_active_count=sum(1 for f in fan_statuses if f.fan_on),
                )
                self._last_telemetry_persist = now_utc
                persisted_tel = True

            if cmd_sent or persisted_tel:
                self._persist_runtime_state(now_utc)
            if self._last_learning_run is None:
                self._last_learning_run = now_utc
            elif (now_utc - self._last_learning_run) >= timedelta(hours=24):
                snap_learn = self.run_learning(apply_changes=self.config.profile.auto_apply_learning)
                self._rc_heat_gain, self._rc_loss_u = snap_learn.estimated_heat_gain, snap_learn.estimated_loss_u
                self._last_learning_run = now_utc
            if self._last_prune_at is None or (now_utc - self._last_prune_at) >= timedelta(hours=24):
                self.db.prune_old_records(resolved.retention_days)
                self._last_prune_at = now_utc

            await self.notifier.process_notifications(
                self.config.ha, now_utc, rooms, res.status, boiler, occ_dec.status.calendar_warning, background=True
            )
            if self.heartbeat.should_publish(now_utc, self.config.reliability.heartbeat_enabled, res.status.state, wd.degraded_mode, self._last_applied_output):
                if await self.ha_client.publish_sensor_state(self.heartbeat.ENTITY_ID, now_utc.isoformat(), {"friendly_name": "SmartHeat 运行心跳", "device_class": "timestamp", "control_mode": self.config.ha.control_mode, "thermal_state": res.status.state, "degraded_mode": wd.degraded_mode, "applied_output": self._last_applied_output, "weighted_temp": weighted_temp}):
                    self.heartbeat.mark_sent(now_utc, res.status.state, wd.degraded_mode, self._last_applied_output)

            sim_rooms = [r for r in rooms if r.simulated]
            snapshot = ControlSnapshot(
                timestamp=now_utc.isoformat(), connection_mode=self.config.ha.connection_mode,
                connection_ok=conn_ok, connection_message=conn_msg, control_mode=self.config.ha.control_mode,
                supervisor_detected=is_supervisor_env(), active_schedule_name=sched_eval.schedule_name,
                schedule_phase=occ_dec.effective_phase, schedule_phase_detail=occ_dec.effective_detail,
                manual_override=sched_eval.override, weighted_temp=weighted_temp,
                target_temp=occ_dec.effective_target, indoor_slope_c_per_h=slope_c_per_h,
                outdoor_temp=outdoor_temp, forecast_temp_2h=self._cached_forecast_2h, rooms=rooms,
                boiler=boiler, strategy=res.breakdown, thermal=res.status, resolved_profile=resolved,
                last_applied_output=self._last_applied_output, last_applied_at=self._last_applied_at,
                sensor_fallback_active=bool(sim_rooms),
                sensor_fallback_message=f"传感器掉线（{'、'.join(r.name for r in sim_rooms)}），已启用曲线模拟" if sim_rooms else "",
                occupancy_status=occ_dec.status,
                gas_billing_summary=build_gas_billing_summary(self.config.gas_billing, boiler, now_utc.astimezone(BEIJING_TZ)),
                reliability=self.watchdog.build_status(now_utc, wd, silence_min, self.reconciler.is_pending, self.reconciler.retries_today, self.heartbeat.last_sent_iso),
                fans=fan_statuses, thermal_model={"heat_gain": round(self._rc_heat_gain, 5), "loss_u": round(self._rc_loss_u, 5)},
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

    async def _sync_homekit_switches(self, now_utc: datetime, action: str, detail: str) -> None:
        for ib_eid in [e for e in (self.config.occupancy.home_occupancy_entities or []) if e.startswith("input_boolean.")]:
            if self.config.ha.control_mode == "active":
                try:
                    await self.ha_client.call_service("input_boolean", action, {"entity_id": ib_eid})
                    self.db.insert_action(now_utc.isoformat(), "active", "presence_sync", ib_eid, f"input_boolean.{action}", {"entity_id": ib_eid}, True, detail)
                except Exception as exc:
                    self.db.insert_action(now_utc.isoformat(), "active", "presence_sync", ib_eid, f"input_boolean.{action}", {"entity_id": ib_eid}, False, f"同步失败: {exc}")
            else:
                self.db.insert_action(now_utc.isoformat(), "shadow", "presence_sync", ib_eid, f"input_boolean.{action}", {"entity_id": ib_eid}, False, f"[观察模式未写回] {detail}")

    async def _run_reconciler(self, now_utc: datetime, actual_val: Optional[float], boiler: BoilerStatus, driver_mode: str) -> None:
        rec = self.reconciler.check(now_utc, actual_val, self.config.reliability.command_reconcile_enabled, boiler.burning, boiler.dhw_active, boiler.gateway_offline, bool(boiler.s08_lockout or boiler.burn_status_code in (7, 8)))
        if rec.action == "retry" and rec.command and rec.command.get("entity_id"):
            try:
                await self.ha_client.call_service(rec.command["domain"], rec.command["service"], rec.command["payload"])
                self.watchdog.record_event(now_utc, "reconcile_retry", rec.command["entity_id"], rec.message, ok=True)
                self.db.insert_action(now_utc.isoformat(), "active", driver_mode, rec.command["entity_id"], f"{rec.command['domain']}.{rec.command['service']}", rec.command["payload"], True, rec.message)
            except Exception as exc:
                self.watchdog.record_event(now_utc, "reconcile_failed", rec.command["entity_id"], f"补发失败: {exc}", ok=False)
        elif rec.action == "external_override":
            self.watchdog.record_event(now_utc, "reconcile_external", "", rec.message, ok=True)
        elif rec.action == "failed":
            self.watchdog.record_event(now_utc, "reconcile_failed", "", rec.message, ok=False)
            await self.notifier.send_rate_limited_alert(
                self.config.ha, "command_reconcile_failed", "威能智能供暖：水温指令未生效", rec.message, now_utc, cooldown_minutes=60, background=True
            )

    async def _dispatch_boiler_command(self, now_utc: datetime, cmd: Dict[str, Any], prev_gw: Optional[float], driver_mode: str, reason: str) -> bool:
        val = float(cmd["value"])
        if self.config.ha.control_mode == "active":
            try:
                await self.ha_client.call_service(cmd["domain"], cmd["service"], cmd["payload"])
                self.fsm.mark_command_sent(now_utc, val)
                if self.config.reliability.command_reconcile_enabled:
                    self.reconciler.record_dispatch(now_utc, prev_gw, val, cmd)
                self._last_applied_output, self._last_applied_at = val, now_utc.isoformat()
                self.db.insert_action(now_utc.isoformat(), "active", driver_mode, cmd["entity_id"], f"{cmd['domain']}.{cmd['service']}", cmd["payload"], True, reason)
                return True
            except Exception as exc:
                self.db.insert_action(now_utc.isoformat(), "active", driver_mode, cmd["entity_id"], f"{cmd['domain']}.{cmd['service']}", cmd["payload"], False, f"下发失败: {exc}")
                return False
        self.fsm.mark_command_sent(now_utc, val)
        self.db.insert_action(now_utc.isoformat(), "shadow", driver_mode, cmd["entity_id"], f"{cmd['domain']}.{cmd['service']}", cmd["payload"], False, f"[观察模式未下发] {reason}")
        return True

    async def _dispatch_fan_command(self, now_utc: datetime, fc: Dict[str, Any]) -> bool:
        unit = self.fans.get_unit(fc["room_id"])
        if self.config.ha.control_mode == "active":
            try:
                await self.ha_client.call_service(fc["domain"], fc["service"], fc["payload"])
                unit.mark_dispatched(now_utc, bool(fc["desired_on"]), int(fc["target_speed_pct"]), bool(fc["is_gear_change"]))
                self.db.insert_action(now_utc.isoformat(), "active", "radiator_fan", fc["entity_id"], f"{fc['domain']}.{fc['service']}", fc["payload"], True, fc["reason"])
                return True
            except Exception as exc:
                self.db.insert_action(now_utc.isoformat(), "active", "radiator_fan", fc["entity_id"], f"{fc['domain']}.{fc['service']}", fc["payload"], False, f"风扇指令失败: {exc}")
                return False
        else:
            unit.mark_shadow_logged(now_utc, bool(fc["desired_on"]), int(fc["target_speed_pct"]))
            self.db.insert_action(now_utc.isoformat(), "shadow", "radiator_fan", fc["entity_id"], f"{fc['domain']}.{fc['service']}", fc["payload"], False, f"[观察模式未下发] {fc['reason']}")
            return False

    # --- Public API service methods ---
    def get_latest_snapshot(self) -> Optional[ControlSnapshot]:
        return self._latest_snapshot

    async def list_notify_services(self) -> List[str]:
        return await self.ha_client.list_notify_services()

    async def send_test_notification(self) -> Dict[str, Any]:
        if not self.config.ha.notify_service:
            return {"ok": False, "message": "请先选择或填写 Home Assistant 通知服务"}
        try:
            await self.ha_client.send_notification(self.config.ha.notify_service, "威能智能供暖 · 通知测试", f"V{APP_VERSION} 通知链路测试成功。")
            return {"ok": True, "message": f"已向 {self.config.ha.notify_service} 发送测试通知"}
        except Exception as exc:
            return {"ok": False, "message": f"发送失败: {sanitize_sensitive_text(str(exc))}"}

    async def test_ha_connection(self, candidate: Optional[HAConfig] = None) -> Dict[str, Any]:
        if candidate is not None:
            cand = candidate.model_copy(deep=True)
            cand_token = (cand.ha_token or "").strip()
            existing_token = (self.config.ha.ha_token or "").strip()
            if cand_token == "" and (cand.ha_token_configured or existing_token):
                cand.ha_token = self.config.ha.ha_token
                cand.ha_token_configured = bool(existing_token)
            tmp = HAClient(cand, clock=self.clock)
            try:
                res = await tmp.test_connection()
            finally:
                await tmp.close()
        else:
            res = await self.ha_client.test_connection()
        if isinstance(res, dict):
            tok = (self.config.ha.ha_token or "").strip()
            cand_tok = (candidate.ha_token or "").strip() if candidate is not None else ""
            cleaned: Dict[str, Any] = {}
            for k, v in res.items():
                if isinstance(v, str):
                    sv = sanitize_sensitive_text(v)
                    for secret in (tok, cand_tok):
                        if secret:
                            sv = sv.replace(secret, "<redacted>")
                    cleaned[k] = sv
                else:
                    cleaned[k] = v
            return cleaned
        return res

    async def scan_ha_entities(self) -> DiscoveredEntities:
        return scan_entities(await self.ha_client.get_states(force_refresh=True))

    async def update_ha_config(self, ha_cfg: HAConfig) -> AppConfig:
        async with self._get_step_lock():
            prev_mode, prev_ctrl = self.config.ha.connection_mode, self.config.ha.control_mode
            new_cfg = ha_cfg.model_copy(deep=True)
            incoming_token = (new_cfg.ha_token or "").strip()
            existing_token = (self.config.ha.ha_token or "").strip()
            if incoming_token == "" and new_cfg.ha_token_configured:
                new_cfg.ha_token = self.config.ha.ha_token
                new_cfg.ha_token_configured = bool(existing_token)
            elif incoming_token != "":
                new_cfg.ha_token_configured = True
            else:
                new_cfg.ha_token = ""
                new_cfg.ha_token_configured = False
            self.config.ha = new_cfg
            self.ha_client.update_config(new_cfg)
            if prev_mode != "ha" and new_cfg.connection_mode == "ha":
                self.db.clear_demo_data()
            if prev_ctrl != "active" and new_cfg.control_mode == "active":
                self.fsm.reset_command_cooldown()
            self.db.save_config(self.config)
            self._last_forecast_fetch = None
            self._forecast_retry_after = None
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def _best_effort_stop_fan(self, eid: Optional[str], reason: str) -> None:
        clean = (eid or "").strip()
        if not clean:
            return
        cmd = build_fan_service_call(clean, False, 0, None, False)
        ts = self.clock.now_utc().isoformat()
        try:
            await self.ha_client.call_service(cmd["domain"], cmd["service"], cmd["payload"])
            self.db.insert_action(ts, self.config.ha.control_mode, "radiator_fan", clean, f"{cmd['domain']}.{cmd['service']}", cmd["payload"], True, reason)
        except Exception as exc:
            self.db.insert_action(ts, self.config.ha.control_mode, "radiator_fan", clean, f"{cmd['domain']}.{cmd['service']}", cmd["payload"], False, f"{reason}（失败: {sanitize_sensitive_text(str(exc))}）")

    async def update_entities(self, entities: EntityBinding) -> AppConfig:
        async with self._get_step_lock():
            prev_rooms = {r.id: r for r in self.config.entities.rooms}
            new_rooms = {r.id: r for r in entities.rooms}
            for rid, old_r in prev_rooms.items():
                new_r = new_rooms.get(rid)
                if new_r is None or old_r.temp_entity != new_r.temp_entity:
                    self.fusion.clear_room_cache(rid)
                old_fid = (old_r.fan.fan_entity or "").strip() or None
                new_fid = ((new_r.fan.fan_entity or "").strip() or None) if new_r else None
                if old_r.fan.enabled and old_fid and (new_r is None or not new_r.fan.enabled or new_fid != old_fid):
                    self.fans.reset_room(rid)
                    if self.config.ha.control_mode == "active":
                        await self._best_effort_stop_fan(old_fid, f"{old_r.name}风扇停用或换绑，自动停风")
            self.config.entities = entities
            enabled_rooms = [r for r in entities.rooms if r.enabled]
            for blk in self.config.schedules:
                blk.room_weights = {k: v for k, v in blk.room_weights.items() if k in new_rooms}
                if enabled_rooms and not any(k in {r.id for r in enabled_rooms} and float(blk.room_weights.get(k, 0) or 0) > 0 for k in blk.room_weights):
                    tot = sum(max(0.0, r.default_weight) for r in enabled_rooms)
                    blk.room_weights = {r.id: round((r.default_weight / tot) if tot > 0 else (1.0 / len(enabled_rooms)), 2) for r in enabled_rooms}
            self.db.save_config(self.config)
            self._weekly_forecast_cache = None
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def update_schedules(self, schedules: List[ScheduleBlock]) -> AppConfig:
        async with self._get_step_lock():
            self.config.schedules = schedules
            self.db.save_config(self.config)
            self._weekly_forecast_cache = None
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def _update_profile_locked(self, profile: HeatingSystemProfile) -> AppConfig:
        self.config.profile = profile
        self.fsm.sync_strategy(profile.boiler_type)
        self.fsm.reset_command_cooldown()
        self.db.save_config(self.config)
        self.db.save_params_updated_at(self.clock.now_utc().isoformat())
        self._weekly_forecast_cache = None
        await self._step_once_locked(force_telemetry=False)
        return self.config

    async def update_profile(self, profile: HeatingSystemProfile) -> AppConfig:
        async with self._get_step_lock():
            return await self._update_profile_locked(profile)

    async def reset_expert_overrides(self) -> AppConfig:
        async with self._get_step_lock():
            reset_prof = self.config.profile.model_copy(
                update={"expert_overrides": type(self.config.profile.expert_overrides)()}
            )
            return await self._update_profile_locked(reset_prof)

    async def set_override(self, active: bool, target_temp: float, duration_minutes: int, reason: str) -> AppConfig:
        async with self._get_step_lock():
            self.config.override = ManualOverride(active=False) if not active else ManualOverride(
                active=True, target_temp=target_temp,
                expires_at=(self.clock.now_utc() + timedelta(minutes=duration_minutes)).isoformat(),
                reason=reason,
            )
            self.db.save_config(self.config)
            self.fsm.wake_for_override_or_arrival()
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def control_dhw(self, operation_mode: Optional[str] = None, temperature: Optional[float] = None) -> ControlSnapshot:
        async with self._get_step_lock():
            wh_eid = self.config.entities.water_heater_entity or (self._latest_snapshot.boiler.water_heater_entity if self._latest_snapshot else None)
            d_min = self._latest_snapshot.boiler.dhw_min_temp if self._latest_snapshot else 35.0
            d_max = self._latest_snapshot.boiler.dhw_max_temp if self._latest_snapshot else 65.0
            if not wh_eid:
                cands = sorted((s["entity_id"] for s in await self.ha_client.get_states() if str(s.get("entity_id", "")).startswith("water_heater.")), key=lambda e: (0 if "vaillant" in e.lower() else 1, e))
                wh_eid = cands[0] if cands else None
            if not wh_eid:
                raise ValueError("未发现威能生活热水控制实体（water_heater.*）")
            now_iso = self.clock.now_utc().isoformat()
            if operation_mode is not None:
                payload = {"entity_id": wh_eid, "operation_mode": operation_mode}
                await self.ha_client.call_service("water_heater", "set_operation_mode", payload)
                self.db.insert_action(now_iso, self.config.ha.control_mode, "dhw", wh_eid, "water_heater.set_operation_mode", payload, True, f"切换生活热水为 {operation_mode}")
            if temperature is not None:
                clamped = round(max(d_min, min(d_max, float(temperature))) * 2.0) / 2.0
                payload = {"entity_id": wh_eid, "temperature": clamped}
                await self.ha_client.call_service("water_heater", "set_temperature", payload)
                self.db.insert_action(now_iso, self.config.ha.control_mode, "dhw", wh_eid, "water_heater.set_temperature", payload, True, f"设置生活热水目标 {clamped:.1f}°C")
            return await self._step_once_locked(force_telemetry=False)

    async def get_weekly_forecast(self, force: bool = False) -> WeatherForecastResponse:
        now_utc = self.clock.now_utc()
        if not force and self._weekly_forecast_cache and self._weekly_forecast_at and (now_utc - self._weekly_forecast_at) < timedelta(minutes=30):
            return self._weekly_forecast_cache
        entity = self.config.entities.weather_entity
        if not entity:
            return WeatherForecastResponse(available=False, message="未绑定天气预报实体", updated_at=now_utc.isoformat())
        try:
            raw, source = await self.ha_client.get_forecast_list(entity)
            if not raw or not source:
                return WeatherForecastResponse(available=False, message="天气实体未返回预报数据", weather_entity=entity, updated_at=now_utc.isoformat())
            now_bj = now_utc.astimezone(BEIJING_TZ)
            today_iso = now_bj.strftime("%Y-%m-%d")
            days_raw = aggregate_forecast_to_days(raw, source, now_bj.date(), max_days=7)
            factor = max(0.0, float(self.config.profile.gas_calibration_factor or 1.0))
            ledger = self.gas_ledger.ch_ledger or {}
            daily_raw = dict(ledger.get("daily_raw") or {})
            started = dict(ledger.get("day_started_at") or {})
            daily_m3 = {d: float(v) * factor / 10.0 for d, v in daily_raw.items() if d != today_iso and BeijingGasLedgerService.is_full_beijing_day(started.get(d))}
            k, basis = fit_gas_coefficient(daily_m3, self.db.query_daily_climate(days=15), exclude_day=today_iso)
            days = [WeatherForecastDay(**r, target_avg=(ta := schedule_daily_mean_target(self.config.schedules, int(r["weekday"]))), est_gas_m3=estimate_day_gas(k, ta, r.get("temp_mean")), is_today=(r["date"] == today_iso), actual_gas_m3=round(float(daily_raw[today_iso]) * factor / 10.0, 2) if (r["date"] == today_iso and today_iso in daily_raw) else None) for r in days_raw]
            ests = [d.est_gas_m3 for d in days if d.est_gas_m3 is not None]
            resp = WeatherForecastResponse(available=bool(days), source=source, weather_entity=entity, days=days, gas_k_m3_per_cday=k, gas_basis_days=basis, week_total_m3=round(sum(ests), 1) if (k is not None and ests) else None, updated_at=now_utc.isoformat())
            self._weekly_forecast_cache, self._weekly_forecast_at = resp, now_utc
            return resp
        except Exception as exc:
            err_msg = sanitize_sensitive_text(str(exc))[:200]
            if self._weekly_forecast_cache is not None:
                cached = self._weekly_forecast_cache.model_copy(deep=True)
                cached.message = f"获取最新预报失败，已保留缓存数据: {err_msg}"
                return cached
            return WeatherForecastResponse(available=False, message=f"获取天气预报失败: {err_msg}", weather_entity=entity, updated_at=now_utc.isoformat())

    def run_learning(self, apply_changes: Optional[bool] = None) -> LearningSnapshot:
        eff_apply = self.config.profile.auto_apply_learning if apply_changes is None else bool(apply_changes)
        snap, updated = self.learner.run_review(self.config.profile, hours=24, apply_changes=eff_apply, since_ts=self.db.load_params_updated_at())
        self._rc_heat_gain, self._rc_loss_u = snap.estimated_heat_gain, snap.estimated_loss_u
        if eff_apply and snap.status == "applied":
            self.config.profile = updated
            self.db.save_config(self.config)
            self.db.save_params_updated_at(self.clock.now_utc().isoformat())
        return snap

    def apply_learning(self, snapshot_id: int) -> Optional[HeatingSystemProfile]:
        snap = self.db.get_learning_snapshot(snapshot_id)
        if snap is None:
            return None
        self.config.profile = self.learner.apply_param_dict(self.config.profile, snap.new_params)
        self.db.save_config(self.config)
        self.db.save_params_updated_at(self.clock.now_utc().isoformat())
        self.db.update_learning_status(snapshot_id, applied=True, status="applied")
        return self.config.profile

    def dismiss_learning(self, snapshot_id: int) -> bool:
        if self.db.get_learning_snapshot(snapshot_id) is None:
            return False
        self.db.update_learning_status(snapshot_id, applied=False, status="dismissed")
        return True

    def rollback_learning(self, snapshot_id: int) -> Optional[HeatingSystemProfile]:
        snap = self.db.get_learning_snapshot(snapshot_id)
        if snap is None:
            return None
        self.config.profile = self.learner.apply_param_dict(self.config.profile, snap.old_params)
        self.db.save_config(self.config)
        self.db.save_params_updated_at(self.clock.now_utc().isoformat())
        self.db.update_learning_status(snapshot_id, applied=False, status="rolled_back")
        return self.config.profile

    async def _sync_calendar_internal(self, now_utc: datetime) -> None:
        occ = self.config.occupancy
        try:
            text = await fetch_ics_text(occ.ics_url, now_utc=now_utc, demo_mode=(self.config.ha.connection_mode == "demo"))
            self._cached_shifts = parse_ics_shifts(text, occ.work_keywords, now_utc, occ.commute_minutes, occ.leave_early_minutes)
            self._calendar_sync_error = None
            self.db.save_offline_cache("shifts", {"synced_at": now_utc.isoformat(), "shifts": [s.model_dump() for s in self._cached_shifts]})
        except Exception as exc:
            self._calendar_sync_error = sanitize_sensitive_text(str(exc))[:240]
        self._last_calendar_sync = now_utc

    async def update_occupancy(self, occupancy: OccupancyConfig) -> AppConfig:
        async with self._get_step_lock():
            new_occ = occupancy.model_copy(deep=True)
            incoming_url = (new_occ.ics_url or "").strip()
            existing_url = (self.config.occupancy.ics_url or "").strip()
            if incoming_url == "" and new_occ.ics_url_configured:
                new_occ.ics_url = self.config.occupancy.ics_url
                new_occ.ics_url_configured = bool(existing_url)
            elif incoming_url != "":
                new_occ.ics_url_configured = True
            else:
                new_occ.ics_url = ""
                new_occ.ics_url_configured = False
            self.config.occupancy = new_occ
            self.db.save_config(self.config)
            self._last_calendar_sync = None
            if new_occ.enabled and (new_occ.ics_url.strip() or self.config.ha.connection_mode == "demo"):
                await self._sync_calendar_internal(self.clock.now_utc())
            else:
                self._cached_shifts, self._calendar_sync_error = [], None
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def sync_work_calendar(self) -> ControlSnapshot:
        async with self._get_step_lock():
            await self._sync_calendar_internal(self.clock.now_utc())
            return await self._step_once_locked(force_telemetry=False)

    async def trigger_coming_home(self) -> ControlSnapshot:
        async with self._get_step_lock():
            self.occupancy.trigger_coming_home(self.clock.now_utc(), self.config.occupancy.arrival_boost_minutes)
            self.fsm.wake_for_override_or_arrival()
            return await self._step_once_locked(force_telemetry=False)

    async def cancel_arrival_boost(self) -> ControlSnapshot:
        async with self._get_step_lock():
            self.occupancy.cancel_arrival_boost()
            self.fsm.reset_command_cooldown()
            return await self._step_once_locked(force_telemetry=False)

    async def update_gas_billing(self, gas_billing: GasBillingConfig) -> AppConfig:
        async with self._get_step_lock():
            boiler = self._latest_snapshot.boiler if self._latest_snapshot else BoilerStatus()
            self.config.gas_billing = anchor_gas_billing_config(gas_billing, self.config.gas_billing, boiler, self.clock.now_beijing())
            self.db.save_config(self.config)
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def update_reliability_config(self, reliability: ReliabilityConfig) -> AppConfig:
        async with self._get_step_lock():
            self.config.reliability = reliability
            self.db.save_config(self.config)
            await self._step_once_locked(force_telemetry=False)
            return self.config

    async def test_room_fan(self, req: FanTestRequest) -> Dict[str, Any]:
        async with self._get_step_lock():
            room = next((r for r in self.config.entities.rooms if r.id == req.room_id), None) if req.room_id else None
            if room is None:
                room = next((r for r in self.config.entities.rooms if r.fan.fan_entity), None) or (self.config.entities.rooms[0] if self.config.entities.rooms else None)
            rid = room.id if room else (req.room_id or "default")
            eid = ((req.fan_entity or (room.fan.fan_entity if room else None)) or "").strip()
            if not eid:
                return {"ok": False, "message": "请先选择或填写风扇实体 ID"}
            prev_t = self._fan_test_tasks.pop(rid, None)
            if prev_t and not prev_t.done():
                prev_t.cancel()
            unit = self.fans.get_unit(rid)
            if req.action == "stop":
                unit.stop_test()
                await self._best_effort_stop_fan(eid, "手动点击立即停风")
                await self._step_once_locked(force_telemetry=False)
                return {"ok": True, "action": "stop", "entity_id": eid, "message": f"已向 {eid} 下发停风指令"}
            states_map = await self.ha_client.get_states_map()
            _avail, actual_on, _pct, attrs = parse_fan_actual_state(states_map.get(eid))
            req_pct = req.speed_pct if req.speed_pct is not None else (room.fan.boost_speed_pct if room else 50)
            snapped, gear_label, step, supports_pct = snap_fan_speed(req_pct, attrs, eid.split(".", 1)[0] if "." in eid else "fan")
            cmd = build_fan_service_call(eid, True, snapped, actual_on, supports_pct)
            dur = max(5, min(60, int(req.duration_sec)))
            now_utc = self.clock.now_utc()
            try:
                await self.ha_client.call_service(cmd["domain"], cmd["service"], cmd["payload"])
            except Exception as exc:
                return {"ok": False, "action": "start", "entity_id": eid, "message": f"试转失败: {sanitize_sensitive_text(str(exc))}"}
            unit.start_test(now_utc, eid, snapped, dur)
            unit.mark_dispatched(now_utc, True, snapped, False)
            self.db.insert_action(now_utc.isoformat(), self.config.ha.control_mode, "radiator_fan", eid, f"{cmd['domain']}.{cmd['service']}", cmd["payload"], True, f"手动试转：{gear_label}（{dur}s）")
            async def _auto_stop() -> None:
                try:
                    await asyncio.sleep(dur)
                    unit.stop_test()
                    latest_room = next((r for r in self.config.entities.rooms if r.id == rid), None)
                    latest_fid = ((latest_room.fan.fan_entity or "").strip() if latest_room else "")
                    still_managed_active = bool(
                        latest_room
                        and latest_room.enabled
                        and latest_room.fan.enabled
                        and latest_fid == eid
                        and self.config.ha.control_mode == "active"
                    )
                    if not still_managed_active:
                        await self._best_effort_stop_fan(eid, "试转自检结束，自动停风")
                    await self.step_once(force_telemetry=False)
                except asyncio.CancelledError:
                    pass
            self._fan_test_tasks[rid] = asyncio.create_task(_auto_stop())
            await self._step_once_locked(force_telemetry=False)
            return {"ok": True, "action": "start", "entity_id": eid, "speed_pct": snapped, "gear_label": gear_label, "percentage_step": step, "duration_sec": dur, "message": f"已启动试转：{gear_label}（{dur} 秒后自动恢复）"}

    def run_replay(self, req: ReplayRequest) -> ReplayReport:
        rows = self.db.query_telemetry(hours=req.hours)
        return ThermalReplayEngine.compare_telemetry(
            rows=rows, baseline_profile=self.config.profile, candidate_profile=req.candidate_profile,
            heat_gain=self._rc_heat_gain, loss_u=self._rc_loss_u, hours=float(req.hours),
        )

    async def trigger_manual_reload(self, target: str) -> Dict[str, Any]:
        async with self._get_step_lock():
            now_utc = self.clock.now_utc()
            if target == "boiler":
                eid, kind = (self.config.entities.climate_entity or self.config.entities.flow_temp_number or self.config.entities.flow_temp_sensor), "boiler"
            else:
                p = [r for r in self.config.entities.rooms if r.enabled and r.default_weight > 0] or [r for r in self.config.entities.rooms if r.enabled]
                eid, kind = (p[0].temp_entity if p else None), "sensors"
            if not eid:
                return {"ok": False, "message": "未找到可重载的目标实体"}
            try:
                ok = await self.ha_client.reload_config_entry(eid)
                self.watchdog.mark_reload_executed(now_utc, kind, eid, ok=ok, detail=f"手动触发重载（{eid}）")  # type: ignore[arg-type]
                self._persist_runtime_state(now_utc)
                return {"ok": ok, "entity_id": eid, "message": f"已向 HA 发送重载指令（{eid}）"}
            except Exception as exc:
                msg = sanitize_sensitive_text(str(exc))
                self.watchdog.mark_reload_executed(now_utc, kind, eid, ok=False, detail=f"手动重载失败: {msg}")  # type: ignore[arg-type]
                return {"ok": False, "entity_id": eid, "message": f"重载调用失败: {msg}"}

    def get_ha_watchdog_blueprint(self) -> Dict[str, Any]:
        mode = self._latest_snapshot.strategy.active_driver_mode if self._latest_snapshot else "flow_temp"
        ctrl = self.config.entities.flow_temp_number if (mode == "flow_temp" and self.config.entities.flow_temp_number) else self.config.entities.climate_entity
        return {"entity_id": self.heartbeat.ENTITY_ID, "control_entity": ctrl, "safe_flow_temp": self.config.reliability.failsafe_standby_temp, "yaml": build_ha_watchdog_blueprint_yaml(ctrl, mode, self.config.ha.notify_service, self.config.reliability.failsafe_standby_temp)}

    def get_hydronic_balance(self, hours: int = 72) -> HydronicBalanceReport:
        clamped_hours = max(6, min(168, hours))
        return analyze_hydronic_balance(
            self.db.query_telemetry(hours=clamped_hours),
            self.config.entities.rooms,
            self.config.schedules,
            window_hours=clamped_hours,
        )
