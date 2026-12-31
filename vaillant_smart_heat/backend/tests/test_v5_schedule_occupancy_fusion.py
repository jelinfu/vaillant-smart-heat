"""Tests for single-source ScheduleEngine, purified OccupancyEngine, SensorFusion, and V4 reliability."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.boiler_strategy import resolve_control_profile
from app.clock import BEIJING_TZ
from app.fusion import SensorFusion, _extract_device_prefix
from app.models import (
    HeatingSystemProfile,
    ManualOverride,
    OccupancyConfig,
    ReliabilityConfig,
    RoomSensorConfig,
    ScheduleBlock,
)
from app.occupancy import OccupancyEngine, build_demo_ics, parse_ics_shifts
from app.reliability import IntegrationWatchdog
from app.schedule_engine import evaluate_schedule


def test_schedule_engine_single_source_preheat_and_override():
    blocks = [
        ScheduleBlock(
            id="night",
            name="夜间",
            start_time="22:00",
            end_time="07:00",
            target_temp=19.8,
            room_weights={"bedroom": 1.0},
            early_coast_minutes=20,
        ),
        ScheduleBlock(
            id="day",
            name="白天",
            start_time="07:00",
            end_time="22:00",
            target_temp=21.0,
            room_weights={"living": 0.6, "bedroom": 0.4},
            preheat_enabled=True,
            max_preheat_minutes=90,
        ),
    ]
    t_bj = datetime(2026, 12, 22, 6, 15, tzinfo=BEIJING_TZ)
    ev = evaluate_schedule(
        now_local=t_bj,
        now_utc=t_bj.astimezone(timezone.utc),
        schedules=blocks,
        override=ManualOverride(active=False),
        current_temp=19.8,
        outdoor_temp=2.0,
        warmup_rate_c_per_h=1.2,
    )
    assert ev.phase == "preheat"
    assert ev.target_temp > 19.8

    ov_ev = evaluate_schedule(
        now_local=t_bj,
        now_utc=t_bj.astimezone(timezone.utc),
        schedules=blocks,
        override=ManualOverride(
            active=True,
            target_temp=22.0,
            expires_at=(t_bj.astimezone(timezone.utc) + timedelta(hours=1)).isoformat(),
            reason="手动临时升温",
        ),
        current_temp=19.8,
        outdoor_temp=2.0,
        warmup_rate_c_per_h=1.2,
    )
    assert ov_ev.phase == "override"
    assert ov_ev.target_temp == 22.0


def test_occupancy_engine_multi_or_debounce_pet_filter_and_grace():
    now_bj = datetime(2026, 12, 22, 10, 0, tzinfo=BEIJING_TZ)
    now_utc = now_bj.astimezone(timezone.utc)
    ics = build_demo_ics(now_utc)
    shifts = parse_ics_shifts(ics, "班,值班", now_utc, commute_minutes=35, leave_early_minutes=60)
    assert len(shifts) >= 1

    occ = OccupancyEngine()
    cfg = OccupancyConfig(
        enabled=True,
        ics_url="demo://shifts",
        away_mode_scope="any_away",
        away_debounce_minutes=15,
        eco_target_temp=19.9,
        home_occupancy_entities=["input_boolean.home_a", "person.partner"],
        presence_sensor_entity="binary_sensor.living_presence",
        illuminance_sensor_entity="sensor.living_lux",
        light_on_lux_threshold=25.0,
        light_off_lux_threshold=15.0,
        any_away_require_dark=True,
    )

    # Partner still home -> OR fusion keeps comfort
    d1 = occ.evaluate(
        now_utc=now_utc,
        base_target=21.0,
        base_phase="steady",
        base_detail="",
        current_temp=20.8,
        outdoor_temp=5.0,
        warmup_rate_c_per_h=1.2,
        cfg=cfg,
        shifts=[],
        states_map={
            "input_boolean.home_a": {"state": "off"},
            "person.partner": {"state": "home"},
            "binary_sensor.living_presence": {"state": "on"},
            "sensor.living_lux": {"state": "8.0"},
        },
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert d1.status.mode in ("occupied_comfort", "partner_home_hold")
    assert d1.effective_target == 21.0

    # Both leave, room dark (8 lux), motion sensor ON -> pet filtered, debounce starts then enters eco
    states_away = {
        "input_boolean.home_a": {"state": "off"},
        "person.partner": {"state": "not_home"},
        "binary_sensor.living_presence": {"state": "on"},
        "sensor.living_lux": {"state": "8.0"},
    }
    d2 = occ.evaluate(
        now_utc=now_utc + timedelta(minutes=1),
        base_target=21.0,
        base_phase="steady",
        base_detail="",
        current_temp=20.8,
        outdoor_temp=5.0,
        warmup_rate_c_per_h=1.2,
        cfg=cfg,
        shifts=[],
        states_map=states_away,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert d2.status.presence_lux_state == "pet_filtered"
    assert d2.status.away_debounce_remaining_sec > 0

    d3 = occ.evaluate(
        now_utc=now_utc + timedelta(minutes=17),
        base_target=21.0,
        base_phase="steady",
        base_detail="",
        current_temp=20.8,
        outdoor_temp=5.0,
        warmup_rate_c_per_h=1.2,
        cfg=cfg,
        shifts=[],
        states_map=states_away,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert d3.status.mode == "away_eco"
    assert d3.effective_target == 19.9


def test_sensor_fusion_zero_weight_backup_failover_and_open_window():
    fusion = SensorFusion()
    resolved = resolve_control_profile(HeatingSystemProfile())
    t0 = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
    rooms = [
        RoomSensorConfig(
            id="living",
            name="客厅",
            temp_entity="sensor.living_temp",
            backup_temp_entity="sensor.living_backup",
            default_weight=1.0,
        ),
        RoomSensorConfig(
            id="entry",
            name="玄关",
            temp_entity="sensor.entry_temp",
            default_weight=0.0,
        ),
    ]

    # Seed normal reading
    states_ok = {
        "sensor.living_temp": {"state": "21.0", "last_updated": t0.isoformat()},
        "sensor.living_backup": {"state": "20.9", "last_updated": t0.isoformat()},
        "sensor.entry_temp": {"state": "16.0", "last_updated": t0.isoformat()},
    }
    w_temp1, _, _ = fusion.compute(t0, states_ok, rooms, {"living": 1.0, "entry": 0.0}, resolved, True, 60.0, 5.0, 0.04, 0.028, 30.0)
    assert w_temp1 == 21.0  # 0-weight entry ignored

    # Primary unavailable -> automatic backup failover with 3-min smooth re-entry blend
    t1 = t0 + timedelta(minutes=1)
    states_bk = {
        "sensor.living_temp": {"state": "unavailable", "last_updated": t1.isoformat()},
        "sensor.living_backup": {"state": "20.8", "last_updated": t1.isoformat()},
        "sensor.entry_temp": {"state": "16.0", "last_updated": t1.isoformat()},
    }
    w_temp2, _, readings2 = fusion.compute(t1, states_bk, rooms, {"living": 1.0, "entry": 0.0}, resolved, True, 60.0, 5.0, 0.04, 0.028, 30.0)
    living_r = next(r for r in readings2 if r.id == "living")
    assert living_r.active_source == "backup"
    assert w_temp2 == 21.0  # smooth re-entry starts at last clean temp (0s elapsed)

    # After 3-min re-entry blend finishes, temperature converges to backup reading (20.8)
    t1_done = t1 + timedelta(seconds=185)
    states_bk_done = {
        "sensor.living_temp": {"state": "unavailable", "last_updated": t1_done.isoformat()},
        "sensor.living_backup": {"state": "20.8", "last_updated": t1_done.isoformat()},
        "sensor.entry_temp": {"state": "16.0", "last_updated": t1_done.isoformat()},
    }
    w_temp2_done, _, _ = fusion.compute(t1_done, states_bk_done, rooms, {"living": 1.0, "entry": 0.0}, resolved, True, 60.0, 5.0, 0.04, 0.028, 30.0)
    assert w_temp2_done == 20.8

    # Open window sudden drop (>1.5°C within 10min) isolates room
    t2 = t1_done + timedelta(minutes=1)
    states_ow = {
        "sensor.living_temp": {"state": "18.8", "last_updated": t2.isoformat()},
        "sensor.living_backup": {"state": "18.8", "last_updated": t2.isoformat()},
        "sensor.entry_temp": {"state": "16.0", "last_updated": t2.isoformat()},
    }
    _, _, readings3 = fusion.compute(t2, states_ow, rooms, {"living": 1.0, "entry": 0.0}, resolved, True, 60.0, 5.0, 0.04, 0.028, 30.0)
    living_ow = next(r for r in readings3 if r.id == "living")
    assert living_ow.open_window is True


def test_integration_watchdog_enters_failsafe_on_long_freeze():
    wd = IntegrationWatchdog()
    cfg = ReliabilityConfig(auto_reload_sensors=True, sensor_freeze_minutes=45)
    t0 = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
    dec = wd.evaluate(
        now=t0,
        cfg=cfg,
        cohort_silence_min=50,
        all_primary_unavail=False,
        all_primary_simulated=False,
        primary_entities=["sensor.living_temp"],
        backup_room_names=[],
        in_deadband_hold=False,
        flow_temp=58.0,
        recent_burn_min=20.0,
        gateway_offline=False,
        boiler_entity="climate.vaillant_boiler",
    )
    assert dec.sensor_cohort_frozen is True
    assert dec.reload_targets == [("sensors", "sensor.living_temp")]


def test_sensor_fusion_pinyin_device_prefix_sibling_heartbeat():
    assert (
        _extract_device_prefix("sensor.aqara_tvoc_air_quality_monitor_wen_du")
        == "aqara_tvoc_air_quality_monitor"
    )
    fusion = SensorFusion()
    resolved = resolve_control_profile(HeatingSystemProfile())
    now = datetime(2026, 12, 31, 11, 30, tzinfo=timezone.utc)
    stale_ts = now - timedelta(minutes=resolved.sensor_stale_minutes + 15)
    fresh_ts = now - timedelta(minutes=2)
    rooms = [
        RoomSensorConfig(
            id="living",
            name="客厅",
            temp_entity="sensor.aqara_tvoc_air_quality_monitor_wen_du",
            humidity_entity=None,
            default_weight=1.0,
        ),
    ]
    states = {
        "sensor.aqara_tvoc_air_quality_monitor_wen_du": {
            "state": "20.24",
            "last_updated": stale_ts.isoformat(),
        },
        "sensor.aqara_tvoc_air_quality_monitor_shi_du": {
            "state": "52.88",
            "last_updated": fresh_ts.isoformat(),
        },
    }
    w_temp, _, readings = fusion.compute(
        now, states, rooms, {"living": 1.0}, resolved, True, 60.0, 5.0, 0.04, 0.028, 30.0
    )
    living = next(r for r in readings if r.id == "living")
    assert living.stale is False
    assert living.active_source == "primary"
    assert w_temp == 20.24

