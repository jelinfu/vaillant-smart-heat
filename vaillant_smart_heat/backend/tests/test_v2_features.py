"""Tests for V2.0 Apple Calendar commute eco, arrival boost, tiered RMB billing, and hydronic balance."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.billing import anchor_gas_billing_config, build_gas_billing_summary
from app.hydronic import analyze_hydronic_balance
from app.main import create_app
from app.models import (
    BoilerStatus,
    ControllerParams,
    GasBillingConfig,
    RoomSensorConfig,
    ScheduleBlock,
    WorkCalendarConfig,
)
from app.work_calendar import (
    BEIJING_TZ,
    evaluate_commute_eco,
    normalize_ics_url,
    parse_ics_shifts,
    parse_occupancy_state,
)


def test_ics_parsing_keywords_all_day_and_folding():
    assert normalize_ics_url("webcal://p12-caldav.icloud.com/test.ics") == "https://p12-caldav.icloud.com/test.ics"
    now_bj = datetime(2026, 12, 6, 10, 0, tzinfo=BEIJING_TZ)
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:全天休息日\r\n"
        "DTSTART;VALUE=DATE:20261206\r\n"
        "DTEND;VALUE=DATE:20261207\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:白\r\n"
        " 班门诊\r\n"
        "DTSTART;TZID=Asia/Shanghai:20261206T090000\r\n"
        "DTEND;TZID=Asia/Shanghai:20261206T180000\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:白班取消\r\n"
        "STATUS:CANCELLED\r\n"
        "DTSTART;TZID=Asia/Shanghai:20261207T090000\r\n"
        "DTEND;TZID=Asia/Shanghai:20261207T180000\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:朋友聚餐\r\n"
        "DTSTART;TZID=Asia/Shanghai:20261206T190000\r\n"
        "DTEND;TZID=Asia/Shanghai:20261206T210000\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    shifts = parse_ics_shifts(ics, "班,值班", now_bj.astimezone(timezone.utc), commute_minutes=35, leave_early_minutes=60)
    assert len(shifts) == 1
    assert shifts[0].summary == "白班门诊"
    assert "08:00:00" in shifts[0].depart_home_iso
    assert "18:35:00" in shifts[0].arrival_home_iso


def test_commute_eco_partner_home_hold_eco_preheat_and_warning():
    now_bj = datetime(2026, 12, 6, 11, 0, tzinfo=BEIJING_TZ)
    now_utc = now_bj.astimezone(timezone.utc)
    ics = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:白班\n"
        "DTSTART;TZID=Asia/Shanghai:20261206T090000\n"
        "DTEND;TZID=Asia/Shanghai:20261206T180000\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    shifts = parse_ics_shifts(ics, "班", now_utc, commute_minutes=35, leave_early_minutes=60)
    cfg = WorkCalendarConfig(
        enabled=True,
        ics_url="https://example.com/work.ics",
        work_keywords="班",
        leave_early_minutes=60,
        commute_minutes=35,
        eco_target_temp=20.0,
        home_occupancy_entity="input_boolean.home_occupied",
    )
    params = ControllerParams(estimated_warmup_rate_c_per_h=0.5)

    # 0) Pre-shift outbound window (08:15 for 09:00 shift, leave_early=60)
    outbound_utc = datetime(2026, 12, 6, 8, 15, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    tgt_out_home, _, _, st_out_home = evaluate_commute_eco(
        now_utc=outbound_utc,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=20.3,
        outdoor_temp=8.0,
        params=params,
        cfg=cfg,
        shifts=shifts,
        home_occupied=True,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert tgt_out_home == 20.5
    assert st_out_home.state == "partner_home_hold"

    tgt_out_away, _, _, st_out_away = evaluate_commute_eco(
        now_utc=outbound_utc,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=20.3,
        outdoor_temp=8.0,
        params=params,
        cfg=cfg,
        shifts=shifts,
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert tgt_out_away == 20.0
    assert st_out_away.state == "eco_active"
    assert "已出门去上班" in st_out_away.detail

    # 1) Partner is home -> hold 20.5°C
    tgt1, _, _, st1 = evaluate_commute_eco(
        now_utc=now_utc,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=20.3,
        outdoor_temp=8.0,
        params=params,
        cfg=cfg,
        shifts=shifts,
        home_occupied=True,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert tgt1 == 20.5
    assert st1.state == "partner_home_hold"

    # 2) Partner away during shift -> drop to 20.0°C eco
    tgt2, _, _, st2 = evaluate_commute_eco(
        now_utc=now_utc,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=20.0,
        outdoor_temp=8.0,
        params=params,
        cfg=cfg,
        shifts=shifts,
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert tgt2 == 20.0
    assert st2.state == "eco_active"

    # 3) Near commute arrival (17:45 vs 18:30 arrival -> 45 min left, deficit 0.5°C -> preheat)
    near_home_utc = datetime(2026, 12, 6, 17, 45, tzinfo=BEIJING_TZ).astimezone(timezone.utc)
    tgt3, phase3, _, st3 = evaluate_commute_eco(
        now_utc=near_home_utc,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=19.9,
        outdoor_temp=5.0,
        params=params,
        cfg=cfg,
        shifts=shifts,
        home_occupied=False,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert tgt3 == 20.5
    assert phase3 == "preheat"
    assert st3.state == "preheating_home"

    # 4) Empty shifts -> 6-month expiry warning
    _, _, _, st_warn = evaluate_commute_eco(
        now_utc=now_utc,
        base_target=20.5,
        base_phase="steady",
        base_detail="",
        current_temp=20.4,
        outdoor_temp=8.0,
        params=params,
        cfg=cfg,
        shifts=[],
        home_occupied=True,
        coming_home_until=None,
        arrival_boost_until=None,
        last_sync_at=now_utc.isoformat(),
        sync_error=None,
        override_active=False,
    )
    assert st_warn.calendar_warning is not None
    assert parse_occupancy_state({"state": "on"}) is True
    assert parse_occupancy_state({"state": "off"}) is False
    assert parse_occupancy_state({"state": "2"}) is True


def test_gas_billing_manual_anchor_and_tier_upgrade():
    now_bj = datetime(2026, 12, 6, 12, 0, tzinfo=BEIJING_TZ)
    prev_cfg = GasBillingConfig()
    boiler_now = BoilerStatus(
        gas_today_kwh=20.0,       # 2.0 m³
        gas_yesterday_kwh=25.0,   # 2.5 m³
        gas_monthly_kwh=300.0,    # 30.0 m³
        gas_yearly_kwh=1200.0,    # 120.0 m³
        dhw_gas_today_kwh=5.0,    # 0.5 m³
        dhw_gas_yesterday_kwh=5.0,
        dhw_gas_monthly_kwh=50.0, # 5.0 m³ -> boiler month = 35.0
        dhw_gas_yearly_kwh=300.0, # 30.0 m³ -> boiler yearly = 150.0
    )
    req_cfg = GasBillingConfig(
        tier1_price=3.0,
        tier2_price=4.0,
        tier3_price=5.0,
        tier1_limit_m3=400.0,
        tier2_limit_m3=1000.0,
        cycle_used_manual_m3=395.0,
        month_total_manual_m3=50.0,
    )
    anchored = anchor_gas_billing_config(req_cfg, prev_cfg, boiler_now, now_bj)
    assert anchored.cycle_anchor_boiler_yearly_m3 == 150.0
    assert anchored.month_anchor_boiler_monthly_m3 == 35.0

    # Later boiler yearly grows +10 m³ -> cycle crosses 400 limit (395 + 10 = 405) into Tier 2 (¥4.0)
    boiler_later = boiler_now.model_copy(
        update={
            "gas_yearly_kwh": 1300.0,  # +10 m³
            "gas_monthly_kwh": 400.0,  # +10 m³
        }
    )
    summary = build_gas_billing_summary(anchored, boiler_later, now_bj)
    assert summary.cycle_used_m3 == 405.0
    assert summary.active_tier == 2
    assert summary.active_price_per_m3 == 4.0
    assert summary.month_total_m3 == 60.0
    assert summary.month_total_cost_yuan == 240.0
    assert summary.today_total_m3 == 2.5
    assert summary.today_total_cost_yuan == 10.0
    assert summary.manual_calibrated is True


def test_hydronic_balance_detects_lagging_room_and_excludes_zero_weight():
    rooms_cfg = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living", default_weight=0.6, enabled=True),
        RoomSensorConfig(id="bedroom", name="卧室", temp_entity="sensor.bedroom", default_weight=0.4, enabled=True),
        RoomSensorConfig(id="fresh_air", name="新风", temp_entity="sensor.fa", default_weight=0.0, enabled=True),
    ]
    schedules = [ScheduleBlock(id="d", name="Day", room_weights={"living": 0.6, "bedroom": 0.4, "fresh_air": 0.0})]

    t0 = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    rows = []
    # Build 3 distinct 30-minute firing episodes where living rises 0.8°C/h and bedroom rises 0.35°C/h
    for ep_idx in range(3):
        base = t0 + timedelta(hours=ep_idx * 4)
        for step in range(7):  # 30 min (5-min intervals)
            frac = step / 6.0
            rows.append(
                {
                    "ts": (base + timedelta(minutes=step * 5)).isoformat(),
                    "boiler_burning": True,
                    "data_quality": "clean",
                    "room_temps": {
                        "living": round(20.0 + 0.40 * frac, 2),
                        "bedroom": round(19.5 + 0.16 * frac, 2),
                        "fresh_air": 16.0,
                    },
                }
            )
        rows.append(
            {
                "ts": (base + timedelta(minutes=40)).isoformat(),
                "boiler_burning": False,
                "data_quality": "clean",
                "room_temps": {"living": 20.4, "bedroom": 19.65, "fresh_air": 16.0},
            }
        )

    report = analyze_hydronic_balance(rows, rooms_cfg, schedules)
    assert report.firing_episodes == 3
    assert report.status == "tune_recommended"
    assert len(report.rooms) == 2
    assert all(r.room_id != "fresh_air" for r in report.rooms)
    assert "卧室" in report.headline
    assert "回水" in report.advice


def test_v2_api_endpoints_demo_mode(tmp_path):
    asyncio.set_event_loop(asyncio.new_event_loop())
    app = create_app(db_path=tmp_path / "v2_api.db", start_background=False)
    client = TestClient(app)

    r_scan = client.get("/api/discovery/scan")
    assert r_scan.status_code == 200
    assert any(c["entity_id"] == "input_boolean.home_occupied" for c in r_scan.json()["occupancy_candidates"])

    r_cal = client.put(
        "/api/config/work-calendar",
        json={
            "enabled": True,
            "ics_url": "demo://shifts",
            "work_keywords": "班,值班",
            "commute_minutes": 30,
            "eco_target_temp": 20.0,
            "away_mode_scope": "shift_only",
            "home_occupancy_entity": "input_boolean.home_occupied",
            "arrival_boost_minutes": 20,
            "arrival_boost_delta_c": 4.0,
        },
    )
    assert r_cal.status_code == 200
    assert r_cal.json()["work_calendar"]["enabled"] is True

    r_sync = client.post("/api/commute/sync")
    assert r_sync.status_code == 200
    assert r_sync.json()["commute_status"]["upcoming_shifts_count"] >= 1

    r_sched = client.put(
        "/api/schedules",
        json=[
            {
                "id": "all_day",
                "name": "全天测试",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_time": "00:00",
                "end_time": "23:59",
                "target_temp": 24.0,
                "room_weights": {},
            }
        ],
    )
    assert r_sched.status_code == 200

    r_home = client.post("/api/commute/coming-home")
    assert r_home.status_code == 200
    assert r_home.json()["commute_status"]["arrival_boost_active"] is True
    assert r_home.json()["commute_status"]["state"] == "arrival_boost"

    r_cancel = client.post("/api/commute/cancel-boost")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["commute_status"]["arrival_boost_active"] is False
    assert r_cancel.json()["commute_status"]["coming_home_active"] is False

    r_bill = client.put(
        "/api/config/gas-billing",
        json={
            "tier1_price": 3.4,
            "tier2_price": 4.05,
            "tier3_price": 5.1,
            "tier1_limit_m3": 400.0,
            "tier2_limit_m3": 1000.0,
            "cycle_used_manual_m3": 120.0,
        },
    )
    assert r_bill.status_code == 200
    assert r_bill.json()["gas_billing"]["tier1_price"] == 3.4

    r_hyd = client.get("/api/analytics/hydronic-balance")
    assert r_hyd.status_code == 200
    assert "rooms" in r_hyd.json()


def test_hydronic_balance_clusters_intermittent_vaillant_cycling():
    rooms_cfg = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living", default_weight=0.6, enabled=True),
        RoomSensorConfig(id="bedroom", name="卧室", temp_entity="sensor.bedroom", default_weight=0.4, enabled=True),
    ]
    schedules = [ScheduleBlock(id="d", name="Day", room_weights={"living": 0.6, "bedroom": 0.4})]

    t0 = datetime(2026, 12, 6, 5, 30, tzinfo=timezone.utc)
    rows = []
    # Two 45-min morning/evening warmup waves (90 min total) with intermittent 5-10 min Burn=True/False cycling
    for wave in range(2):
        base = t0 + timedelta(hours=wave * 12)
        for step in range(10):  # 0..45 min @ 5 min steps
            frac = step / 9.0
            rows.append(
                {
                    "ts": (base + timedelta(minutes=step * 5)).isoformat(),
                    "boiler_burning": (step % 2 == 0),  # alternates True/False every 5 min (gap=10 min)
                    "data_quality": "clean",
                    "room_temps": {
                        "living": round(19.8 + 0.55 * frac, 2),
                        "bedroom": round(19.4 + 0.22 * frac, 2),
                    },
                }
            )

    report = analyze_hydronic_balance(rows, rooms_cfg, schedules)
    assert report.firing_episodes == 2
    assert report.firing_minutes >= 60
    assert report.status == "tune_recommended"
    assert "卧室" in report.headline


def test_occupancy_debounce_and_arrival_boost_only_from_eco(tmp_path, monkeypatch):
    from app.database import Database
    from app.engine import HeatingEngine
    import app.engine as engine_mod

    now_holder = {"dt": datetime(2026, 12, 6, 22, 30, tzinfo=BEIJING_TZ).astimezone(timezone.utc)}

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            dt = now_holder["dt"]
            return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)

    monkeypatch.setattr(engine_mod, "datetime", FakeDatetime)

    db = Database(db_path=tmp_path / "occ_debounce.db")
    cfg = db.load_config()
    cfg.ha.connection_mode = "demo"
    cfg.schedules = [
        ScheduleBlock(id="all", name="全天", days=[0, 1, 2, 3, 4, 5, 6], start_time="00:00", end_time="23:59", target_temp=21.0)
    ]
    cfg.work_calendar = WorkCalendarConfig(
        enabled=True,
        ics_url="demo://shifts",
        work_keywords="班",
        eco_target_temp=19.9,
        away_mode_scope="any_away",
        away_debounce_minutes=10,
        home_occupancy_entity="input_boolean.home_occupied",
        arrival_boost_minutes=20,
        arrival_boost_delta_c=4.0,
    )
    db.save_config(cfg)

    engine = HeatingEngine(db)
    occ_state = {"val": "on"}
    indoor_val = {"t": "19.8"}

    async def fake_states():
        return [
            {"entity_id": "input_boolean.home_occupied", "state": occ_state["val"], "attributes": {}},
            {"entity_id": engine.config.entities.rooms[0].temp_entity, "state": indoor_val["t"], "attributes": {}},
            {"entity_id": engine.config.entities.rooms[1].temp_entity, "state": indoor_val["t"], "attributes": {}},
        ]

    monkeypatch.setattr(engine.ha_client, "get_states", fake_states)

    async def run_scenario():
        # 1) Initial home occupied -> normal mode, no boost
        snap1 = await engine.step_once()
        assert snap1.commute_status.home_occupied is True
        assert snap1.commute_status.state == "normal"
        assert snap1.commute_status.arrival_boost_active is False

        # 2) HomeKit flips off for 5 minutes (< 10 min debounce) -> still treated as home, then back on -> NO false boost
        occ_state["val"] = "off"
        now_holder["dt"] += timedelta(minutes=5)
        snap2 = await engine.step_once()
        assert snap2.commute_status.home_occupied is True
        assert snap2.commute_status.state == "normal"

        occ_state["val"] = "on"
        now_holder["dt"] += timedelta(minutes=2)
        snap3 = await engine.step_once()
        assert snap3.commute_status.arrival_boost_active is False

        # 3) Simulate normal off->on (not coming from eco_active) -> MUST NOT trigger arrival boost
        engine._prev_home_occupied = False
        engine._prev_commute_state = "normal"
        snap4 = await engine.step_once()
        assert snap4.commute_status.arrival_boost_active is False

        # 4) Sustained off >= 10 minutes -> enters eco_active
        occ_state["val"] = "off"
        now_holder["dt"] += timedelta(minutes=1)
        await engine.step_once()  # starts away_since
        now_holder["dt"] += timedelta(minutes=11)
        snap5 = await engine.step_once()
        assert snap5.commute_status.home_occupied is False
        assert snap5.commute_status.state == "eco_active"
        assert snap5.target_temp == 19.9

        # 5) Return home from eco_active with room cold (< 21.0 - 0.25) -> triggers Arrival Boost
        occ_state["val"] = "on"
        now_holder["dt"] += timedelta(minutes=5)
        snap6 = await engine.step_once()
        assert snap6.commute_status.arrival_boost_active is True
        assert snap6.commute_status.state == "arrival_boost"

        # 6) Cancel boost clears it immediately
        snap7 = await engine.cancel_arrival_boost()
        assert snap7.commute_status.arrival_boost_active is False

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run_scenario())


def test_hydronic_balance_uses_gas_increment_when_5min_samples_miss_short_burns():
    rooms_cfg = [
        RoomSensorConfig(id="living", name="客厅", temp_entity="sensor.living", default_weight=0.65, enabled=True),
        RoomSensorConfig(id="bedroom", name="卧室", temp_entity="sensor.bedroom", default_weight=0.35, enabled=True),
    ]
    schedules = [ScheduleBlock(id="d", name="Day", room_weights={"living": 0.65, "bedroom": 0.35})]

    t0 = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)
    rows = []

    # Standby cooling segment (applied_output=30.0) with slight gas tick -> must NOT be counted as active heating
    for step in range(4):
        rows.append(
            {
                "ts": (t0 + timedelta(minutes=step * 5)).isoformat(),
                "boiler_burning": False,
                "applied_output": 30.0,
                "gas_today_kwh": round(19.8 + step * 0.06, 2),
                "data_quality": "clean",
                "room_temps": {"living": 20.3, "bedroom": 19.7},
            }
        )

    # 3 warmup waves where 5-min samples miss short burns (boiler_burning=False everywhere)
    # Wave 1 starts after midnight reset (gas_today_kwh drops from 20.0 -> 0.0 then climbs +0.2 per 5-min step)
    for wave in range(3):
        base = t0 + timedelta(hours=2 + wave * 6)
        for step in range(7):  # 30 min per wave
            frac = step / 6.0
            rows.append(
                {
                    "ts": (base + timedelta(minutes=step * 5)).isoformat(),
                    "boiler_burning": False,
                    "applied_output": 50.0,
                    "gas_today_kwh": round(0.2 * step, 2),
                    "data_quality": "clean",
                    "room_temps": {
                        "living": round(19.8 + 0.45 * frac, 2),
                        "bedroom": round(19.4 + 0.16 * frac, 2),
                    },
                }
            )

    report = analyze_hydronic_balance(rows, rooms_cfg, schedules)
    assert report.firing_episodes == 3
    assert report.status == "tune_recommended"
    assert "卧室" in report.headline
    for rm in report.rooms:
        assert rm.heating_rate_c_per_h is not None


def test_beijing_dhw_gas_ledger_resets_at_midnight_and_handles_midday_reset(tmp_path):
    from app.database import Database
    from app.engine import HeatingEngine

    db = Database(db_path=tmp_path / "dhw_ledger.db")
    engine = HeatingEngine(db)

    # 1) Evening shower at 21:30 Beijing time (13:30 UTC): Vaillant raw DHW = 1.9 kWh
    t_night = datetime(2026, 12, 6, 13, 30, tzinfo=timezone.utc)
    today_1, _, _ = engine._update_beijing_dhw_gas_ledger(t_night, 1.9, 2.5, 40.0)
    assert today_1 == 1.9

    # 2) Next morning 08:50 Beijing time (00:50 UTC): gateway hasn't rolled yet, still reports 1.9 kWh
    t_morning = datetime(2026, 12, 7, 0, 50, tzinfo=timezone.utc)
    today_2, _, _ = engine._update_beijing_dhw_gas_ledger(t_morning, 1.9, 2.5, 40.0)
    assert today_2 == 0.0

    # 3) Mid-day 13:20 Beijing time (05:20 UTC): gateway resets raw today 1.9 -> 0.0 -> then 0.6 kWh shower
    t_reset = datetime(2026, 12, 7, 5, 20, tzinfo=timezone.utc)
    today_3, _, _ = engine._update_beijing_dhw_gas_ledger(t_reset, 0.0, 1.9, 40.0)
    assert today_3 == 0.0

    t_shower = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
    today_4, _, mon_4 = engine._update_beijing_dhw_gas_ledger(t_shower, 0.6, 1.9, 40.6)
    assert today_4 == 0.6
    assert mon_4 == 40.6

