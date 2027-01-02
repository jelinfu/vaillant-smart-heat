"""Control-loop, physics strategy, parser, learner, replay, and hydronic hardening tests (V5.1)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

from app.boiler_parser import is_boiler_entity_in_scope, parse_boiler_status
from app.boiler_strategy import build_boiler_strategy, resolve_control_profile
from app.clock import BEIJING_TZ, VirtualClock
from app.database import Database
from app.engine import HeatingEngine
from app.fan_synergy import RoomFanUnit
from app.gas_ledger import BeijingGasLedgerService
from app.hydronic import analyze_hydronic_balance
from app.learner import SelfLearningEngine
from app.models import (
    BoilerStatus,
    EntityBinding,
    FanTestRequest,
    HAConfig,
    HeatingSystemProfile,
    OccupancyConfig,
    RoomFanConfig,
    RoomSensorConfig,
    ScheduleBlock,
)
from app.replay import ReplayStepInput, ThermalReplayEngine
from app.thermal_fsm import ThermalFSM


# ---------------------------------------------------------------------------
# 1. P1-3: NaN / Inf / bool safety across parser, strategy, and FSM
# ---------------------------------------------------------------------------


def test_boiler_parser_handles_nan_inf_and_negative_pressure(tmp_path: Path):
    now = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    db = Database(tmp_path / "parser_nan.db", clock=VirtualClock(now))
    gas = BeijingGasLedgerService(db)
    entities = EntityBinding(
        climate_entity="climate.vaillant_ch",
        flow_temp_sensor="sensor.vaillant_flow_temp",
        return_temp_sensor="sensor.vaillant_return_temp",
        pressure_sensor="sensor.vaillant_pressure",
        flame_sensor="sensor.vaillant_burn_status",
    )
    states = {
        "climate.vaillant_ch": {
            "entity_id": "climate.vaillant_ch",
            "state": "heat",
            "attributes": {"min_temp": 30, "max_temp": 75, "temperature": "nan", "current_temperature": "inf"},
        },
        "sensor.vaillant_flow_temp": {"entity_id": "sensor.vaillant_flow_temp", "state": "nan", "attributes": {}},
        "sensor.vaillant_return_temp": {"entity_id": "sensor.vaillant_return_temp", "state": "-inf", "attributes": {}},
        "sensor.vaillant_pressure": {"entity_id": "sensor.vaillant_pressure", "state": "-0.5", "attributes": {}},
        "sensor.vaillant_burn_status": {"entity_id": "sensor.vaillant_burn_status", "state": "nan", "attributes": {}},
        "sensor.vaillant_fan_speed": {"entity_id": "sensor.vaillant_fan_speed", "state": "inf", "attributes": {}},
        "sensor.vaillant_wi_fi_rssi": {"entity_id": "sensor.vaillant_wi_fi_rssi", "state": "Infinity", "attributes": {}},
        "sensor.vaillant_fault_list": {"entity_id": "sensor.vaillant_fault_list", "state": "nan", "attributes": {}},
        "sensor.vaillant_gateway_fault_list": {"entity_id": "sensor.vaillant_gateway_fault_list", "state": True, "attributes": {}},
        "sensor.vaillant_ch_start_times": {"entity_id": "sensor.vaillant_ch_start_times", "state": False, "attributes": {}},
    }
    boiler, _ = parse_boiler_status(
        states_map=states,
        entities=entities,
        profile=HeatingSystemProfile(),
        connection_mode="ha",
        gas_service=gas,
        now_utc=now,
    )
    assert boiler.flow_temp is None
    assert boiler.return_temp is None
    assert boiler.pressure_bar is None
    assert boiler.need_refill_water is False
    assert boiler.burn_status_code is None
    assert boiler.fan_speed is None
    assert boiler.wifi_rssi is None
    assert boiler.boiler_faults == []
    assert boiler.gateway_faults == []
    assert boiler.ch_start_count is None
    assert boiler.climate_target_temp is None
    assert boiler.climate_current_temp is None
    db.close()


def test_strategy_and_fsm_reject_nan_inf_without_max_flow_saturation():
    resolved = resolve_control_profile(HeatingSystemProfile(boiler_type="standard_radiator", comfort_preset="balanced"))
    entities = EntityBinding(climate_entity="climate.vaillant_ch")
    attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    strat = build_boiler_strategy("standard_radiator")

    # restore_integral must reject NaN, Inf, and bool
    for bad in (float("nan"), float("inf"), float("-inf"), True):  # type: ignore[arg-type]
        strat.restore_integral(bad)
        assert strat.export_integral() == 0.0

    # compute with NaN / Inf inputs must stay finite and not saturate to max_flow_temp
    bd, cmd = strat.compute(
        thermal_state="active_burn",
        weighted_temp=float("nan"),
        target_temp=float("nan"),
        indoor_slope_c_per_h=float("inf"),
        outdoor_temp=float("nan"),
        forecast_temp_2h=float("-inf"),
        resolved=resolved,
        entities=entities,
        boiler=BoilerStatus(burning=False, flow_temp=float("nan"), climate_current_temp=float("nan")),
        climate_attrs=attrs,
        dt_seconds=float("nan"),
        stall_escalation_bias_c=float("inf"),
        arrival_boost_delta_c=float("nan"),
    )
    assert math.isfinite(bd.desired_flow_temp)
    assert math.isfinite(bd.i_term)
    assert math.isfinite(float(cmd["value"]))
    assert math.isfinite(strat.export_integral())
    assert bd.desired_flow_temp < resolved.max_flow_temp

    # FSM evaluate + restore_state with corrupted numeric values
    now = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    fsm = ThermalFSM("standard_radiator")
    fsm.restore_state(
        {
            "pid_integral": "nan",
            "last_target_temp": "inf",
            "last_desired_flow": "-inf",
            "stall_escalation_stage": True,
            "dhw_session_accum_sec": "nan",
            "burn_history": [[now.isoformat(), "nan"], [now.isoformat(), True]],
        },
        now,
    )
    assert fsm.strategy.export_integral() == 0.0
    res = fsm.evaluate(
        now=now,
        weighted_temp=float("nan"),
        target_temp=float("inf"),
        indoor_slope_c_per_h=float("nan"),
        outdoor_temp=float("nan"),
        forecast_temp_2h=float("nan"),
        resolved=resolved,
        entities=entities,
        boiler=BoilerStatus(burning=False, flow_temp=float("nan"), return_temp=float("inf")),
        climate_attrs=attrs,
        sensor_lag_minutes=float("nan"),
        dt_seconds=float("nan"),
    )
    assert math.isfinite(res.breakdown.desired_flow_temp)
    assert math.isfinite(float(res.command["value"]))
    assert res.breakdown.desired_flow_temp < resolved.max_flow_temp


# ---------------------------------------------------------------------------
# 2. P1-4: boiler_parser device prefix / Vaillant scoping
# ---------------------------------------------------------------------------


def test_boiler_parser_ignores_third_party_cloud_and_diagnostics(tmp_path: Path):
    now = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    db = Database(tmp_path / "parser_scope.db", clock=VirtualClock(now))
    gas = BeijingGasLedgerService(db)
    entities = EntityBinding(climate_entity="climate.myboiler_heating")
    states = {
        "climate.myboiler_heating": {"entity_id": "climate.myboiler_heating", "state": "heat", "attributes": {"min_temp": 30, "max_temp": 75}},
        # Third-party noise MUST be ignored
        "binary_sensor.router_cloud_connection": {"entity_id": "binary_sensor.router_cloud_connection", "state": "off", "attributes": {}},
        "binary_sensor.pool_anti_cycling_lock": {"entity_id": "binary_sensor.pool_anti_cycling_lock", "state": "on", "attributes": {}},
        "sensor.air_purifier_fan_speed": {"entity_id": "sensor.air_purifier_fan_speed", "state": "1200", "attributes": {}},
        "sensor.router_wi_fi_rssi": {"entity_id": "sensor.router_wi_fi_rssi", "state": "-78", "attributes": {}},
        "sensor.other_pump_status": {"entity_id": "sensor.other_pump_status", "state": "on", "attributes": {}},
        "sensor.other_fan_status": {"entity_id": "sensor.other_fan_status", "state": "on", "attributes": {}},
        "sensor.washer_fault_list": {"entity_id": "sensor.washer_fault_list", "state": "42", "attributes": {}},
    }
    boiler, _ = parse_boiler_status(states, entities, HeatingSystemProfile(), "ha", gas, now)
    assert boiler.gateway_offline is False
    assert boiler.cloud_connected is None
    assert boiler.s08_lockout is False
    assert boiler.fan_speed is None
    assert boiler.wifi_rssi is None
    assert boiler.pump_running is None
    assert boiler.fan_running is None
    assert boiler.boiler_faults == []

    # Same-device prefix DOES match
    states["binary_sensor.myboiler_cloud_connection"] = {"entity_id": "binary_sensor.myboiler_cloud_connection", "state": "off", "attributes": {}}
    states["sensor.myboiler_fan_speed"] = {"entity_id": "sensor.myboiler_fan_speed", "state": "3100", "attributes": {}}
    states["sensor.myboiler_wi_fi_rssi"] = {"entity_id": "sensor.myboiler_wi_fi_rssi", "state": "-48", "attributes": {}}
    boiler2, _ = parse_boiler_status(states, entities, HeatingSystemProfile(), "ha", gas, now)
    assert boiler2.cloud_connected is False
    assert boiler2.gateway_offline is True
    assert boiler2.fan_speed == 3100
    assert boiler2.wifi_rssi == -48

    assert is_boiler_entity_in_scope("binary_sensor.vaillant_cloud_connection", entities) is True
    assert is_boiler_entity_in_scope("binary_sensor.router_cloud_connection", entities) is False
    db.close()


# ---------------------------------------------------------------------------
# 3. P1-5: Engine credential preservation, ICS redaction, lock, shadow, debounce, weather
# ---------------------------------------------------------------------------


def test_engine_credential_preservation_and_redaction(tmp_path: Path):
    async def _run() -> None:
        clock = VirtualClock(datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc))
        db = Database(tmp_path / "cred.db", clock=clock)
        eng = HeatingEngine(db, clock=clock)

        # Save initial token
        await eng.update_ha_config(HAConfig(connection_mode="demo", ha_url="http://ha.local:8123", ha_token="secret-tok-123", control_mode="shadow"))
        assert eng.config.ha.ha_token == "secret-tok-123"
        assert eng.config.ha.ha_token_configured is True

        # Empty token + ha_token_configured=True => retain existing token
        await eng.update_ha_config(HAConfig(connection_mode="demo", ha_url="http://ha2.local:8123", ha_token="", ha_token_configured=True, control_mode="shadow"))
        assert eng.config.ha.ha_token == "secret-tok-123"
        assert eng.config.ha.ha_url == "http://ha2.local:8123"

        # test_ha_connection reuses stored token and sanitizes secrets in response
        seen_tokens: List[str] = []

        async def _fake_test(self_client):
            seen_tokens.append(self_client.config.ha_token)
            return {"ok": False, "message": "failed auth secret-tok-123 at https://ha.local/api?k=1"}

        with patch("app.ha_client.HAClient.test_connection", _fake_test):
            res = await eng.test_ha_connection(HAConfig(connection_mode="ha", ha_url="http://ha.local:8123", ha_token="", ha_token_configured=True))
        assert seen_tokens == ["secret-tok-123"]
        assert "secret-tok-123" not in res["message"]
        assert "https://" not in res["message"]

        # Explicit clear (empty + ha_token_configured=False)
        await eng.update_ha_config(HAConfig(connection_mode="demo", ha_url="http://ha2.local:8123", ha_token="", ha_token_configured=False, control_mode="shadow"))
        assert eng.config.ha.ha_token == ""
        assert eng.config.ha.ha_token_configured is False

        # Occupancy ICS URL retain / redact / clear
        secret_url = "https://cal.example.com/private/token-xyz.ics"
        with patch("app.engine.fetch_ics_text", side_effect=RuntimeError(f"GET {secret_url} failed with Bearer my-bearer-abc")):
            await eng.update_occupancy(OccupancyConfig(enabled=True, ics_url=secret_url))
            assert eng.config.occupancy.ics_url == secret_url
            assert eng.config.occupancy.ics_url_configured is True
            assert eng._calendar_sync_error is not None
            assert secret_url not in eng._calendar_sync_error
            assert "my-bearer-abc" not in eng._calendar_sync_error
            assert "<redacted-url>" in eng._calendar_sync_error

            # Retain when empty + configured=True
            await eng.update_occupancy(OccupancyConfig(enabled=True, ics_url="", ics_url_configured=True))
            assert eng.config.occupancy.ics_url == secret_url

        # Explicit clear when empty + configured=False
        await eng.update_occupancy(OccupancyConfig(enabled=False, ics_url="", ics_url_configured=False))
        assert eng.config.occupancy.ics_url == ""
        assert eng.config.occupancy.ics_url_configured is False
        await eng.stop()

    asyncio.run(_run())


def test_engine_shadow_fan_readonly_lock_and_fresh_autostop(tmp_path: Path):
    async def _run() -> None:
        clock = VirtualClock(datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc))
        db = Database(tmp_path / "shadow.db", clock=clock)
        eng = HeatingEngine(db, clock=clock)
        eng.config.ha.control_mode = "shadow"
        eng.config.entities.rooms = [
            RoomSensorConfig(
                id="r1",
                name="主卧",
                temp_entity="sensor.r1_temp",
                fan=RoomFanConfig(enabled=True, fan_entity="fan.r1_fan"),
            )
        ]
        eng.db.save_config(eng.config)

        calls: List[Any] = []

        async def _fake_call_service(domain, service, data):
            calls.append((domain, service, data))

        eng.ha_client.call_service = _fake_call_service  # type: ignore[method-assign]

        # Shadow mode: disabling fan must NOT send hardware turn_off
        disabled_ent = eng.config.entities.model_copy(deep=True)
        disabled_ent.rooms[0].fan.enabled = False
        await eng.update_entities(disabled_ent)
        assert not any(c[1] == "turn_off" and c[2].get("entity_id") == "fan.r1_fan" for c in calls)

        # Active mode: disabling fan DOES send hardware turn_off
        eng.config.ha.control_mode = "active"
        re_enabled = eng.config.entities.model_copy(deep=True)
        re_enabled.rooms[0].fan.enabled = True
        await eng.update_entities(re_enabled)
        calls.clear()
        await eng.update_entities(disabled_ent)
        assert any(c[1] == "turn_off" and c[2].get("entity_id") == "fan.r1_fan" for c in calls)

        # test_room_fan auto_stop re-reads latest config: if re-enabled in active mode, do NOT stop
        calls.clear()
        with patch("app.engine.asyncio.sleep", new=AsyncMock(return_value=None)):
            await eng.test_room_fan(FanTestRequest(room_id="r1", fan_entity="fan.r1_fan", action="start", duration_sec=5))
            # Switch room back to enabled + active BEFORE auto_stop executes
            eng.config.entities.rooms[0].fan.enabled = True
            eng.config.ha.control_mode = "active"
            task = eng._fan_test_tasks["r1"]
            await task
        assert not any(c[1] == "turn_off" and c[2].get("entity_id") == "fan.r1_fan" for c in calls)
        await eng.stop()

    asyncio.run(_run())


def test_engine_write_methods_hold_step_lock_and_debounce_reruns(tmp_path: Path):
    async def _run() -> None:
        clock = VirtualClock(datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc))
        db = Database(tmp_path / "lock.db", clock=clock)
        eng = HeatingEngine(db, clock=clock)

        # Verify write method holds _step_lock during _step_once_locked
        lock_states: List[bool] = []
        orig_locked = eng._step_once_locked

        async def _spy_step(force_telemetry: bool = False):
            lock_states.append(eng._get_step_lock().locked())
            return await orig_locked(force_telemetry=force_telemetry)

        eng._step_once_locked = _spy_step  # type: ignore[method-assign]
        await eng.update_profile(eng.config.profile)
        await eng.update_schedules(eng.config.schedules)
        await eng.set_override(True, 21.5, 30, "test")
        await eng.reset_expert_overrides()
        assert lock_states and all(lock_states)

        # Verify WS debounce re-entrancy schedules a follow-up step instead of losing it
        scheduled: List[float] = []
        orig_sched = eng._schedule_debounced_step

        async def _reentrant_step(force_telemetry: bool = False):
            # Simulate a WS event arriving while _debounced_step is running
            eng._schedule_debounced_step(1.5)
            return await orig_locked(force_telemetry=force_telemetry)

        eng.step_once = _reentrant_step  # type: ignore[method-assign]

        def _spy_sched(delay_sec: float = 1.5) -> None:
            scheduled.append(delay_sec)
            orig_sched(delay_sec)

        eng._schedule_debounced_step = _spy_sched  # type: ignore[method-assign]
        eng._debounce_step_task = asyncio.create_task(eng._debounced_step())
        await eng._debounce_step_task
        assert eng._debounce_step_task is None
        assert len(scheduled) >= 2
        await eng.stop()

    asyncio.run(_run())


def test_engine_weather_failure_retains_cache_and_uses_short_backoff(tmp_path: Path):
    async def _run() -> None:
        t0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
        clock = VirtualClock(t0)
        db = Database(tmp_path / "weather_retry.db", clock=clock)
        eng = HeatingEngine(db, clock=clock)
        eng.config.entities.weather_entity = "weather.home"

        fetch_mock = AsyncMock(side_effect=[3.5, None, 2.0])
        eng.ha_client.get_weather_forecast = fetch_mock  # type: ignore[method-assign]

        await eng.step_once()
        assert eng._cached_forecast_2h == 3.5
        assert fetch_mock.call_count == 1

        # After 15 min, fetch fails -> cache retained, backoff is 2 min (not 15 min)
        clock.set_utc(t0 + timedelta(minutes=16))
        await eng.step_once()
        assert eng._cached_forecast_2h == 3.5
        assert fetch_mock.call_count == 2

        # After 1 min: still backed off
        clock.set_utc(t0 + timedelta(minutes=17))
        await eng.step_once()
        assert fetch_mock.call_count == 2

        # After 2+ min: retries and succeeds
        clock.set_utc(t0 + timedelta(minutes=19))
        await eng.step_once()
        assert fetch_mock.call_count == 3
        assert eng._cached_forecast_2h == 2.0
        await eng.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. P1-6: NTP clock rollback defense
# ---------------------------------------------------------------------------


def test_ntp_clock_rollback_does_not_freeze_cooldown_or_drop_state(tmp_path: Path):
    t0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    resolved = resolve_control_profile(HeatingSystemProfile(boiler_type="standard_radiator"))
    entities = EntityBinding(climate_entity="climate.vaillant_ch")
    attrs = {"min_temp": 30.0, "max_temp": 75.0}

    # FSM: simulate clock rolling back 60s behind _last_burn_ended_at and _last_command_at
    fsm = ThermalFSM("standard_radiator")
    fsm._last_command_at = t0 + timedelta(minutes=5)
    fsm._last_command_value = 66.0
    fsm._last_command_standby = False
    fsm._last_burn_ended_at = t0 + timedelta(minutes=5)
    res = fsm.evaluate(
        now=t0,
        weighted_temp=20.0,
        target_temp=20.8,
        indoor_slope_c_per_h=-0.1,
        outdoor_temp=4.0,
        forecast_temp_2h=4.0,
        resolved=resolved,
        entities=entities,
        boiler=BoilerStatus(burning=False, s08_lockout=True, burn_status_code=8, flow_setpoint=66.0),
        climate_attrs=attrs,
    )
    # Cooldown must be bounded to normal lock window (never inflated by rollback delta)
    assert 0 <= res.status.command_cooldown_sec <= max(900, resolved.command_min_interval_sec * 3)

    # Fan unit: rollback while low-flow confirm timer is active must not crash or turn negative
    unit = RoomFanUnit()
    unit._was_heating_on = True
    unit._low_flow_pending_since = t0 + timedelta(seconds=60)
    f_status, _ = unit.evaluate(
        room_id="r1",
        room_name="主卧",
        fan_cfg=RoomFanConfig(enabled=True, fan_entity="fan.r1", quiet_hours_enabled=False),
        room_temp=20.0,
        room_open_window=False,
        target_temp=20.8,
        now_utc=t0,
        now_local=t0.astimezone(BEIJING_TZ),
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=BoilerStatus(burning=True, flow_temp=37.5, pump_running=True),
        resolved=resolved,
        fan_state_obj={"entity_id": "fan.r1", "state": "on", "attributes": {"percentage": 25}},
        control_mode="active",
    )
    assert f_status.state == "scavenge"

    # Engine _restore_runtime_state: minor rollback (-30s) preserves warm state
    db = Database(tmp_path / "ntp.db", clock=VirtualClock(t0))
    db.save_runtime_state(
        {
            "saved_at": (t0 + timedelta(seconds=30)).isoformat(),
            "fsm": {"in_standby": True, "state": "standby_coast", "pid_integral": 0.5},
        }
    )
    eng = HeatingEngine(db, clock=VirtualClock(t0))
    assert eng.fsm.in_standby is True
    assert eng.fsm.state == "standby_coast"
    db.close()

    # Far future (> 5 min) discards stale/corrupt future state
    db2 = Database(tmp_path / "ntp_far.db", clock=VirtualClock(t0))
    db2.save_runtime_state(
        {
            "saved_at": (t0 + timedelta(minutes=15)).isoformat(),
            "fsm": {"in_standby": True, "state": "standby_coast", "pid_integral": 0.5},
        }
    )
    eng2 = HeatingEngine(db2, clock=VirtualClock(t0))
    assert eng2.fsm.in_standby is False
    db2.close()


# ---------------------------------------------------------------------------
# 5. P1-7: Single-source-of-truth driver mode & weighted_temp is None
# ---------------------------------------------------------------------------


def test_heating_curve_driver_mode_reconciles_curve_and_none_temp_safe():
    now = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    resolved = resolve_control_profile(HeatingSystemProfile(boiler_type="standard_radiator"))
    entities = EntityBinding(
        climate_entity="climate.panel",
        heating_curve_number="number.vaillant_curve",
        driver_mode="auto",
    )
    climate_attrs = {"min_temp": 12.0, "max_temp": 30.0}
    fsm = ThermalFSM("standard_radiator")

    # Even if climate_target_temp is 20.5, heating_curve mode uses boiler.heating_curve (1.25)
    res = fsm.evaluate(
        now=now,
        weighted_temp=None,  # Must NOT falsely enter standby_coast deadband
        target_temp=20.8,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=5.0,
        forecast_temp_2h=5.0,
        resolved=resolved,
        entities=entities,
        boiler=BoilerStatus(burning=False, climate_target_temp=20.5, heating_curve=1.25),
        climate_attrs=climate_attrs,
    )
    assert res.breakdown.active_driver_mode == "heating_curve"
    assert res.status.state != "standby_coast"
    assert res.command["entity_id"] == "number.vaillant_curve"


# ---------------------------------------------------------------------------
# 6. P1-9: Replay fixed physical boiler model & smooth 19:00 curve
# ---------------------------------------------------------------------------


def test_replay_fixes_physical_boiler_model_and_smooth_outdoor_curve():
    seen_calls: List[Dict[str, Any]] = []
    orig_sim = ThermalReplayEngine.simulate

    def _spy_sim(**kwargs):
        seen_calls.append(
            {
                "boiler_type": kwargs["profile"].boiler_type,
                "high_output_boiler": kwargs.get("high_output_boiler"),
                "short_cycle_model": kwargs.get("short_cycle_model"),
            }
        )
        return orig_sim(**kwargs)

    with patch.object(ThermalReplayEngine, "simulate", side_effect=_spy_sim):
        report = ThermalReplayEngine.compare_telemetry(
            rows=[],
            baseline_profile=HeatingSystemProfile(boiler_type="standard_radiator"),
            candidate_profile=HeatingSystemProfile(boiler_type="condensing_modulating"),
            short_cycle_model=True,
        )

    assert len(seen_calls) == 2
    assert seen_calls[0]["high_output_boiler"] is True
    assert seen_calls[1]["high_output_boiler"] is True
    assert seen_calls[0]["short_cycle_model"] is True
    assert seen_calls[1]["short_cycle_model"] is True

    # Smooth outdoor temperature curve: no cliff jump around 18:00 -> 19:00
    assert len(report.series) > 10
    for i in range(1, len(report.series)):
        delta = abs(report.series[i].outdoor_temp - report.series[i - 1].outdoor_temp)
        assert delta < 0.6, f"Outdoor curve jumped {delta}°C between {report.series[i - 1].ts} and {report.series[i].ts}"


# ---------------------------------------------------------------------------
# 7. P2/P3: Learner preheat exclusion / UTC safety & Hydronic bool/NaN/negative rate
# ---------------------------------------------------------------------------


def test_learner_excludes_preheat_and_compares_utc_datetimes(tmp_path: Path):
    rows: List[Dict[str, Any]] = []
    base = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
    for i in range(30):
        # Mix Z and +08:00 offsets that would mis-order lexicographically
        ts = (base + timedelta(minutes=10 * i)).astimezone(BEIJING_TZ if i % 2 else timezone.utc)
        rows.append(
            {
                "ts": ts.isoformat().replace("+00:00", "Z"),
                "weighted_temp": 18.5 if i < 10 else 20.8,
                "target_temp": 20.8,
                "outdoor_temp": 4.0,
                "flow_temp": 66.0,
                "boiler_burning": True,
                "thermal_state": "preheat_boost" if i < 4 else "active_burn",
                "schedule_phase": "preheat" if 4 <= i < 7 else "steady",
                "occupancy_mode": "arrival_boost" if 7 <= i < 9 else ("commute_preheat" if i == 9 else "occupied_comfort"),
                "data_quality": "clean",
            }
        )
    errors, _, _, span_h, _ = SelfLearningEngine._extract_steady_metrics(rows)
    assert len(errors) == 20  # First 10 transient rows excluded
    assert all(abs(e) < 0.05 for e in errors)
    assert span_h > 4.0

    # Mixed timezone + naive RC estimation must not raise TypeError
    rows[0]["ts"] = base.replace(tzinfo=None).isoformat()
    hg, lu = SelfLearningEngine._estimate_thermal_rc(rows)
    assert math.isfinite(hg) and math.isfinite(lu)

    # _filter_clean_window compares UTC instants instead of strings (post span >= 6h)
    tz_rows = [
        {
            "ts": (base + timedelta(minutes=30 * i)).astimezone(BEIJING_TZ if i % 2 else timezone.utc).isoformat().replace("+00:00", "Z"),
            "data_quality": "clean",
        }
        for i in range(24)  # 0h .. 11.5h
    ]
    db = Database(tmp_path / "learn_tz.db", clock=VirtualClock(base + timedelta(hours=12)))
    learner = SelfLearningEngine(db=db, clock=VirtualClock(base + timedelta(hours=12)))
    since_bjt = (base + timedelta(hours=2)).astimezone(BEIJING_TZ).isoformat()
    filtered, _, used_post = learner._filter_clean_window(tz_rows, since_bjt)
    assert used_post is True
    assert len(filtered) == 20  # indices 4..23 inclusive (2.0h .. 11.5h)
    db.close()


def test_hydronic_filters_bool_nan_uses_dynamic_window_and_negative_rate():
    rooms = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living", default_weight=0.5),
        RoomSensorConfig(id="study", name="书房", temp_entity="sensor.study", default_weight=0.5),
    ]
    base = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)

    # 1. Dynamic window label when insufficient firing
    short_rows = [
        {
            "ts": (base + timedelta(minutes=5 * i)).isoformat(),
            "boiler_burning": False,
            "data_quality": "clean",
            "room_temps": {"living": True if i == 0 else 21.0, "study": float("nan") if i == 1 else 20.8},
        }
        for i in range(6)
    ]
    rep_short = analyze_hydronic_balance(short_rows, rooms, [], window_hours=24)
    assert "近 24h" in rep_short.headline
    assert "近 72h" not in rep_short.headline
    # bool True (1.0) and NaN must NOT pollute room means
    living_m = next(m for m in rep_short.rooms if m.room_id == "living")
    study_m = next(m for m in rep_short.rooms if m.room_id == "study")
    assert living_m.mean_temp == 21.0
    assert study_m.mean_temp == 20.8

    # 2. Negative heating rate produces accurate cooling headline instead of "慢 100%"
    ep_rows: List[Dict[str, Any]] = []
    for ep in range(3):
        ep_start = base + timedelta(hours=ep * 2)
        for step in range(4):  # 30-min firing episode (10 min spacing)
            ep_rows.append(
                {
                    "ts": (ep_start + timedelta(minutes=10 * step)).isoformat(),
                    "boiler_burning": True,
                    "data_quality": "clean",
                    "room_temps": {
                        "living": 21.0 + step * 0.3,
                        "study": 20.0 - step * 0.1,
                    },
                }
            )
    rep_neg = analyze_hydronic_balance(ep_rows, rooms, [], window_hours=12)
    assert rep_neg.status == "tune_recommended"
    assert "慢 100%" not in rep_neg.headline
    assert "反" in rep_neg.headline and "下降" in rep_neg.headline
