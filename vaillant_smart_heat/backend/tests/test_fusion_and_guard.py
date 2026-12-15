"""Tests for sensor fusion, open-window detection, and anti-short-cycling guard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.fusion import SensorFusion, resolve_active_schedule, resolve_schedule_with_ramps
from app.guard import AntiShortCycleGuard
from app.models import (
    ControllerBreakdown,
    ControllerParams,
    ManualOverride,
    RoomSensorConfig,
    ScheduleBlock,
)


def test_open_window_exclusion_and_weighted_fusion():
    fusion = SensorFusion()
    params = ControllerParams(open_window_drop_c=1.5, open_window_window_min=10)
    rooms = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living", default_weight=0.6),
        RoomSensorConfig(id="bedroom", name="主卧", temp_entity="sensor.bedroom", default_weight=0.4),
    ]
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    # Normal readings
    wt1, _, rds1 = fusion.compute(
        t0,
        {"sensor.living": {"state": "21.0"}, "sensor.bedroom": {"state": "20.0"}},
        rooms,
        {"living": 0.6, "bedroom": 0.4},
        params,
    )
    assert wt1 == 20.6
    assert not any(r.open_window for r in rds1)

    # Living room drops 2.0°C suddenly -> flagged open_window and excluded
    wt2, _, rds2 = fusion.compute(
        t0 + timedelta(minutes=5),
        {"sensor.living": {"state": "19.0"}, "sensor.bedroom": {"state": "20.0"}},
        rooms,
        {"living": 0.6, "bedroom": 0.4},
        params,
    )
    living_rd = next(r for r in rds2 if r.id == "living")
    assert living_rd.open_window is True
    assert wt2 == 20.0


def test_overnight_schedule_and_override():
    blocks = [
        ScheduleBlock(id="day", name="白天", start_time="08:00", end_time="22:00", target_temp=21.5),
        ScheduleBlock(id="night", name="夜间", start_time="22:00", end_time="08:00", target_temp=19.5),
    ]
    night_dt = datetime(2026, 12, 2, 23, 30)
    name, target, _, _ = resolve_active_schedule(night_dt, blocks, ManualOverride(active=False))
    assert name == "夜间"
    assert target == 19.5

    ov = ManualOverride(
        active=True,
        target_temp=22.5,
        expires_at=(datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
        reason="回家速热",
    )
    name2, target2, _, _ = resolve_active_schedule(night_dt, blocks, ov)
    assert target2 == 22.5
    assert "回家速热" in name2


def test_anti_short_cycle_min_burn_and_trv_choking():
    guard = AntiShortCycleGuard()
    params = ControllerParams(hysteresis_c=0.3, trv_rise_rate_alert_c_per_min=2.0)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=48.0, recommended_command_value=48.0)
    cmd = {"domain": "number", "service": "set_value", "entity_id": "number.flow", "payload": {"entity_id": "number.flow", "value": 48.0}, "value": 48.0}

    t0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    # Boiler starts burning, room is cold
    st1, _, _ = guard.evaluate(t0, 20.0, 21.0, True, 40.0, bd, cmd, params)
    assert st1.state == "burning"

    # Room exceeds deadband -> enters deadband_hold and drops to standby_flow_temp
    st2, _, final_cmd2 = guard.evaluate(t0 + timedelta(minutes=3), 21.5, 21.0, True, 52.0, bd, cmd, params)
    assert st2.state == "deadband_hold"
    assert final_cmd2["value"] == params.standby_flow_temp

    # 1) Cold-start ramp (22.5 -> 44.0 in 2 min toward 45.5 setpoint) must NOT trigger TRV alert
    guard2 = AntiShortCycleGuard()
    bd_45 = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=45.5, recommended_command_value=45.5)
    guard2.evaluate(t0, 19.2, 21.5, True, 22.5, bd_45, cmd, params)
    st_cold, _, _ = guard2.evaluate(t0 + timedelta(minutes=2), 19.2, 21.5, True, 44.0, bd_45, cmd, params)
    assert st_cold.trv_choking_alert is False

    # 2) After 4 min of burning, rapid overshoot past setpoint (45.5 -> 52.0) MUST trigger TRV choking alert
    guard2.evaluate(t0 + timedelta(minutes=3), 19.2, 21.5, True, 45.5, bd_45, cmd, params)
    st_choked, _, _ = guard2.evaluate(t0 + timedelta(minutes=4), 19.2, 21.5, True, 52.0, bd_45, cmd, params)
    assert st_choked.trv_choking_alert is True
    assert st_choked.trv_alert_message is not None


def test_guard_flow_temp_climate_uses_temperature_key():
    guard = AntiShortCycleGuard()
    params = ControllerParams(min_flow_temp=34.0, hysteresis_c=0.3)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=42.0, recommended_command_value=42.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 42.0},
        "value": 42.0,
    }
    t0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    # Start burning
    guard.evaluate(t0, 20.0, 21.0, True, 40.0, bd, cmd, params)
    # Trigger deadband_hold while burning -> must keep "temperature" key for climate domain
    st_hold_burn, _, cmd_hold_burn = guard.evaluate(t0 + timedelta(minutes=3), 21.5, 21.0, True, 42.0, bd, cmd, params)
    assert st_hold_burn.state == "deadband_hold"
    assert cmd_hold_burn["payload"] == {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 30.0}
    assert "value" not in cmd_hold_burn["payload"]

    # Trigger deadband_hold when idle -> must also keep "temperature" key
    guard_idle = AntiShortCycleGuard()
    st_hold, _, cmd_hold = guard_idle.evaluate(t0, 21.5, 21.0, False, 25.0, bd, cmd, params)
    assert st_hold.state == "deadband_hold"
    assert cmd_hold["payload"] == {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 30.0}
    assert "value" not in cmd_hold["payload"]


def test_smart_preheat_early_coast_and_bedtime_ramp_down():
    day_blk = ScheduleBlock(
        id="day",
        name="白天",
        start_time="07:30",
        end_time="22:00",
        target_temp=21.0,
        room_weights={"living": 0.8, "bedroom": 0.2},
        preheat_enabled=True,
        max_preheat_minutes=120,
    )
    night_blk = ScheduleBlock(
        id="night",
        name="夜间",
        start_time="22:00",
        end_time="07:30",
        target_temp=19.5,
        room_weights={"living": 0.2, "bedroom": 0.8},
        preheat_enabled=False,
        ramp_down_minutes=120,
        early_coast_minutes=25,
    )
    blocks = [day_blk, night_blk]
    params = ControllerParams(estimated_warmup_rate_c_per_h=1.2)
    ov = ManualOverride(active=False)

    # 1) 05:00 well before preheat window -> steady 19.5°C
    _, t_0500, _, _, phase_0500, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 5, 0), blocks, ov, current_temp=19.5, outdoor_temp=5.0, params=params
    )
    assert phase_0500 == "steady"
    assert t_0500 == 19.5

    # 2) 07:00 inside preheat window -> ramping up between 19.5 and 21.0 and blending weights
    _, t_0700, w_0700, _, phase_0700, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 7, 0), blocks, ov, current_temp=19.5, outdoor_temp=5.0, params=params
    )
    assert phase_0700 == "preheat"
    assert 19.5 < t_0700 < 21.0
    assert 0.2 < w_0700["living"] < 0.8

    # Anti-flapping check: even if room temp rises to 20.8°C at 07:10, still stays in preheat (monotonic toward 21.0)
    _, t_0710, _, _, phase_0710, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 7, 10), blocks, ov, current_temp=20.8, outdoor_temp=5.0, params=params
    )
    assert phase_0710 == "preheat"
    assert t_0710 >= t_0700

    # 3) Colder outdoor (-2°C) requires earlier start than warm outdoor (12°C)
    _, t_cold, _, _, phase_cold, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 6, 0), blocks, ov, current_temp=19.5, outdoor_temp=-2.0, params=params
    )
    _, t_warm, _, _, phase_warm, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 6, 0), blocks, ov, current_temp=19.5, outdoor_temp=12.0, params=params
    )
    assert phase_cold == "preheat" and t_cold > 19.5
    assert phase_warm == "steady" and t_warm == 19.5

    # 4) 21:45 inside 25-min early coasting before 22:00 (monotonic slope into ramp-down)
    _, t_2145, _, _, phase_2145, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 21, 45), blocks, ov, current_temp=21.0, outdoor_temp=5.0, params=params
    )
    assert phase_2145 == "early_coast"
    assert 20.6 <= t_2145 < 21.0

    # 5) 23:00 inside 22:00->00:00 ramp-down (monotonic lower than 21:45)
    _, t_2300, w_2300, _, phase_2300, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 2, 23, 0), blocks, ov, current_temp=20.3, outdoor_temp=5.0, params=params
    )
    assert phase_2300 == "ramp_down"
    assert 19.8 <= t_2300 < t_2145
    assert 0.45 <= w_2300["bedroom"] <= 0.65

    # 6) 00:15 ramp-down finished -> steady 19.5°C
    _, t_0015, _, _, phase_0015, _ = resolve_schedule_with_ramps(
        datetime(2026, 12, 3, 0, 15), blocks, ov, current_temp=19.6, outdoor_temp=5.0, params=params
    )
    assert phase_0015 == "steady"
    assert t_0015 == 19.5


def test_guard_startup_no_false_lock_and_mode_a_idle_sync():
    guard = AntiShortCycleGuard()
    params = ControllerParams(min_flow_temp=40.0)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=50.5, recommended_command_value=50.5)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 50.5},
        "value": 50.5,
    }
    t0 = datetime(2026, 12, 2, 17, 15, tzinfo=timezone.utc)
    # Initial observation with idle boiler must NOT trigger off_locked
    st0, should_send0, _ = guard.evaluate(t0, 19.3, 21.0, False, 28.5, bd, cmd, params)
    assert st0.state == "idle"
    assert st0.lock_remaining_sec == 0
    assert should_send0 is True

    # Observed transition burning -> idle in Mode A: keeps syncing flow setpoint (Vaillant S.08 hardware handles wait)
    guard.evaluate(t0 + timedelta(minutes=1), 19.3, 21.0, True, 44.0, bd, cmd, params)
    st_idle, should_send_idle, _ = guard.evaluate(t0 + timedelta(minutes=3), 19.3, 21.0, False, 40.0, bd, cmd, params)
    assert st_idle.state == "idle"
    assert should_send_idle is True


def test_sensor_fusion_seed_weighted_history_restores_slope():
    fusion = SensorFusion()
    params = ControllerParams()
    rooms = [RoomSensorConfig(id="entry", name="入口", temp_entity="sensor.entry", default_weight=1.0)]
    now = datetime(2026, 12, 2, 17, 20, tzinfo=timezone.utc)
    fusion.seed_weighted_history([
        (now - timedelta(minutes=15), 19.0),
        (now - timedelta(minutes=10), 19.1),
        (now - timedelta(minutes=5), 19.2),
    ])
    wt, slope, _ = fusion.compute(now, {"sensor.entry": {"state": "19.3"}}, rooms, {"entry": 1.0}, params)
    assert wt == 19.3
    assert slope > 0.8


def test_offline_sensor_curve_simulation_partial_and_total(tmp_path):
    from app.database import Database

    fusion = SensorFusion()
    params = ControllerParams(sensor_stale_minutes=60)
    rooms = [
        RoomSensorConfig(id="bedroom", name="卧室", temp_entity="sensor.bed", default_weight=0.5),
        RoomSensorConfig(id="entry", name="入口", temp_entity="sensor.entry", default_weight=0.5),
    ]
    t0 = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)
    # 1) Learn cross-room offset: bedroom is consistently 1.0°C warmer than entry (20.0 vs 19.0)
    for i in range(5):
        fusion.compute(
            t0 + timedelta(minutes=i),
            {
                "sensor.bed": {"state": "20.0", "last_updated": (t0 + timedelta(minutes=i)).isoformat()},
                "sensor.entry": {"state": "19.0", "last_updated": (t0 + timedelta(minutes=i)).isoformat()},
            },
            rooms,
            {"bedroom": 0.5, "entry": 0.5},
            params,
        )

    # 2) Partial offline: bedroom becomes unavailable while entry warms to 19.6 -> bedroom simulates ~20.4+ (offset + RC)
    fusion.compute(
        t0 + timedelta(minutes=9),
        {
            "sensor.bed": {"state": "unavailable"},
            "sensor.entry": {"state": "19.3", "last_updated": (t0 + timedelta(minutes=9)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
        boiler_burning=True,
        flow_temp=50.0,
        outdoor_temp=10.0,
        dt_seconds=60.0,
    )
    wt_part, _, rds_part = fusion.compute(
        t0 + timedelta(minutes=10),
        {
            "sensor.bed": {"state": "unavailable"},
            "sensor.entry": {"state": "19.6", "last_updated": (t0 + timedelta(minutes=10)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
        boiler_burning=True,
        flow_temp=50.0,
        outdoor_temp=10.0,
        dt_seconds=60.0,
    )
    bed_part = next(r for r in rds_part if r.id == "bedroom")
    assert bed_part.simulated is True
    assert bed_part.stale is True
    assert bed_part.temperature is not None and bed_part.temperature > 20.0
    assert wt_part is not None

    # 3) Total offline: both sensors stale/unavailable -> RC thermal propagation keeps running smoothly
    wt_all, _, rds_all = fusion.compute(
        t0 + timedelta(minutes=12),
        {
            "sensor.bed": {"state": "unavailable"},
            "sensor.entry": {"state": "19.6", "last_updated": (t0 - timedelta(minutes=90)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
        boiler_burning=True,
        flow_temp=52.0,
        outdoor_temp=8.0,
        dt_seconds=120.0,
    )
    assert all(r.simulated and r.stale for r in rds_all)
    assert wt_all is not None and 18.0 <= wt_all <= 24.0

    # 4) Recovery debounce + smooth 3-min re-entry + plausibility + last_reported
    # 4a) Implausible spike (99.0) is rejected as stale
    _, _, rds_spike = fusion.compute(
        t0 + timedelta(minutes=13),
        {
            "sensor.bed": {"state": "99.0", "last_reported": (t0 + timedelta(minutes=13)).isoformat()},
            "sensor.entry": {"state": "19.7", "last_reported": (t0 + timedelta(minutes=13)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
    )
    assert next(r for r in rds_spike if r.id == "bedroom").simulated is True
    # Note: entry just got its 1st valid reading (still debouncing), check 2nd valid reading confirms entry
    # 4b) 1st valid reading for bedroom is debounced (still simulated=True), entry confirms on 2nd reading
    _, _, rds_blip = fusion.compute(
        t0 + timedelta(minutes=14),
        {
            "sensor.bed": {"state": "18.8", "last_reported": (t0 + timedelta(minutes=14)).isoformat()},
            "sensor.entry": {
                "state": "19.7",
                "last_updated": (t0 - timedelta(minutes=90)).isoformat(),
                "last_reported": (t0 + timedelta(minutes=14)).isoformat(),
            },
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
    )
    assert next(r for r in rds_blip if r.id == "bedroom").simulated is True
    assert next(r for r in rds_blip if r.id == "entry").simulated is False

    # 4c) 2nd consecutive valid reading confirms bedroom recovery with smooth re-entry blend (no false open_window!)
    _, _, rds_rec = fusion.compute(
        t0 + timedelta(minutes=15),
        {
            "sensor.bed": {"state": "18.8", "last_reported": (t0 + timedelta(minutes=15)).isoformat()},
            "sensor.entry": {"state": "19.7", "last_reported": (t0 + timedelta(minutes=15)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
    )
    bed_rec = next(r for r in rds_rec if r.id == "bedroom")
    assert bed_rec.simulated is False
    assert bed_rec.open_window is False
    assert bed_rec.temperature is not None and bed_rec.temperature > 18.8

    # 4d) 90s into re-entry -> midpoint blend between sim and 18.8; after 4 min -> exact 18.8
    _, _, rds_mid = fusion.compute(
        t0 + timedelta(minutes=16, seconds=30),
        {
            "sensor.bed": {"state": "18.8", "last_reported": (t0 + timedelta(minutes=16, seconds=30)).isoformat()},
            "sensor.entry": {"state": "19.7", "last_reported": (t0 + timedelta(minutes=16, seconds=30)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
    )
    bed_mid = next(r for r in rds_mid if r.id == "bedroom")
    assert bed_mid.open_window is False
    assert 18.8 < (bed_mid.temperature or 0.0) < (bed_rec.temperature or 99.0)

    _, _, rds_final = fusion.compute(
        t0 + timedelta(minutes=19),
        {
            "sensor.bed": {"state": "18.8", "last_reported": (t0 + timedelta(minutes=19)).isoformat()},
            "sensor.entry": {"state": "19.7", "last_reported": (t0 + timedelta(minutes=19)).isoformat()},
        },
        rooms,
        {"bedroom": 0.5, "entry": 0.5},
        params,
    )
    assert next(r for r in rds_final if r.id == "bedroom").temperature == 18.8

    # 5) 90-day retention pruning deletes >90d rows and keeps recent rows
    db = Database(db_path=tmp_path / "prune.db")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=95)).isoformat()
    new_ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    db.insert_telemetry(old_ts, 5.0, 5.0, 20.0, 21.0, 0.0, 40.0, 35.0, True, "flow_temp", 40.0, 40.0, "active", {}, "old")
    db.insert_telemetry(new_ts, 5.0, 5.0, 20.5, 21.0, 0.0, 40.0, 35.0, True, "flow_temp", 40.0, 40.0, "active", {}, "new")
    db.insert_action(old_ts, "active", "flow_temp", "climate.test", "climate.set_temperature", {}, True, "old")
    db.insert_action(new_ts, "active", "flow_temp", "climate.test", "climate.set_temperature", {}, True, "new")
    res = db.prune_old_records(retention_days=90)
    assert res["telemetry_deleted"] == 1
    assert res["actions_deleted"] == 1
    assert db.count_telemetry() == 1
    assert len(db.query_actions()) == 1


def test_joint_temp_humidity_heartbeat_keeps_steady_device_online():
    fusion = SensorFusion()
    params = ControllerParams(sensor_stale_minutes=120)
    rooms = [
        RoomSensorConfig(
            id="purifier",
            name="客厅(空净Pro)",
            temp_entity="sensor.purifier_temp",
            humidity_entity="sensor.purifier_hum",
            default_weight=1.0,
        )
    ]
    now = datetime(2026, 12, 2, 17, 45, tzinfo=timezone.utc)
    # Temp stayed flat for 3 hours, but paired humidity reported 1 min ago -> stays online!
    wt, _, rds = fusion.compute(
        now,
        {
            "sensor.purifier_temp": {
                "state": "18.7",
                "last_reported": (now - timedelta(hours=3)).isoformat(),
            },
            "sensor.purifier_hum": {
                "state": "75",
                "last_reported": (now - timedelta(minutes=1)).isoformat(),
            },
        },
        rooms,
        {"purifier": 1.0},
        params,
    )
    assert wt == 18.7
    assert rds[0].stale is False
    assert rds[0].simulated is False

    # Both temp and humidity >2h old -> device truly stale -> enters curve simulation
    _, _, rds2 = fusion.compute(
        now,
        {
            "sensor.purifier_temp": {
                "state": "18.7",
                "last_reported": (now - timedelta(hours=3)).isoformat(),
            },
            "sensor.purifier_hum": {
                "state": "75",
                "last_reported": (now - timedelta(hours=3)).isoformat(),
            },
        },
        rooms,
        {"purifier": 1.0},
        params,
    )
    assert rds2[0].stale is True
    assert rds2[0].simulated is True


def test_median_despiker_and_upward_spike_isolation():
    fusion = SensorFusion()
    params = ControllerParams(max_step_jump_c=1.5)
    rooms = [
        RoomSensorConfig(id="dehum", name="除湿机房", temp_entity="sensor.dehum", default_weight=0.5),
        RoomSensorConfig(id="entry", name="入口", temp_entity="sensor.entry", default_weight=0.5),
    ]
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)

    # 1) Normal gradual rise (19.0 -> 19.1 -> 19.2) passes with zero lag
    for idx, v in enumerate((19.0, 19.1, 19.2)):
        _, _, rds = fusion.compute(
            t0 + timedelta(minutes=idx),
            {"sensor.dehum": {"state": "20.0"}, "sensor.entry": {"state": str(v)}},
            rooms,
            {"dehum": 0.5, "entry": 0.5},
            params,
        )
    assert next(r for r in rds if r.id == "entry").temperature == 19.2

    # 2) Single-sample glitch on entry (19.2 -> 19.8 -> 19.2) is squashed by 3-point median
    _, _, rds_glitch = fusion.compute(
        t0 + timedelta(minutes=3),
        {"sensor.dehum": {"state": "20.0"}, "sensor.entry": {"state": "19.8"}},
        rooms,
        {"dehum": 0.5, "entry": 0.5},
        params,
    )
    assert next(r for r in rds_glitch if r.id == "entry").temperature == 19.2

    # 3) Sudden upward spike on dehumidifier room (20.0 -> 22.0) -> spike_rejected=True, 0% weight in weighted_temp
    wt_spike, _, rds_spike = fusion.compute(
        t0 + timedelta(minutes=4),
        {"sensor.dehum": {"state": "22.0"}, "sensor.entry": {"state": "19.2"}},
        rooms,
        {"dehum": 0.5, "entry": 0.5},
        params,
    )
    dehum_rd = next(r for r in rds_spike if r.id == "dehum")
    assert dehum_rd.spike_rejected is True
    assert dehum_rd.effective_weight == 0.0
    assert wt_spike == 19.2  # completely protected from 22.0 jump!

    # 4) After 5 consecutive sustained readings at 22.0, smoothly transitions in via reentry blend
    for step in range(4):
        wt_hold, _, rds_hold = fusion.compute(
            t0 + timedelta(minutes=5 + step),
            {"sensor.dehum": {"state": "22.0"}, "sensor.entry": {"state": "19.2"}},
            rooms,
            {"dehum": 0.5, "entry": 0.5},
            params,
        )
    dehum_confirmed = next(r for r in rds_hold if r.id == "dehum")
    assert dehum_confirmed.spike_rejected is False
    assert dehum_confirmed.temperature == 20.0  # starts smooth blend at previous clean temp


def test_guard_standby_flow_temp_and_deadband_s08():
    guard = AntiShortCycleGuard()
    params = ControllerParams(min_flow_temp=40.0, standby_flow_temp=30.0, hysteresis_c=0.3)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=46.0, recommended_command_value=46.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 46.0},
        "value": 46.0,
    }
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)

    # 1) Inside deadband [20.7, 21.3] even when boiler is briefly idle (Vaillant S.08) -> stays "idle", NOT deadband_hold
    st_idle, _, out_idle = guard.evaluate(
        t0, 21.0, 21.0, False, 39.0, bd, cmd, params, schedule_phase="steady", boiler_min_flow_temp=30.0
    )
    assert st_idle.state == "idle"
    assert out_idle["value"] == 46.0

    # 2) Exceeds hysteresis upper bound (21.35 >= 21.0 + 0.3) -> enters deadband_hold and sends standby_flow_temp=30.0
    st_hold, _, out_hold = guard.evaluate(
        t0 + timedelta(minutes=6), 21.35, 21.0, True, 44.0, bd, cmd, params, schedule_phase="steady", boiler_min_flow_temp=30.0
    )
    assert st_hold.state == "deadband_hold"
    assert out_hold["value"] == 30.0
    assert out_hold["payload"]["temperature"] == 30.0

    # 3) Drops back within deadband (20.9) -> still holds at 30.0 until <= 20.7 (hysteresis)
    st_stay, _, out_stay = guard.evaluate(
        t0 + timedelta(minutes=12), 20.9, 21.0, False, 32.0, bd, cmd, params, schedule_phase="steady", boiler_min_flow_temp=30.0
    )
    assert st_stay.state == "deadband_hold"
    assert out_stay["value"] == 30.0

    # 4) During ramp_down (e.g. target=20.2, room=20.4 > 20.2+0.1), uses tight threshold and holds standby 30.0
    st_ramp, _, out_ramp = guard.evaluate(
        t0 + timedelta(minutes=18), 20.4, 20.2, False, 32.0, bd, cmd, params, schedule_phase="ramp_down", boiler_min_flow_temp=30.0
    )
    assert st_ramp.state == "deadband_hold"
    assert out_ramp["value"] == 30.0

    # Drops below target - 0.15 (20.0) -> exits deadband_hold back to heating demand
    st_exit, _, out_exit = guard.evaluate(
        t0 + timedelta(minutes=24), 20.0, 20.2, False, 30.0, bd, cmd, params, schedule_phase="ramp_down", boiler_min_flow_temp=30.0
    )
    assert st_exit.state == "idle"
    assert out_exit["value"] == 46.0


def test_guard_bedtime_coast_above_floor_and_tight_antichill_recovery():
    guard = AntiShortCycleGuard()
    params = ControllerParams(min_flow_temp=40.0, standby_flow_temp=30.0, hysteresis_c=0.3)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=50.0, recommended_command_value=50.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 50.0},
        "value": 50.0,
    }
    t0 = datetime(2026, 12, 2, 22, 45, tzinfo=timezone.utc)

    # 1) Bedtime ramp_down (ramp=20.35, final night target=19.5, room=20.15):
    # room is slightly below ramp (-0.2) yet well above 19.5 -> coasts at 30.0°C to save gas
    st_coast, _, out_coast = guard.evaluate(
        t0, 20.15, 20.35, False, 33.5, bd, cmd, params,
        schedule_phase="ramp_down", boiler_min_flow_temp=30.0, coast_floor_temp=19.5
    )
    assert st_coast.state == "deadband_hold"
    assert out_coast["value"] == 30.0
    assert "滑行降温" in st_coast.reason

    # 2) If room cools to 19.4 (<= floor 19.5 - 0.1), wakes up early to prevent chill
    st_wake, _, out_wake = guard.evaluate(
        t0 + timedelta(minutes=30), 19.4, 19.7, False, 30.0, bd, cmd, params,
        schedule_phase="ramp_down", boiler_min_flow_temp=30.0, coast_floor_temp=19.5
    )
    assert st_wake.state == "idle"
    assert out_wake["value"] == 50.0

    # 3) Overnight steady (target=19.5, hysteresis=0.3): enters hold at 19.85, wakes early at 19.35 (19.5 - 0.15)
    guard_night = AntiShortCycleGuard()
    st_n_hold, _, out_n_hold = guard_night.evaluate(
        t0 + timedelta(hours=2), 19.85, 19.5, True, 44.0, bd, cmd, params,
        schedule_phase="steady", boiler_min_flow_temp=30.0
    )
    assert st_n_hold.state == "deadband_hold"
    assert out_n_hold["value"] == 30.0

    st_n_wake, _, out_n_wake = guard_night.evaluate(
        t0 + timedelta(hours=3), 19.35, 19.5, False, 30.0, bd, cmd, params,
        schedule_phase="steady", boiler_min_flow_temp=30.0
    )
    assert st_n_wake.state == "idle"
    assert out_n_wake["value"] == 50.0


def test_guard_ignores_dhw_ignitions_and_flow_spikes():
    guard = AntiShortCycleGuard()
    params = ControllerParams(trv_rise_rate_alert_c_per_min=2.0)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=45.0, recommended_command_value=45.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 45.0},
        "value": 45.0,
    }
    t0 = datetime(2026, 12, 2, 15, 30, tzinfo=timezone.utc)

    # Repeated DHW domestic hot water bursts + residual water temperature jump must NOT count as CH cycles or TRV alert
    for i in range(6):
        ts_on = t0 + timedelta(minutes=i * 6)
        st_on, _, _ = guard.evaluate(
            ts_on, 19.8, 20.8, False, 30.0 + i * 5.0, bd, cmd, params, dhw_active=True
        )
        assert st_on.cycles_last_hour == 0
        assert st_on.burning is False
        assert st_on.trv_choking_alert is False

        ts_off = ts_on + timedelta(minutes=2)
        st_off, _, _ = guard.evaluate(
            ts_off, 19.8, 20.8, False, 32.0, bd, cmd, params, dhw_active=False
        )
        assert st_off.cycles_last_hour == 0

    # A genuine CH ignition sustained >= 60s counts as exactly 1 cycle
    guard.evaluate(
        t0 + timedelta(minutes=40), 19.8, 20.8, True, 44.0, bd, cmd, params, dhw_active=False
    )
    st_ch, _, _ = guard.evaluate(
        t0 + timedelta(minutes=41, seconds=5), 19.8, 20.8, True, 46.0, bd, cmd, params, dhw_active=False
    )
    assert st_ch.cycles_last_hour == 1
    assert st_ch.burning is True
    assert st_ch.state == "burning"


def test_guard_thermostat_cadence_protects_burn_and_s08():
    guard = AntiShortCycleGuard()
    params = ControllerParams(min_flow_temp=40.0, standby_flow_temp=30.0, command_min_interval_sec=300, deficit_relax_minutes=0)

    def make_cmd(temp: float):
        bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=temp, recommended_command_value=temp)
        cmd = {
            "domain": "climate",
            "service": "set_temperature",
            "entity_id": "climate.zhi_neng_wang_guan",
            "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": temp},
            "value": temp,
        }
        return bd, cmd

    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    # 1) First command dispatches at 48.0; within ±2.0°C (49.5 / 46.5) even 30 min later must NOT send
    bd48, cmd48 = make_cmd(48.0)
    _, send0, _ = guard.evaluate(
        t0, 20.0, 20.5, False, 34.0, bd48, cmd48, params,
        current_gateway_target=45.0, boiler_burn_status_code=0,
    )
    assert send0 is True
    guard.mark_command_sent(t0, 48.0)

    for probe_t, mins in ((49.5, 30), (46.5, 45)):
        bd_p, cmd_p = make_cmd(probe_t)
        st_p, send_p, _ = guard.evaluate(
            t0 + timedelta(minutes=mins), 20.0, 20.5, False, 34.0, bd_p, cmd_p, params,
            current_gateway_target=48.0, boiler_burn_status_code=0,
        )
        assert send_p is False
        assert st_p.command_throttled is True

    # +2.0°C difference (48.0 -> 50.0) in S.00 dispatches immediately; external drift >=2°C also resyncs
    bd50, cmd50 = make_cmd(50.0)
    _, send_50, _ = guard.evaluate(
        t0 + timedelta(minutes=50), 19.9, 20.5, False, 34.0, bd50, cmd50, params,
        current_gateway_target=48.0, boiler_burn_status_code=0,
    )
    assert send_50 is True
    guard.mark_command_sent(t0 + timedelta(minutes=50), 50.0)

    _, send_drift, _ = guard.evaluate(
        t0 + timedelta(minutes=55), 19.9, 20.5, False, 34.0, bd50, cmd50, params,
        current_gateway_target=42.0, boiler_burn_status_code=0,
    )
    assert send_drift is True
    guard.mark_command_sent(t0 + timedelta(minutes=55), 50.0)

    # 2) While boiler is actively burning (S.04), NEVER disturb — even +5°C jump or entering 30°C standby waits
    t_burn = t0 + timedelta(minutes=57)
    bd55, cmd55 = make_cmd(55.0)
    st_burn_jump, send_burn_jump, _ = guard.evaluate(
        t_burn, 19.5, 20.5, True, 48.0, bd55, cmd55, params,
        current_gateway_target=50.0, boiler_burn_status_code=4,
    )
    assert send_burn_jump is False
    assert "完全不干扰" in st_burn_jump.reason

    st_burn_hold, send_burn_hold, out_burn_hold = guard.evaluate(
        t_burn + timedelta(minutes=2), 20.9, 20.5, True, 52.0, bd50, cmd50, params,
        current_gateway_target=50.0, boiler_burn_status_code=4,
    )
    assert st_burn_hold.state == "deadband_hold"
    assert send_burn_hold is False
    assert "完全不干扰" in st_burn_hold.reason
    assert out_burn_hold["value"] == 30.0

    # Once burn ends (S.07), switching to 30°C standby dispatches immediately
    _, send_after_burn, out_after_burn = guard.evaluate(
        t_burn + timedelta(minutes=3), 20.9, 20.5, False, 49.0, bd50, cmd50, params,
        current_gateway_target=50.0, boiler_burn_status_code=7,
    )
    assert send_after_burn is True
    assert out_after_burn["value"] == 30.0

    # 3) Distinguish S.07/S.08 anti-short-cycling vs S.00 pure idle
    guard2 = AntiShortCycleGuard()
    t1 = datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)
    guard2.evaluate(t1, 20.0, 20.5, True, 48.0, bd48, cmd48, params, current_gateway_target=48.0, boiler_burn_status_code=4)
    guard2.mark_command_sent(t1, 48.0)

    t_end = t1 + timedelta(minutes=3)
    guard2.evaluate(
        t_end, 20.0, 20.5, False, 40.0, bd48, cmd48, params,
        current_gateway_target=48.0, boiler_in_s08=True, boiler_burn_status_code=7,
    )

    # In S.08 at +5m and +10m: upward +2.5°C (48.0 -> 50.5) is blocked, but downward -2.5°C (48.0 -> 45.5) is allowed
    bd505, cmd505 = make_cmd(50.5)
    st_5m, send_5m, _ = guard2.evaluate(
        t_end + timedelta(minutes=5), 19.9, 20.5, False, 35.0, bd505, cmd505, params,
        current_gateway_target=48.0, boiler_in_s08=True, boiler_burn_status_code=8,
    )
    assert send_5m is False
    assert st_5m.lock_remaining_sec > 0
    assert "S.08" in st_5m.reason

    bd455, cmd455 = make_cmd(45.5)
    _, send_down_in_s08, _ = guard2.evaluate(
        t_end + timedelta(minutes=6), 20.2, 20.5, False, 35.0, bd455, cmd455, params,
        current_gateway_target=48.0, boiler_in_s08=True, boiler_burn_status_code=8,
    )
    assert send_down_in_s08 is True

    st_10m, send_10m, _ = guard2.evaluate(
        t_end + timedelta(minutes=10), 19.9, 20.5, False, 33.0, bd505, cmd505, params,
        current_gateway_target=48.0, boiler_in_s08=True, boiler_burn_status_code=8,
    )
    assert send_10m is False
    assert st_10m.lock_remaining_sec > 0

    # Once 15-min window elapses (+16m) in S.08, +2.0°C upward demand dispatches cleanly
    st_16m, send_16m, out_16m = guard2.evaluate(
        t_end + timedelta(minutes=16), 19.9, 20.5, False, 32.0, bd50, cmd50, params,
        current_gateway_target=48.0, boiler_in_s08=True, boiler_burn_status_code=8,
    )
    assert send_16m is True
    assert out_16m["value"] == 50.0
    assert st_16m.lock_remaining_sec == 0

    # In S.00 (pure idle, burn_status_code=0), even 2 min after previous burn, +2.0°C upward dispatches immediately
    guard3 = AntiShortCycleGuard()
    guard3.evaluate(t1, 20.0, 20.5, True, 48.0, bd48, cmd48, params, current_gateway_target=48.0, boiler_burn_status_code=4)
    guard3.mark_command_sent(t1, 48.0)
    guard3.evaluate(t_end, 20.0, 20.5, False, 40.0, bd48, cmd48, params, current_gateway_target=48.0, boiler_burn_status_code=0)
    _, send_s00, out_s00 = guard3.evaluate(
        t_end + timedelta(minutes=2), 19.9, 20.5, False, 30.0, bd50, cmd50, params,
        current_gateway_target=48.0, boiler_burn_status_code=0,
    )
    assert send_s00 is True
    assert out_s00["value"] == 50.0


def test_sibling_device_sensor_heartbeat_keeps_purifier_online():
    fusion = SensorFusion()
    params = ControllerParams(sensor_stale_minutes=120)
    rooms = [
        RoomSensorConfig(
            id="living_room_purifier",
            name="新风",
            temp_entity="sensor.zhimi_cn_78633534_v6_temperature_p_3_3",
            humidity_entity="sensor.zhimi_cn_78633534_v6_relative_humidity_p_3_1",
            default_weight=0.0,
            enabled=True,
        ),
        RoomSensorConfig(
            id="entryway",
            name="客厅",
            temp_entity="sensor.entryway_temp",
            default_weight=1.0,
            enabled=True,
        ),
    ]
    now = datetime(2026, 12, 3, 13, 54, tzinfo=timezone.utc)
    states = {
        "sensor.zhimi_cn_78633534_v6_temperature_p_3_3": {
            "entity_id": "sensor.zhimi_cn_78633534_v6_temperature_p_3_3",
            "state": "18.2",
            "last_reported": (now - timedelta(hours=4)).isoformat(),
        },
        "sensor.zhimi_cn_78633534_v6_relative_humidity_p_3_1": {
            "entity_id": "sensor.zhimi_cn_78633534_v6_relative_humidity_p_3_1",
            "state": "76",
            "last_reported": (now - timedelta(hours=2, minutes=30)).isoformat(),
        },
        "sensor.zhimi_cn_78633534_v6_pm2_5_density_p_3_2": {
            "entity_id": "sensor.zhimi_cn_78633534_v6_pm2_5_density_p_3_2",
            "state": "1",
            "last_reported": (now - timedelta(minutes=10)).isoformat(),
        },
        "sensor.entryway_temp": {
            "entity_id": "sensor.entryway_temp",
            "state": "20.2",
            "last_reported": (now - timedelta(minutes=2)).isoformat(),
        },
    }
    _, _, rds = fusion.compute(now, states, rooms, {"living_room_purifier": 0.0, "entryway": 1.0}, params)
    purifier_rd = next(r for r in rds if r.id == "living_room_purifier")
    assert purifier_rd.stale is False
    assert purifier_rd.simulated is False
    assert purifier_rd.temperature == 18.2

    # If the temperature entity itself becomes unavailable, sibling heartbeat must NOT mask offline state
    states_offline = dict(states)
    states_offline["sensor.zhimi_cn_78633534_v6_temperature_p_3_3"] = {
        "entity_id": "sensor.zhimi_cn_78633534_v6_temperature_p_3_3",
        "state": "unavailable",
        "last_reported": (now - timedelta(minutes=5)).isoformat(),
    }
    _, _, rds_off = fusion.compute(
        now + timedelta(minutes=1), states_offline, rooms, {"living_room_purifier": 0.0, "entryway": 1.0}, params
    )
    purifier_off = next(r for r in rds_off if r.id == "living_room_purifier")
    assert purifier_off.stale is True


def test_blend_weights_normalizes_before_interpolating():
    from app.fusion import _blend_weights

    # When total slider sums differ wildly (sum 1.0 vs sum 0.2), midpoint must still blend 50%/50%
    w_from = {"living": 1.0, "bedroom": 0.0}
    w_to = {"living": 0.0, "bedroom": 0.2}
    blended = _blend_weights(w_from, w_to, 0.5)
    assert blended["living"] == 0.5
    assert blended["bedroom"] == 0.5

    # If one side sums to 0, it safely yields 0.0 without ZeroDivisionError
    blended_zero = _blend_weights({"living": 0.0, "bedroom": 0.0}, w_to, 0.5)
    assert blended_zero["living"] == 0.0
    assert blended_zero["bedroom"] == 0.5


def test_guard_startup_inherits_deadband_hold_above_target_or_standby():
    params = ControllerParams(min_flow_temp=44.0, standby_flow_temp=30.0, hysteresis_c=0.3)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=46.0, recommended_command_value=46.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 46.0},
        "value": 46.0,
    }
    t0 = datetime(2026, 12, 3, 16, 48, tzinfo=timezone.utc)

    # 1) Fresh restart at 20.05°C vs target 19.8°C (+0.25°C, idle): inherits deadband_hold -> 30.0°C
    g1 = AntiShortCycleGuard()
    st1, send1, out1 = g1.evaluate(
        t0, 20.05, 19.8, False, 24.0, bd, cmd, params,
        schedule_phase="steady", boiler_min_flow_temp=30.0, current_gateway_target=46.0,
    )
    assert st1.state == "deadband_hold"
    assert send1 is True
    assert out1["value"] == 30.0

    # 2) Fresh restart at 19.75°C (within deadband, > 19.65) while gateway is already 30.0°C -> keeps 30.0°C hold
    g2 = AntiShortCycleGuard()
    st2, _, out2 = g2.evaluate(
        t0, 19.75, 19.8, False, 24.0, bd, cmd, params,
        schedule_phase="steady", boiler_min_flow_temp=30.0, current_gateway_target=30.0,
    )
    assert st2.state == "deadband_hold"
    assert out2["value"] == 30.0

    # 3) Fresh restart at 19.50°C (below wake margin 19.65) even if gateway was 30.0°C -> wakes up to 46.0°C
    g3 = AntiShortCycleGuard()
    st3, send3, out3 = g3.evaluate(
        t0, 19.50, 19.8, False, 24.0, bd, cmd, params,
        schedule_phase="steady", boiler_min_flow_temp=30.0, current_gateway_target=30.0,
    )
    assert st3.state == "idle"
    assert send3 is True
    assert out3["value"] == 46.0


def test_guard_flame_flicker_debounce_and_delta_t_trv_filter():
    params = ControllerParams(min_flow_temp=44.0, standby_flow_temp=30.0, hysteresis_c=0.3)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=54.0, recommended_command_value=54.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 54.0},
        "value": 54.0,
    }
    t0 = datetime(2026, 12, 7, 0, 10, tzinfo=timezone.utc)

    # 1) Short flicker (< 180s off-gap) and immediate post-DHW handoff (< 90s) do NOT count as new CH cycles
    g = AntiShortCycleGuard()
    g.evaluate(t0, 19.8, 20.5, False, 32.0, bd, cmd, params, return_temp=30.0)
    g.evaluate(t0 + timedelta(minutes=2), 19.8, 20.5, True, 52.0, bd, cmd, params, return_temp=46.0)
    st_c1, _, _ = g.evaluate(
        t0 + timedelta(minutes=3, seconds=5), 19.8, 20.5, True, 53.0, bd, cmd, params, return_temp=47.0
    )
    assert st_c1.cycles_last_hour == 1

    # Cloud status flicker off for 2 min (< 180s) then back on -> stays at 1
    g.evaluate(t0 + timedelta(minutes=4), 19.8, 20.5, False, 48.0, bd, cmd, params, return_temp=44.0)
    g.evaluate(t0 + timedelta(minutes=6), 19.8, 20.5, True, 53.0, bd, cmd, params, return_temp=47.0)
    st_flicker, _, _ = g.evaluate(
        t0 + timedelta(minutes=7, seconds=10), 19.8, 20.5, True, 53.5, bd, cmd, params, return_temp=47.5
    )
    assert st_flicker.cycles_last_hour == 1

    # DHW runs then hands back within 60s -> stays at 1
    g.evaluate(t0 + timedelta(minutes=8), 19.8, 20.5, True, 55.0, bd, cmd, params, dhw_active=True, return_temp=45.0)
    g.evaluate(t0 + timedelta(minutes=9), 19.8, 20.5, False, 45.0, bd, cmd, params, dhw_active=False, return_temp=40.0)
    g.evaluate(t0 + timedelta(minutes=10), 19.8, 20.5, True, 52.0, bd, cmd, params, dhw_active=False, return_temp=46.5)
    st_handoff, _, _ = g.evaluate(
        t0 + timedelta(minutes=11, seconds=10), 19.8, 20.5, True, 53.0, bd, cmd, params, dhw_active=False, return_temp=47.0
    )
    assert st_handoff.cycles_last_hour == 1

    # Sustained off >= 180s then sustained burn >= 60s -> counts as cycle 2
    g.evaluate(t0 + timedelta(minutes=12), 19.8, 20.5, False, 38.0, bd, cmd, params, return_temp=36.0)
    g.evaluate(t0 + timedelta(minutes=15, seconds=10), 19.8, 20.5, True, 52.0, bd, cmd, params, return_temp=46.5)
    st_c2, _, _ = g.evaluate(
        t0 + timedelta(minutes=16, seconds=20), 19.8, 20.5, True, 53.0, bd, cmd, params, return_temp=47.0
    )
    assert st_c2.cycles_last_hour == 2

    # 2) >= 5 cycles/h with healthy small delta_T (<= 8.5°C) must NOT trigger TRV choking alert
    g_healthy = AntiShortCycleGuard()
    t_b = datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)
    g_healthy.evaluate(t_b, 19.8, 20.5, False, 32.0, bd, cmd, params, return_temp=31.0)
    for i in range(6):
        t_on = t_b + timedelta(minutes=i * 8 + 1)
        g_healthy.evaluate(t_on, 19.8, 20.5, True, 54.0, bd, cmd, params, return_temp=48.0)  # dT = 6.0°C
        st_h, _, _ = g_healthy.evaluate(
            t_on + timedelta(minutes=1, seconds=10), 19.8, 20.5, True, 55.0, bd, cmd, params, return_temp=49.0
        )
        g_healthy.evaluate(t_on + timedelta(minutes=3), 19.8, 20.5, False, 35.0, bd, cmd, params, return_temp=34.0)
    assert st_h.cycles_last_hour == 6
    assert st_h.trv_choking_alert is False

    # 3) >= 5 cycles/h with high delta_T (> 8.5°C) MUST trigger TRV choking alert
    g_choked = AntiShortCycleGuard()
    g_choked.evaluate(t_b, 19.8, 20.5, False, 32.0, bd, cmd, params, return_temp=22.0)
    for i in range(6):
        t_on = t_b + timedelta(minutes=i * 8 + 1)
        g_choked.evaluate(t_on, 19.8, 20.5, True, 58.0, bd, cmd, params, return_temp=42.0)  # dT = 16.0°C
        st_bad, _, _ = g_choked.evaluate(
            t_on + timedelta(minutes=1, seconds=10), 19.8, 20.5, True, 59.0, bd, cmd, params, return_temp=43.0
        )
        g_choked.evaluate(t_on + timedelta(minutes=3), 19.8, 20.5, False, 35.0, bd, cmd, params, return_temp=25.0)
    assert st_bad.cycles_last_hour == 6
    assert st_bad.trv_choking_alert is True


def test_guard_dhw_blocks_dispatch_and_triggers_post_shower_recovery():
    """DHW pauses CH dispatch and arms a configurable gentle recovery window only after sustained showers."""
    params = ControllerParams(
        min_flow_temp=44.0,
        standby_flow_temp=30.0,
        hysteresis_c=0.3,
        dhw_recovery_min_duration_min=8,
        dhw_recovery_session_gap_min=15,
        dhw_recovery_window_min=25,
    )
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=58.5, recommended_command_value=58.5)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 58.5},
        "value": 58.5,
    }
    t0 = datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc)
    g = AntiShortCycleGuard()

    # 1) 3-minute dishwash (180s < 8 min threshold): blocks CH dispatch while active, does NOT arm recovery
    st_wash, send_wash, _ = g.evaluate(t0, 19.5, 19.8, False, 52.0, bd, cmd, params, dhw_active=True)
    assert send_wash is False
    assert "生活热水运行中" in st_wash.reason
    g.evaluate(t0 + timedelta(seconds=180), 19.5, 19.8, False, 48.0, bd, cmd, params, dhw_active=False)
    assert g.is_post_dhw_recovery(t0 + timedelta(seconds=210)) is False

    # 2) Real shower (two 4.5-min segments = 540s >= 480s, 5-min gap <= 15 min): arms 25-min recovery
    t_s1 = t0 + timedelta(minutes=25)
    g.evaluate(t_s1, 19.4, 19.8, False, 52.0, bd, cmd, params, dhw_active=True)
    g.evaluate(t_s1 + timedelta(seconds=270), 19.4, 19.8, False, 50.0, bd, cmd, params, dhw_active=False)
    assert g.is_post_dhw_recovery(t_s1 + timedelta(minutes=6)) is False

    t_s2 = t_s1 + timedelta(minutes=9, seconds=30)
    st_s2, send_s2, _ = g.evaluate(t_s2, 19.3, 19.8, False, 53.0, bd, cmd, params, dhw_active=True)
    assert send_s2 is False
    assert "生活热水运行中" in st_s2.reason
    t_end = t_s2 + timedelta(seconds=270)
    st_rec, send_rec, _ = g.evaluate(t_end, 19.3, 19.8, False, 45.0, bd, cmd, params, dhw_active=False)
    assert send_rec is True
    assert g.is_post_dhw_recovery(t_end + timedelta(minutes=1)) is True
    assert "柔和恢复采暖" in st_rec.reason

    # 3) Custom 25-min recovery clears automatically after 25 minutes
    assert g.is_post_dhw_recovery(t_end + timedelta(minutes=24)) is True
    assert g.is_post_dhw_recovery(t_end + timedelta(minutes=26)) is False

    # 4) Setting dhw_recovery_window_min=0 disables post-DHW recovery completely
    params_disabled = params.model_copy(update={"dhw_recovery_window_min": 0})
    t_off = t_end + timedelta(minutes=30)
    g.evaluate(t_off, 19.3, 19.8, False, 52.0, bd, cmd, params_disabled, dhw_active=True)
    g.evaluate(t_off + timedelta(seconds=600), 19.3, 19.8, False, 45.0, bd, cmd, params_disabled, dhw_active=False)
    assert g.is_post_dhw_recovery(t_off + timedelta(minutes=11)) is False


def test_guard_deduplicates_inflight_standby_during_s08_cloud_lag():
    """Repeated WS wakeups within 60s of dispatching 30°C standby during S.08 must not re-send while cloud lags."""
    params = ControllerParams(min_flow_temp=44.0, standby_flow_temp=30.0, hysteresis_c=0.2)
    bd = ControllerBreakdown(active_driver_mode="flow_temp", desired_flow_temp=65.0, recommended_command_value=65.0)
    cmd = {
        "domain": "climate",
        "service": "set_temperature",
        "entity_id": "climate.zhi_neng_wang_guan",
        "payload": {"entity_id": "climate.zhi_neng_wang_guan", "temperature": 65.0},
        "value": 65.0,
    }
    t0 = datetime(2026, 12, 14, 16, 36, 51, tzinfo=timezone.utc)
    g = AntiShortCycleGuard()

    # First dispatch: enters night deadband hold (19.9 >= 19.7 + 0.1) during S.08 lockout -> sends 30.0°C
    st1, send1, final1 = g.evaluate(
        t0, 19.9, 19.7, False, 48.0, bd, cmd, params,
        current_gateway_target=65.0,
        boiler_in_s08=True,
        boiler_burn_status_code=8,
        night_schedule_active=True,
    )
    assert send1 is True
    assert final1["value"] == 30.0
    g.mark_command_sent(t0, 30.0)

    # 10s & 14s later: WS triggers again before Vaillant cloud updates current_gateway_target (still 65.0)
    st2, send2, _ = g.evaluate(
        t0 + timedelta(seconds=10), 19.9, 19.7, False, 47.5, bd, cmd, params,
        current_gateway_target=65.0,
        boiler_in_s08=True,
        boiler_burn_status_code=8,
        night_schedule_active=True,
    )
    assert send2 is False
    assert st2.command_throttled is True
    assert st2.command_cooldown_sec == 50

    st3, send3, _ = g.evaluate(
        t0 + timedelta(seconds=14), 19.9, 19.7, False, 47.2, bd, cmd, params,
        current_gateway_target=65.0,
        boiler_in_s08=True,
        boiler_burn_status_code=8,
        night_schedule_active=True,
    )
    assert send3 is False
    assert st3.command_throttled is True

    # After 60s if cloud still never reflected 30.0°C, allow resend
    st4, send4, final4 = g.evaluate(
        t0 + timedelta(seconds=61), 19.9, 19.7, False, 46.0, bd, cmd, params,
        current_gateway_target=65.0,
        boiler_in_s08=True,
        boiler_burn_status_code=8,
        night_schedule_active=True,
    )
    assert send4 is True
    assert final4["value"] == 30.0









