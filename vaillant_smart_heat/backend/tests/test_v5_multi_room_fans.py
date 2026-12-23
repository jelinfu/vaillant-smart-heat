"""Tests for multi-room unidirectional radiator-fan synergy and WS non-cancellation regression."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.boiler_strategy import resolve_control_profile
from app.clock import BEIJING_TZ, VirtualClock
from app.database import Database
from app.engine import HeatingEngine
from app.fan_synergy import MultiRoomFanSynergy
from app.models import (
    BoilerStatus,
    HeatingSystemProfile,
    RoomFanConfig,
    RoomReading,
    RoomSensorConfig,
)


def _make_rooms() -> list[RoomSensorConfig]:
    return [
        RoomSensorConfig(
            id="living",
            name="客厅",
            temp_entity="sensor.living_temp",
            default_weight=0.5,
            fan=RoomFanConfig(
                enabled=True,
                fan_entity="fan.living_fan",
                normal_speed_pct=25,
                boost_speed_pct=50,
                high_speed_pct=75,
                allow_occupied_high_speed=True,
                quiet_hours_enabled=False,
            ),
        ),
        RoomSensorConfig(
            id="bedroom",
            name="主卧",
            temp_entity="sensor.bedroom_temp",
            default_weight=0.5,
            fan=RoomFanConfig(
                enabled=True,
                fan_entity="fan.bedroom_fan",
                normal_speed_pct=25,
                boost_speed_pct=50,
                high_speed_pct=75,
                allow_occupied_high_speed=True,
                quiet_hours_enabled=True,
                quiet_start="22:00",
                quiet_end="07:00",
            ),
        ),
    ]


def _fan_states_map() -> dict[str, dict]:
    return {
        "fan.living_fan": {
            "entity_id": "fan.living_fan",
            "state": "off",
            "attributes": {"percentage": 0, "percentage_step": 25, "supported_features": 1},
        },
        "fan.bedroom_fan": {
            "entity_id": "fan.bedroom_fan",
            "state": "off",
            "attributes": {"percentage": 0, "percentage_step": 25, "supported_features": 1},
        },
    }


def test_multi_room_independent_gears_open_window_and_quiet_hours():
    mgr = MultiRoomFanSynergy()
    rooms = _make_rooms()
    resolved = resolve_control_profile(HeatingSystemProfile())
    states = _fan_states_map()
    boiler = BoilerStatus(burning=True, pump_running=True, flow_temp=62.0, return_temp=54.0)

    # 23:00 BJT (quiet hours for bedroom, active for living room)
    now_bj = datetime(2026, 12, 22, 23, 0, tzinfo=BEIJING_TZ)
    now_utc = now_bj.astimezone(timezone.utc)
    readings = [
        RoomReading(id="living", name="客厅", temp_entity="sensor.living_temp", temperature=19.8, raw_weight=0.5, effective_weight=0.5),
        RoomReading(id="bedroom", name="主卧", temp_entity="sensor.bedroom_temp", temperature=19.8, raw_weight=0.5, effective_weight=0.5),
    ]

    statuses, cmds = mgr.evaluate_all(
        rooms_cfg=rooms,
        room_readings=readings,
        target_temp=20.8,
        now_utc=now_utc,
        now_local=now_bj,
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=boiler,
        resolved=resolved,
        states_map=states,
        control_mode="active",
    )
    by_id = {s.room_id: s for s in statuses}
    assert by_id["living"].state == "active_assist"
    assert by_id["living"].target_speed_pct == 75  # 1.0°C deficit -> 3档
    assert by_id["bedroom"].fan_on is False
    assert by_id["bedroom"].state == "emergency_stop"
    assert len(cmds) == 1
    assert cmds[0]["entity_id"] == "fan.living_fan"
    assert cmds[0]["desired_on"] is True

    # Mark living fan turned on
    states["fan.living_fan"]["state"] = "on"
    states["fan.living_fan"]["attributes"]["percentage"] = 75
    mgr.get_unit("living").mark_dispatched(now_utc, True, 75, True)

    # Open window in living room -> 0s emergency stop!
    readings_ow = [
        RoomReading(id="living", name="客厅", temp_entity="sensor.living_temp", temperature=18.2, raw_weight=0.5, effective_weight=0.0, open_window=True),
        RoomReading(id="bedroom", name="主卧", temp_entity="sensor.bedroom_temp", temperature=19.8, raw_weight=0.5, effective_weight=0.5),
    ]
    st2, cmds2 = mgr.evaluate_all(
        rooms_cfg=rooms,
        room_readings=readings_ow,
        target_temp=20.8,
        now_utc=now_utc + timedelta(seconds=10),
        now_local=now_bj + timedelta(seconds=10),
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=boiler,
        resolved=resolved,
        states_map=states,
        control_mode="active",
    )
    living_st = next(s for s in st2 if s.room_id == "living")
    assert living_st.state == "emergency_stop"
    assert living_st.target_speed_pct == 0
    assert any(c["entity_id"] == "fan.living_fan" and c["desired_on"] is False for c in cmds2)


def test_dhw_and_standby_coast_trigger_0s_stop_and_150s_low_flow_confirm():
    mgr = MultiRoomFanSynergy()
    living = _make_rooms()[0]
    resolved = resolve_control_profile(HeatingSystemProfile())
    states = _fan_states_map()
    states["fan.living_fan"]["state"] = "on"
    states["fan.living_fan"]["attributes"]["percentage"] = 50
    t0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    now_local = t0.astimezone(BEIJING_TZ)
    rd = RoomReading(id="living", name="客厅", temp_entity="sensor.living_temp", temperature=20.2, raw_weight=1.0, effective_weight=1.0)

    # First tick at 55°C with burner on establishes _was_heating_on memory
    mgr.evaluate_all(
        rooms_cfg=[living],
        room_readings=[rd],
        target_temp=20.8,
        now_utc=t0 - timedelta(seconds=60),
        now_local=now_local - timedelta(seconds=60),
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=BoilerStatus(burning=True, pump_running=True, flow_temp=55.0),
        resolved=resolved,
        states_map=states,
        control_mode="active",
    )
    mgr.get_unit("living").mark_dispatched(t0 - timedelta(seconds=60), True, 50, True)

    # Low flow (36°C <= off 38°C) with pump still running -> waits 150s before shutting off
    st_low, cmds_low = mgr.evaluate_all(
        rooms_cfg=[living],
        room_readings=[rd],
        target_temp=20.8,
        now_utc=t0,
        now_local=now_local,
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=BoilerStatus(burning=False, pump_running=True, flow_temp=36.0),
        resolved=resolved,
        states_map=states,
        control_mode="active",
    )
    assert st_low[0].state == "scavenge"
    assert not any(c["desired_on"] is False for c in cmds_low)

    st_low_after, cmds_after = mgr.evaluate_all(
        rooms_cfg=[living],
        room_readings=[rd],
        target_temp=20.8,
        now_utc=t0 + timedelta(seconds=155),
        now_local=now_local + timedelta(seconds=155),
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=BoilerStatus(burning=False, pump_running=True, flow_temp=36.0),
        resolved=resolved,
        states_map=states,
        control_mode="active",
    )
    assert st_low_after[0].state == "emergency_stop"
    assert cmds_after and cmds_after[0]["desired_on"] is False

    # DHW active -> 0s instant stop even at high flow temp
    t1 = t0 + timedelta(minutes=10)
    st_dhw, cmds_dhw = mgr.evaluate_all(
        rooms_cfg=[living],
        room_readings=[rd],
        target_temp=20.8,
        now_utc=t1,
        now_local=t1.astimezone(BEIJING_TZ),
        thermal_state="active_burn",
        schedule_phase="steady",
        occupancy_mode="occupied_comfort",
        boiler=BoilerStatus(burning=False, dhw_active=True, pump_running=True, flow_temp=65.0),
        resolved=resolved,
        states_map=states,
        control_mode="active",
    )
    assert st_dhw[0].state == "emergency_stop"
    assert cmds_dhw and cmds_dhw[0]["desired_on"] is False


def test_ws_midflight_state_changed_never_cancels_step_day_and_night(tmp_path: Path):
    """Regression for V4.2.0 WS self-cancellation bug, verified deterministically at 12:00 and 23:30 BJT."""

    async def _run_at(hour_bj: int, minute_bj: int) -> None:
        now_bj = datetime(2026, 12, 22, hour_bj, minute_bj, tzinfo=BEIJING_TZ)
        clock = VirtualClock(now_bj.astimezone(timezone.utc))
        db = Database(tmp_path / f"ws_{hour_bj}_{minute_bj}.db", clock=clock)
        engine = HeatingEngine(db=db, clock=clock)
        cfg = db.load_config()
        cfg.ha.control_mode = "active"
        # Ensure room fan is active even during night check by disabling quiet hours for this regression test
        cfg.entities.rooms[0].fan = RoomFanConfig(
            enabled=True,
            fan_entity="fan.aqara_master_bedroom_radiator_fan",
            normal_speed_pct=25,
            boost_speed_pct=50,
            high_speed_pct=75,
            allow_occupied_high_speed=True,
            quiet_hours_enabled=False,
        )
        # Keep daytime/night target warmer than indoor temp so burner + fan engage
        cfg.schedules[0].days = [0, 1, 2, 3, 4, 5, 6]
        cfg.schedules[0].start_time = "00:00"
        cfg.schedules[0].end_time = "23:59"
        cfg.schedules[0].target_temp = 21.8
        watched_flow_eid = cfg.entities.flow_temp_sensor or "sensor.vaillant_flow_temp"
        db.save_config(cfg)
        engine.config = cfg

        # Warm demo simulator up to active burning at 60°C
        engine.ha_client.demo.flow_temp = 60.0
        engine.ha_client.demo.burning = True

        # Launch a debounced step and spam state_changed events both mid-flight and on the fan echo
        orig_get_states = engine.ha_client.get_states
        spam_fired = False

        async def _slow_get_states():
            nonlocal spam_fired
            states = await orig_get_states()
            if not spam_fired:
                spam_fired = True
                # Real V4.2.0 failure mode: state_changed arrives WHILE step_once() is in flight
                engine._on_ha_entity_state_changed(watched_flow_eid, None, {"state": "60.5"})
                engine._on_ha_entity_state_changed("fan.aqara_master_bedroom_radiator_fan", None, {"state": "on"})
                await asyncio.sleep(0.03)
            return states

        engine.ha_client.get_states = _slow_get_states  # type: ignore[method-assign]
        engine._schedule_debounced_step(delay_sec=0.02)
        await asyncio.sleep(0.20)

        snap = engine.get_latest_snapshot()
        assert snap is not None
        assert spam_fired is True
        assert snap.fans, "Expected room fan status to be evaluated without self-cancellation"
        assert snap.fans[0].fan_on is True
        actions = db.query_actions(limit=20)
        assert any(a["service"] == "fan.turn_on" for a in actions)
        db.close()

    asyncio.run(_run_at(12, 0))
    asyncio.run(_run_at(23, 30))
