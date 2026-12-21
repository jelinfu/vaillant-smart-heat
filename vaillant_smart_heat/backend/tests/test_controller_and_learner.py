"""Tests for dual-loop controller, 24h closed-loop simulation, and self-learning rollback."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

from app.controller import DualLoopController
from app.database import Database
from app.learner import SelfLearningEngine
from app.models import BoilerStatus, ControllerParams, EntityBinding


def test_controller_mode_c_virtual_setpoint_offset():
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.vaillant_main", driver_mode="setpoint_offset")
    params = ControllerParams()
    # Vaillant panel says 23.0°C (near radiator) while real weighted room temp is 19.5°C, target 21.0°C
    boiler = BoilerStatus(burning=False, climate_current_temp=23.0, climate_target_temp=21.0)
    bd, cmd = ctrl.compute(
        weighted_temp=19.5,
        target_temp=21.0,
        indoor_slope_c_per_h=-0.2,
        outdoor_temp=2.0,
        forecast_temp_2h=1.0,
        params=params,
        entities=entities,
        boiler=boiler,
    )
    assert bd.active_driver_mode == "setpoint_offset"
    # Virtual setpoint must be raised well above panel reading (23.0) so Vaillant fires!
    assert cmd["value"] > 23.5
    assert cmd["domain"] == "climate"


def test_controller_mode_a_via_flow_temp_climate():
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="auto")
    params = ControllerParams()
    boiler = BoilerStatus(burning=False, flow_temp=22.0, return_temp=22.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    bd, cmd = ctrl.compute(
        weighted_temp=19.1,
        target_temp=21.2,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=10.0,
        forecast_temp_2h=9.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
    )
    assert bd.active_driver_mode == "flow_temp"
    assert cmd["domain"] == "climate"
    assert cmd["service"] == "set_temperature"
    assert 34.0 <= cmd["value"] <= 62.0
    assert "temperature" in cmd["payload"]



def test_24h_closed_loop_simulation_and_self_learning(tmp_path):
    db = Database(db_path=tmp_path / "sim.db")
    ctrl = DualLoopController()
    entities = EntityBinding(flow_temp_number="number.flow", driver_mode="flow_temp")
    params = ControllerParams(curve_slope=1.05, curve_intercept=23.0, kd=2.6)

    room_t = 19.0
    slope = 0.0
    t0 = datetime.now(timezone.utc) - timedelta(hours=24)

    for step in range(288):  # 24h @ 5 min steps
        ts = t0 + timedelta(minutes=5 * step)
        t_out = 4.0 + 3.0 * math.sin(step / 45.0)
        t_fc = 4.0 + 3.0 * math.sin((step + 24) / 45.0)
        target = 21.0
        boiler = BoilerStatus(burning=True, flow_temp=42.0)

        bd, _ = ctrl.compute(
            weighted_temp=room_t,
            target_temp=target,
            indoor_slope_c_per_h=slope,
            outdoor_temp=t_out,
            forecast_temp_2h=t_fc,
            params=params,
            entities=entities,
            boiler=boiler,
            dt_seconds=300.0,
        )
        # Plant thermal update
        flow = bd.desired_flow_temp
        burning = (target - room_t) > -0.25
        heat_in = 0.043 * (flow - room_t) if burning else 0.0
        loss = 0.028 * (room_t - t_out)
        next_t = room_t + (heat_in - loss) * (5.0 / 60.0)
        slope = (next_t - room_t) * 12.0
        room_t = next_t

        db.insert_telemetry(
            ts=ts.isoformat(),
            outdoor_temp=t_out,
            forecast_temp_2h=t_fc,
            weighted_temp=round(room_t, 2),
            target_temp=target,
            indoor_slope_c_per_h=round(slope, 3),
            flow_temp=round(flow, 1),
            return_temp=round(flow - 7.0, 1),
            boiler_burning=burning,
            active_driver_mode="flow_temp",
            recommended_output=flow,
            applied_output=flow,
            control_mode="active",
            room_temps={"living": round(room_t, 2)},
            guard_reason="ok",
        )

    # Verify convergence near 21.0°C without runaway overshoot
    assert 20.5 <= room_t <= 21.5

    learner = SelfLearningEngine(db)
    snap, tuned = learner.run_review(params, hours=48, apply_changes=True)
    assert snap.id is not None
    assert snap.rmse < 1.0
    assert snap.max_overshoot < 0.6
    assert 0.01 <= tuned.curve_slope <= 3.5

    # Verify rollback restores original params
    restored = learner.apply_param_dict(tuned, snap.old_params)
    assert restored.curve_slope == params.curve_slope
    assert restored.curve_intercept == params.curve_intercept


def test_warmup_boost_and_thermodynamic_30m_prediction():
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="auto")
    params = ControllerParams(curve_intercept=32.0, min_flow_temp=40.0, max_flow_temp=62.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    # Large deficit (19.3 vs 21.0) on mild 19°C day -> boost pushes flow >= 49°C and forward prediction > 19.3
    boiler_idle = BoilerStatus(burning=False, flow_temp=28.5)
    bd_large, _ = ctrl.compute(
        weighted_temp=19.3,
        target_temp=21.0,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=19.0,
        forecast_temp_2h=18.5,
        params=params,
        entities=entities,
        boiler=boiler_idle,
        climate_attrs=climate_attrs,
    )
    assert bd_large.desired_flow_temp >= 49.0
    assert bd_large.trend_prediction_30m > 19.3

    # Small deficit (20.6 vs 21.0) -> no boost added (stays near baseline ~40°C)
    ctrl2 = DualLoopController()
    bd_small, _ = ctrl2.compute(
        weighted_temp=20.6,
        target_temp=21.0,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=19.0,
        forecast_temp_2h=18.5,
        params=params,
        entities=entities,
        boiler=boiler_idle,
        climate_attrs=climate_attrs,
    )
    assert bd_small.desired_flow_temp < 45.0


def test_learner_isolates_dirty_samples_and_migrates_legacy_db(tmp_path):
    import sqlite3
    from app.models import ScheduleBlock

    # 1) Legacy DB without data_quality column migrates cleanly
    legacy_path = tmp_path / "legacy.db"
    with sqlite3.connect(str(legacy_path)) as conn:
        conn.executescript(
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
                boiler_burning INTEGER DEFAULT 0,
                active_driver_mode TEXT,
                recommended_output REAL,
                applied_output REAL,
                control_mode TEXT,
                room_temps_json TEXT,
                guard_reason TEXT
            );
            """
        )
    db = Database(db_path=legacy_path)
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    # Insert 20 clean points tightly around target 21.0°C
    for i in range(20):
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        db.insert_telemetry(ts, 5.0, 5.0, 21.0, 21.0, 0.2, 42.0, 35.0, True, "flow_temp", 42.0, 42.0, "active", {}, "ok", data_quality="clean")
    # Insert 5 extreme dirty points (spike / open_window / simulated) that would ruin RMSE if included
    for j in range(5):
        ts = (t0 + timedelta(minutes=5 * (20 + j))).isoformat()
        tag = ("spike", "open_window", "simulated", "spike,open_window", "simulated")[j]
        db.insert_telemetry(ts, 5.0, 5.0, 35.0 if j % 2 == 0 else 10.0, 21.0, 8.0, 42.0, 35.0, True, "flow_temp", 42.0, 42.0, "active", {}, "dirty", data_quality=tag)

    learner = SelfLearningEngine(db)
    snap, _ = learner.run_review(ControllerParams(), hours=48, apply_changes=False)
    assert snap.rmse == 0.0
    assert snap.max_overshoot == 0.0
    assert "已自动剔除 5 条" in snap.summary


def test_controller_dynamic_d_attenuation():
    ctrl_far = DualLoopController()
    ctrl_near = DualLoopController()
    ctrl_cool = DualLoopController()
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="flow_temp")
    params = ControllerParams(kd=2.8)
    boiler = BoilerStatus(burning=True, flow_temp=47.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    # Large deficit (error=1.0°C) + positive slope (+0.8°C/h): D damping is attenuated
    bd_far, _ = ctrl_far.compute(
        weighted_temp=20.0,
        target_temp=21.0,
        indoor_slope_c_per_h=0.8,
        outdoor_temp=10.0,
        forecast_temp_2h=10.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
    )
    # Near target (error=0.25°C) + same positive slope (+0.8°C/h): full D damping applied
    bd_near, _ = ctrl_near.compute(
        weighted_temp=20.75,
        target_temp=21.0,
        indoor_slope_c_per_h=0.8,
        outdoor_temp=10.0,
        forecast_temp_2h=10.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
    )
    # Cooling room (negative slope=-0.5°C/h): full negative D boosts flow
    bd_cool, _ = ctrl_cool.compute(
        weighted_temp=20.0,
        target_temp=21.0,
        indoor_slope_c_per_h=-0.5,
        outdoor_temp=10.0,
        forecast_temp_2h=10.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
    )
    assert bd_far.d_term < bd_near.d_term
    assert bd_far.d_term < 1.2
    assert bd_near.d_term == round(2.8 * 0.8, 2)
    assert bd_cool.d_term == round(2.8 * -0.5, 2)


def test_controller_caps_reverse_d_boost_during_natural_cooling():
    """Standby/dead-band cooling must not charge up the next ignition (v2.0.7)."""
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="flow_temp")
    params = ControllerParams(kd=2.92, curve_intercept=37.5, curve_slope=1.196)
    boiler = BoilerStatus(burning=False, flow_temp=30.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    def run(weighted: float, slope: float):
        return DualLoopController().compute(
            weighted_temp=weighted,
            target_temp=19.8,
            indoor_slope_c_per_h=slope,
            outdoor_temp=6.5,
            forecast_temp_2h=6.6,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
        )[0]

    # Room still above target while cooling at -0.7°C/h: no reverse-D boost at all
    above = run(20.18, -0.71)
    assert above.d_term == 0.0
    assert above.desired_flow_temp <= above.feedforward_flow_temp

    # Room slightly below target (0.35°C) and cooling at -1.0°C/h: boost capped at 1.0°C
    below = run(19.45, -1.02)
    assert -1.0 <= below.d_term < 0.0
    assert below.desired_flow_temp <= below.feedforward_flow_temp + below.p_term + 1.0 + 0.5

    # Positive slope braking is untouched
    warming = run(19.7, 0.8)
    assert warming.d_term == round(2.92 * 0.8, 2)


def test_learner_excludes_cooldown_coast_from_overshoot_and_rolls_back_warmup_rate(tmp_path):
    db = Database(db_path=tmp_path / "coast_learn.db")
    t0 = datetime.now(timezone.utc) - timedelta(hours=4)

    # 15 steady clean points right on 21.0°C target
    for i in range(15):
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        db.insert_telemetry(
            ts, 12.0, 11.0, 21.0, 21.0, 0.0, 40.0, 35.0, True, "flow_temp", 40.0, 40.0, "active", {}, "双闭环预测稳态运行中"
        )

    # 10 bedtime cooldown/coasting points: target slopes 20.9 -> 19.5 while insulated home cools slower 21.0 -> 20.3
    for j in range(10):
        ts = (t0 + timedelta(minutes=5 * (15 + j))).isoformat()
        tg = round(20.9 - j * 0.15, 2)
        wt = round(21.0 - j * 0.07, 2)
        db.insert_telemetry(
            ts, 12.0, 11.0, wt, tg, -0.4, 30.0, 29.0, False, "flow_temp", 30.0, 30.0, "active", {}, "睡前滑行降温中（下发待机水温 30.0°C 静默省气）"
        )

    params = ControllerParams(kd=2.8, estimated_warmup_rate_c_per_h=1.2)
    learner = SelfLearningEngine(db)
    snap, tuned = learner.run_review(params, hours=48, apply_changes=True)
    assert snap.max_overshoot < 0.05
    assert tuned.kd == params.kd
    assert "estimated_warmup_rate_c_per_h" in snap.old_params
    assert "estimated_warmup_rate_c_per_h" in snap.new_params

    modified = params.model_copy(update={"estimated_warmup_rate_c_per_h": 2.1, "kd": 4.0})
    restored = learner.apply_param_dict(modified, snap.old_params)
    assert restored.estimated_warmup_rate_c_per_h == 1.2
    assert restored.kd == 2.8


def test_controller_clears_positive_integral_and_ignores_negative_slope_in_ramp_down():
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="flow_temp")
    params = ControllerParams(kd=2.8, ki=0.45)
    boiler = BoilerStatus(burning=False, flow_temp=34.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    # Accumulate positive integral during daytime warm-up
    ctrl._integral = 3.5
    bd_coast, _ = ctrl.compute(
        weighted_temp=20.1,
        target_temp=20.35,
        indoor_slope_c_per_h=-0.45,
        outdoor_temp=13.4,
        forecast_temp_2h=13.4,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=30.0,
        allow_integral=True,
        schedule_phase="ramp_down",
    )
    assert ctrl._integral <= 0.01  # daytime positive integral cleared cleanly
    assert bd_coast.d_term == 0.0  # negative weight-shift slope ignored in coasting
    assert bd_coast.i_term <= 0.05


def test_controller_anti_windup_and_equilibrium_hold():
    ctrl = DualLoopController()
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="flow_temp")
    params = ControllerParams(curve_intercept=32.0, min_flow_temp=40.0, max_flow_temp=65.0)
    boiler = BoilerStatus(burning=True, flow_temp=50.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    # 1) Large-deficit warm-up (error = 1.2°C for 1h) must freeze integral at 0.0 (boost handles climb)
    for _ in range(12):
        bd_warm, _ = ctrl.compute(
            weighted_temp=19.3,
            target_temp=20.5,
            indoor_slope_c_per_h=0.3,
            outdoor_temp=18.5,
            forecast_temp_2h=18.0,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=300.0,
        )
    assert ctrl._integral == 0.0
    assert bd_warm.p_term > 5.0  # boost_term active

    # 2) Still below target (20.40 vs 20.50, error=+0.10): must NOT prematurely bleed positive integral
    ctrl._integral = 4.0
    ctrl.compute(
        weighted_temp=20.40,
        target_temp=20.5,
        indoor_slope_c_per_h=0.25,
        outdoor_temp=18.5,
        forecast_temp_2h=18.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert ctrl._integral >= 4.0

    # At target (20.50 vs 20.50, error=0.0) and still warming (+0.25°C/h): excess integral bleeds down smoothly
    ctrl._integral = 4.0
    bd_before, _ = ctrl.compute(
        weighted_temp=20.50,
        target_temp=20.5,
        indoor_slope_c_per_h=0.25,
        outdoor_temp=18.5,
        forecast_temp_2h=18.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    after_first_bleed = ctrl._integral
    assert after_first_bleed < 4.0
    for _ in range(5):
        bd_bleed, _ = ctrl.compute(
            weighted_temp=20.50,
            target_temp=20.5,
            indoor_slope_c_per_h=0.25,
            outdoor_temp=18.5,
            forecast_temp_2h=18.5,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=300.0,
        )
    assert ctrl._integral < after_first_bleed
    assert bd_bleed.desired_flow_temp < bd_before.desired_flow_temp

    # 3) Once slope levels off (0.0) or starts dipping (-0.05), integral stops bleeding and holds/nudges up
    held_val = ctrl._integral
    ctrl.compute(
        weighted_temp=20.50,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=18.5,
        forecast_temp_2h=18.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert ctrl._integral >= held_val

    flat_val = ctrl._integral
    ctrl.compute(
        weighted_temp=20.45,
        target_temp=20.5,
        indoor_slope_c_per_h=-0.05,
        outdoor_temp=18.5,
        forecast_temp_2h=18.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert ctrl._integral >= flat_val


def test_learner_uses_post_change_window_and_db_prune_checkpoints_wal(tmp_path):
    db = Database(db_path=tmp_path / "post_change.db")
    now = datetime.now(timezone.utc)

    # Pre-change noisy samples 18h..8h ago: severe cold bias & +0.7°C overshoot
    for i in range(20):
        ts = (now - timedelta(hours=18) + timedelta(minutes=30 * i)).isoformat()
        wt = 19.3 if i % 2 == 0 else 21.2
        db.insert_telemetry(
            ts, 10.0, 10.0, wt, 20.5, 0.0, 50.0, 42.0, False, "flow_temp", 50.0, 50.0, "active", {}, "双闭环预测稳态运行中"
        )

    change_ts = (now - timedelta(hours=7, minutes=30)).isoformat()

    # Post-change 7h clean steady samples right on 20.5°C target
    for j in range(15):
        ts = (now - timedelta(hours=7) + timedelta(minutes=30 * j)).isoformat()
        db.insert_telemetry(
            ts, 12.0, 12.0, 20.5, 20.5, 0.0, 44.5, 40.0, False, "flow_temp", 44.5, 44.5, "active", {}, "双闭环预测稳态运行中"
        )

    params = ControllerParams(curve_intercept=35.5, curve_slope=1.2, kd=3.0)
    learner = SelfLearningEngine(db)
    snap, _ = learner.run_review(params, hours=24, apply_changes=False, since_ts=change_ts)

    assert snap.status == "no_change"
    assert snap.rmse < 0.05
    assert snap.max_overshoot == 0.0
    assert "上次调参后的" in snap.summary
    assert "无需调整" in snap.summary

    # Verify retention pruning + WAL truncation runs cleanly and removes expired telemetry
    db.insert_telemetry(
        (now - timedelta(days=120)).isoformat(),
        5.0,
        5.0,
        20.0,
        20.5,
        0.0,
        45.0,
        38.0,
        False,
        "flow_temp",
        45.0,
        45.0,
        "active",
        {},
        "过期数据",
    )
    res = db.prune_old_records(retention_days=90)
    assert res["telemetry_deleted"] >= 1


def test_learner_deduplicates_identical_consecutive_proposals(tmp_path):
    db = Database(db_path=tmp_path / "dedupe.db")
    now = datetime.now(timezone.utc)

    # Cold biased data -> pending proposal
    for i in range(18):
        ts = (now - timedelta(minutes=10 * (18 - i))).isoformat()
        db.insert_telemetry(
            ts, 8.0, 8.0, 19.8, 20.5, 0.2, 48.0, 40.0, True, "flow_temp", 48.0, 48.0, "active", {}, "稳态"
        )

    params = ControllerParams(curve_intercept=35.5, curve_slope=1.2, kd=3.0)
    learner = SelfLearningEngine(db)
    s1, _ = learner.run_review(params, hours=24, apply_changes=False)
    s2, _ = learner.run_review(params, hours=24, apply_changes=False)
    assert s1.status == "pending"
    assert s2.id == s1.id
    assert len(db.query_learning_history()) == 1

    # Steady no_change data -> should also deduplicate consecutive no_change rows
    db.clear_all_telemetry()
    for i in range(18):
        ts = (now - timedelta(minutes=10 * (18 - i))).isoformat()
        db.insert_telemetry(
            ts, 12.0, 12.0, 20.5, 20.5, 0.0, 44.5, 40.0, False, "flow_temp", 44.5, 44.5, "active", {}, "稳态"
        )
    n1, _ = learner.run_review(params, hours=24, apply_changes=False)
    n2, _ = learner.run_review(params, hours=24, apply_changes=False)
    assert n1.status == "no_change"
    assert n2.id == n1.id
    assert len(db.query_learning_history()) == 1


def test_preheat_flow_floor_on_mild_outdoor():
    ctrl_preheat = DualLoopController()
    ctrl_steady = DualLoopController()
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="auto")
    params = ControllerParams(curve_intercept=35.5, curve_slope=1.2, min_flow_temp=44.0, max_flow_temp=62.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    boiler = BoilerStatus(burning=False, flow_temp=35.0)

    bd_preheat, _ = ctrl_preheat.compute(
        weighted_temp=19.9,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=18.0,
        forecast_temp_2h=17.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        schedule_phase="preheat",
    )
    bd_steady, _ = ctrl_steady.compute(
        weighted_temp=19.9,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=18.0,
        forecast_temp_2h=17.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        schedule_phase="steady",
    )
    assert bd_preheat.desired_flow_temp >= 50.0
    assert bd_preheat.desired_flow_temp > bd_steady.desired_flow_temp


def test_learner_ignores_eco_target_drop_cooling_overshoot(tmp_path):
    db = Database(db_path=tmp_path / "eco_drop.db")
    now = datetime.now(timezone.utc)

    # First 60 min steady at 20.5°C, then drop target to 19.9°C (eco) for 90 min while room naturally cools 20.4 -> 19.95°C
    for i in range(30):
        ts = (now - timedelta(minutes=5 * (30 - i))).isoformat()
        if i < 12:
            tg = 20.5
            wt = 20.5
        else:
            tg = 19.9
            frac = (i - 12) / 17.0
            wt = round(20.4 - 0.45 * frac, 2)
        db.insert_telemetry(
            ts, 14.0, 14.0, wt, tg, -0.2, 30.0, 28.0, False, "flow_temp", 30.0, 30.0, "active", {}, "节能待机"
        )

    params = ControllerParams(curve_intercept=35.5, curve_slope=1.2, kd=3.04)
    learner = SelfLearningEngine(db)
    snap, tuned = learner.run_review(params, hours=24, apply_changes=True)
    assert snap.max_overshoot <= 0.15
    assert tuned.kd == params.kd


def test_steady_flow_floor_and_moderate_integral_on_mild_outdoor():
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="auto")
    params = ControllerParams(curve_intercept=35.5, curve_slope=1.196, min_flow_temp=44.0, max_flow_temp=65.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}
    boiler = BoilerStatus(burning=False, flow_temp=31.0)

    # 1) Moderate deficit (error=0.62) in steady phase on mild 16°C day -> floor >= 47.5°C, strictly below preheat
    ctrl_steady = DualLoopController()
    bd_steady, _ = ctrl_steady.compute(
        weighted_temp=19.88,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=16.0,
        forecast_temp_2h=15.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        schedule_phase="steady",
    )
    ctrl_preheat = DualLoopController()
    bd_preheat, _ = ctrl_preheat.compute(
        weighted_temp=19.88,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=16.0,
        forecast_temp_2h=15.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        schedule_phase="preheat",
    )
    assert 47.5 <= bd_steady.desired_flow_temp < 50.0
    assert bd_preheat.desired_flow_temp > bd_steady.desired_flow_temp

    # 2) Small deficit (error=0.40) -> steady floor does NOT trigger
    ctrl_small = DualLoopController()
    bd_small, _ = ctrl_small.compute(
        weighted_temp=20.1,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=16.0,
        forecast_temp_2h=15.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        schedule_phase="steady",
    )
    assert bd_small.desired_flow_temp < 46.0

    # 3) Coasting phase (ramp_down / early_coast) -> steady floor does NOT trigger
    for phase in ("ramp_down", "early_coast"):
        ctrl_coast = DualLoopController()
        bd_coast, _ = ctrl_coast.compute(
            weighted_temp=19.88,
            target_temp=20.5,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=16.0,
            forecast_temp_2h=15.5,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            schedule_phase=phase,
        )
        assert bd_coast.desired_flow_temp < 46.0

    # 4) Integral accumulates gently for 0.6 < error <= 1.0, freezes for error > 1.0
    ctrl_mod = DualLoopController()
    ctrl_mod.compute(
        weighted_temp=19.85,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=16.0,
        forecast_temp_2h=15.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
        schedule_phase="steady",
    )
    assert ctrl_mod._integral > 0.0

    ctrl_large = DualLoopController()
    ctrl_large.compute(
        weighted_temp=19.3,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=16.0,
        forecast_temp_2h=15.5,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
        schedule_phase="steady",
    )
    assert ctrl_large._integral == 0.0


def test_learner_excludes_cumulative_smooth_ramp_down_overshoot(tmp_path):
    db = Database(db_path=tmp_path / "ramp_drop.db")
    now = datetime.now(timezone.utc)

    # 1h steady at 20.5°C, then 2h smooth bedtime ramp-down 20.5 -> 19.8°C (-0.03°C/5min), then 1h cooling at 19.8°C
    for i in range(48):
        ts = (now - timedelta(minutes=5 * (48 - i))).isoformat()
        if i < 12:
            tg = 20.5
            wt = 20.5
        elif i < 36:
            frac = (i - 11) / 24.0
            tg = round(20.5 - 0.7 * frac, 2)
            wt = round(20.48 - 0.25 * frac, 2)
        else:
            tg = 19.8
            frac = (i - 36) / 11.0
            wt = round(20.23 - 0.30 * frac, 2)
        db.insert_telemetry(
            ts, 12.0, 11.5, wt, tg, -0.15, 28.0, 26.0, False, "flow_temp", 30.0, 30.0, "active", {}, "双闭环预测稳态运行中"
        )

    params = ControllerParams(curve_intercept=35.5, curve_slope=1.196, kd=3.04)
    learner = SelfLearningEngine(db)
    snap, tuned = learner.run_review(params, hours=24, apply_changes=True)
    assert snap.max_overshoot <= 0.15
    assert tuned.kd == params.kd






def test_controller_post_dhw_soft_recovery_caps_flow_and_ignores_negative_slope():
    """Post-shower recovery freezes negative-slope boost and caps gentle re-warm flow (v2.0.8)."""
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="flow_temp")
    params = ControllerParams(kd=2.92, curve_intercept=37.5, curve_slope=1.196, min_flow_temp=44.0, max_flow_temp=65.0)
    boiler = BoilerStatus(burning=False, flow_temp=48.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    # Baseline without post_dhw_recovery under tonight's exact conditions hits ~62.8°C
    bd_normal, _ = DualLoopController().compute(
        weighted_temp=19.4,
        target_temp=19.8,
        indoor_slope_c_per_h=-1.02,
        outdoor_temp=6.5,
        forecast_temp_2h=6.6,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
    )
    assert bd_normal.desired_flow_temp > 61.5

    # With post_dhw_recovery=True: negative-slope D boost is zero and flow is capped at feedforward - 2.0 (~58.5°C)
    bd_soft, _ = DualLoopController().compute(
        weighted_temp=19.4,
        target_temp=19.8,
        indoor_slope_c_per_h=-1.02,
        outdoor_temp=6.5,
        forecast_temp_2h=6.6,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        allow_integral=False,
        post_dhw_recovery=True,
    )
    assert bd_soft.d_term == 0.0
    assert bd_soft.desired_flow_temp <= round(bd_soft.feedforward_flow_temp - 2.0, 1) + 0.05

    # Positive-slope braking during post-DHW warm-up still applies normally
    bd_brake, _ = DualLoopController().compute(
        weighted_temp=19.6,
        target_temp=19.8,
        indoor_slope_c_per_h=0.6,
        outdoor_temp=6.5,
        forecast_temp_2h=6.6,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        allow_integral=False,
        post_dhw_recovery=True,
    )
    assert bd_brake.d_term == round(2.92 * 0.6, 2)

    # Large deficit (> 0.6°C) during post-DHW recovery disables boost_term and caps at feedforward + 1.0
    bd_large, _ = DualLoopController().compute(
        weighted_temp=18.9,
        target_temp=19.8,
        indoor_slope_c_per_h=-0.5,
        outdoor_temp=6.5,
        forecast_temp_2h=6.6,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        allow_integral=False,
        post_dhw_recovery=True,
    )
    assert bd_large.desired_flow_temp <= round(bd_large.feedforward_flow_temp + 1.0, 1) + 0.05


def test_controller_conditional_integration_prevents_windup_at_flow_limits():
    """When desired_flow is already pegged at max_flow_temp / min_flow_temp, freeze integral windup."""
    entities = EntityBinding(climate_entity="climate.zhi_neng_wang_guan", driver_mode="flow_temp")
    params = ControllerParams(
        kp=3.2,
        ki=0.45,
        kd=2.92,
        curve_intercept=37.95,
        curve_slope=1.196,
        min_flow_temp=44.0,
        max_flow_temp=65.0,
    )
    boiler = BoilerStatus(burning=False, flow_temp=50.0)
    climate_attrs = {"min_temp": 30.0, "max_temp": 75.0, "target_temp_step": 0.5}

    # Cold snap: outdoor=4.0°C, target=20.5°C -> feedforward alone is ~66.5°C >= max_flow_temp (65.0°C)
    ctrl = DualLoopController()
    for _ in range(20):
        bd, _ = ctrl.compute(
            weighted_temp=20.0,
            target_temp=20.5,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=4.0,
            forecast_temp_2h=4.0,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=300.0,
        )
    assert bd.desired_flow_temp == 65.0
    assert ctrl._integral == 0.0
    assert bd.i_term == 0.0

    # When room overshoots (error < 0), integral is still allowed to unwind normally
    ctrl.restore_integral(2.0)
    bd_unwind, _ = ctrl.compute(
        weighted_temp=20.8,
        target_temp=20.5,
        indoor_slope_c_per_h=0.0,
        outdoor_temp=4.0,
        forecast_temp_2h=4.0,
        params=params,
        entities=entities,
        boiler=boiler,
        climate_attrs=climate_attrs,
        dt_seconds=300.0,
    )
    assert ctrl._integral < 2.0

    # Mild weather pegged at min_flow_temp (44.0°C) with negative error must not wind up negative integral
    ctrl_low = DualLoopController()
    for _ in range(20):
        bd_low, _ = ctrl_low.compute(
            weighted_temp=20.8,
            target_temp=20.5,
            indoor_slope_c_per_h=0.0,
            outdoor_temp=19.0,
            forecast_temp_2h=19.0,
            params=params,
            entities=entities,
            boiler=boiler,
            climate_attrs=climate_attrs,
            dt_seconds=300.0,
        )
    assert bd_low.desired_flow_temp == 44.0
    assert ctrl_low._integral == 0.0

