"""Hardening tests for sensing fusion, occupancy, schedule, discovery, weather, gas ledger, billing, clock, and notifier."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.billing import anchor_gas_billing_config, build_gas_billing_summary
from app.boiler_strategy import resolve_control_profile
from app.clock import BEIJING_TZ, resolve_local_time
from app.database import Database
from app.discovery import scan_entities
from app.fusion import SensorFusion
from app.gas_ledger import BeijingGasLedgerService
from app.models import (
    BoilerStatus,
    GasBillingConfig,
    HAConfig,
    HeatingSystemProfile,
    ManualOverride,
    OccupancyConfig,
    RoomReading,
    RoomSensorConfig,
    ScheduleBlock,
    ThermalStatus,
)
from app.notifier import AlertNotifier, build_cooldown_key
from app.occupancy import OccupancyEngine, fetch_ics_text, parse_occupancy_state
from app.schedule_engine import (
    _find_prev_distinct_block,
    _is_night_block,
    evaluate_schedule,
    resolve_next_bedtime_coast_start,
)
from app.weather import BEIJING_TZ as WEATHER_BEIJING_TZ, aggregate_forecast_to_days, fit_gas_coefficient


def test_weather_reuses_clock_beijing_tz_and_rejects_nan_inf():
    assert WEATHER_BEIJING_TZ is BEIJING_TZ

    today = date(2026, 12, 5)
    raw = [
        {
            "datetime": "2026-12-05T12:00:00+08:00",
            "temperature": "NaN",
            "templow": "inf",
            "precipitation_probability": True,
            "precipitation": "-inf",
            "condition": "sunny",
        }
    ]
    days = aggregate_forecast_to_days(raw, source="daily", today_bj=today)
    assert len(days) == 1
    assert days[0]["temp_high"] is None
    assert days[0]["temp_low"] is None
    assert days[0]["precipitation_probability"] is None
    assert days[0]["precipitation"] is None

    k, basis = fit_gas_coefficient(
        {"2026-12-04": float("nan"), "2026-12-03": float("inf")},
        {
            "2026-12-04": {"outdoor_avg": 5.0, "target_avg": 20.0, "samples": 288},
            "2026-12-03": {"outdoor_avg": 5.0, "target_avg": 20.0, "samples": 288},
        },
    )
    assert k is None
    assert basis == 0


def test_clock_resolve_local_time_respects_explicit_utc_regions(monkeypatch):
    winter_utc = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)

    for tz_val in ("UTC", "GMT", "Europe/London", "Etc/UTC"):
        monkeypatch.setenv("TZ", tz_val)

        class _UtcLocalDt(datetime):
            def astimezone(self, tz=None):
                if tz is None:
                    return winter_utc
                return super().astimezone(tz)

        probe = _UtcLocalDt(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        res = resolve_local_time(probe)
        assert res.utcoffset() == timedelta(0), f"TZ={tz_val} should not convert to Beijing"

    # Unset TZ with bare container UTC falls back to BEIJING_TZ
    monkeypatch.delenv("TZ", raising=False)

    class _ContainerUtcDt(datetime):
        def astimezone(self, tz=None):
            if tz is None:
                return datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
            return super().astimezone(tz)

    probe_unset = _ContainerUtcDt(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    res_unset = resolve_local_time(probe_unset)
    assert res_unset.utcoffset() == timedelta(hours=8)


def test_occupancy_safe_float_and_ics_redaction_and_size_limit():
    assert parse_occupancy_state({"state": "nan"}) is None
    assert parse_occupancy_state({"state": "inf"}) is None
    assert parse_occupancy_state({"state": "1.0"}) is True
    assert parse_occupancy_state({"state": "0.0"}) is False

    secret_url = "https://p99-caldav.icloud.com/published/2/SUPER_SECRET_TOKEN_XYZ"

    # 1) Network exception carrying secret URL must be redacted
    async def _run_error():
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.get = MagicMock(side_effect=RuntimeError(f"Cannot connect to {secret_url}"))
        with patch("app.occupancy.aiohttp.ClientSession", return_value=mock_session):
            with pytest.raises(RuntimeError) as exc_info:
                await fetch_ics_text(secret_url, datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc))
        assert "SUPER_SECRET_TOKEN_XYZ" not in str(exc_info.value)
        assert "<redacted-url>" in str(exc_info.value)

    asyncio.run(_run_error())

    # 2) Oversized chunked response > 2MB must fail cleanly
    async def _run_oversize():
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.headers = {}

        async def _iter_chunked(_size):
            yield b"a" * (1024 * 1024 + 10)
            yield b"b" * (1024 * 1024 + 10)

        mock_resp.content.iter_chunked = _iter_chunked
        mock_get_ctx = MagicMock()
        mock_get_ctx.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_get_ctx.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.get = MagicMock(return_value=mock_get_ctx)

        with patch("app.occupancy.aiohttp.ClientSession", return_value=mock_session):
            with pytest.raises(RuntimeError, match="2MB"):
                await fetch_ics_text(secret_url, datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc))

    asyncio.run(_run_oversize())

    # 3) calendar_warning redacts URLs and Bearer tokens
    occ = OccupancyEngine()
    cfg = OccupancyConfig(enabled=True, ics_url=secret_url)
    dec = occ.evaluate(
        now_utc=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc),
        base_target=21.0,
        base_phase="steady",
        base_detail="",
        current_temp=20.5,
        outdoor_temp=5.0,
        warmup_rate_c_per_h=1.2,
        cfg=cfg,
        shifts=[],
        states_map={},
        last_sync_at=None,
        sync_error=f"GET {secret_url} failed with Bearer abc123",
        override_active=False,
    )
    assert dec.status.calendar_warning is not None
    assert "SUPER_SECRET_TOKEN_XYZ" not in dec.status.calendar_warning
    assert "abc123" not in dec.status.calendar_warning
    assert "<redacted-url>" in dec.status.calendar_warning
    assert "Bearer <redacted>" in dec.status.calendar_warning


def test_fusion_filters_non_clean_history_and_caps_sibling_masking():
    fusion = SensorFusion()
    t0 = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
    fusion.seed_room_history(
        [
            {"ts": t0.isoformat(), "weighted_temp": 20.5, "room_temps": {"living": 20.5}, "data_quality": "clean"},
            {
                "ts": (t0 + timedelta(minutes=1)).isoformat(),
                "weighted_temp": 35.0,
                "room_temps": {"living": 35.0},
                "data_quality": "gateway_offline",
            },
            {
                "ts": (t0 + timedelta(minutes=2)).isoformat(),
                "weighted_temp": float("nan"),
                "room_temps": {"living": "inf"},
                "data_quality": "clean",
            },
        ]
    )
    assert fusion._last_room_temp["living"] == 20.5
    assert len(fusion._weighted_history) == 1

    resolved = resolve_control_profile(HeatingSystemProfile())
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    # Temp silent for > 2x sensor_stale_minutes (e.g. 260m > 240m), humidity keeps reporting fresh
    frozen_temp_ts = now - timedelta(minutes=resolved.sensor_stale_minutes * 2 + 20)
    fresh_hum_ts = now - timedelta(minutes=1)
    rooms = [
        RoomSensorConfig(
            id="living",
            name="客厅",
            temp_entity="sensor.aqara_tvoc_air_quality_monitor_wen_du",
            humidity_entity="sensor.aqara_tvoc_air_quality_monitor_shi_du",
            default_weight=1.0,
        )
    ]
    states = {
        "sensor.aqara_tvoc_air_quality_monitor_wen_du": {
            "state": "20.2",
            "last_updated": frozen_temp_ts.isoformat(),
        },
        "sensor.aqara_tvoc_air_quality_monitor_shi_du": {
            "state": "50.0",
            "last_updated": fresh_hum_ts.isoformat(),
        },
    }
    _, _, readings = fusion.compute(now, states, rooms, {"living": 1.0}, resolved, True, 55.0, 5.0, 0.04, 0.028, 30.0)
    assert readings[0].stale is True
    assert readings[0].simulated is True


def test_gas_ledger_tightened_reset_and_bootstrap_year_guard(tmp_path):
    db = Database(tmp_path / "ledger.db")
    svc = BeijingGasLedgerService(db)
    t_base = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)

    saved_states = []

    def _save(d):
        saved_states.append(dict(d))

    # Initialize at 10.0 kWh
    ledger, today_out, _, _, _ = svc.step_ledger(
        None, _save, t_base, 10.0, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert today_out == 10.0

    # Small rollback (0.4 kWh <= 0.5) -> delta=0, prev remains 10.0
    ledger, today_out, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=1), 9.6, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert today_out == 10.0
    assert ledger["last_raw_today"] == 10.0

    # Moderate rollback (0.6 kWh > 0.5, but > 20% of prev) -> 1st sample does NOT double-bill
    ledger, today_out, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=2), 9.4, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert today_out == 10.0
    assert ledger["last_raw_today"] == 10.0
    assert ledger["pending_reset_count"] == 1

    # Recovery to 10.3 -> delta is only 0.3, NOT +9.4 double-billing
    ledger, today_out, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=3), 10.3, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert today_out == 10.3
    assert ledger["pending_reset_count"] == 0

    # Two consecutive drops > threshold confirm genuine reset
    ledger, today_out, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=4), 5.0, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert today_out == 10.3
    ledger, today_out, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=5), 5.2, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert today_out == 15.5
    assert ledger["last_raw_today"] == 5.2

    # Sharp reset to 0.0 -> confirmed immediately AND persisted via save_fn
    saved_before = len(saved_states)
    ledger, today_out, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=6), 0.0, 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert len(saved_states) == saved_before + 1
    assert saved_states[-1]["last_raw_today"] == 0.0
    assert today_out == 15.5

    # NaN / Inf ignored safely
    ledger, _, _, _, _ = svc.step_ledger(
        ledger, _save, t_base + timedelta(minutes=7), float("nan"), 5.0, 50.0, reset_drop_threshold=0.5
    )
    assert ledger["last_raw_today"] == 0.0

    # Bootstrap sets last_year_bj and yearly_cloud_synced=False -> prevents stale cross-year carry
    with db._connect() as conn:
        conn.execute(
            "INSERT INTO telemetry (ts, gas_today_kwh, data_quality) VALUES (?, ?, 'clean')",
            (datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc).isoformat(), 12.0),
        )
    # Use a DB query mock since query_gas_telemetry_history filters relative to clock.now_utc()
    with patch.object(
        db,
        "query_gas_telemetry_history",
        return_value=[{"ts": "2026-12-31T15:00:00+00:00", "gas_today_kwh": 12.0}],
    ):
        boot = svc.bootstrap_ch_ledger_from_telemetry(factor=1.0)
    assert boot is not None
    assert boot["last_year_bj"] == "2026"
    assert boot["yearly_cloud_synced"] is False

    jan1_utc = datetime(2026, 12, 31, 16, 5, tzinfo=timezone.utc)  # 2027-01-01 00:05 CST
    rolled, _, _, _, _ = svc.step_ledger(
        boot, _save, jan1_utc, 12.5, 12.0, 500.0, reset_drop_threshold=0.5, raw_yearly=3200.0
    )
    assert rolled["last_year_bj"] == "2027"
    assert rolled["yearly_cloud_synced"] is False
    assert rolled["yearly_raw"]["2027"] == 0.5  # Stale 3200.0 from 2026 must NOT pollute 2027!


def test_billing_null_anchor_guard_and_high_precision():
    now_bj = datetime(2026, 12, 22, 12, 0, tzinfo=BEIJING_TZ)
    prev_cfg = GasBillingConfig()
    req_cfg = GasBillingConfig(
        cycle_used_manual_m3=150.0,
        month_total_manual_m3=40.0,
        month_bill_manual_yuan=132.0,
    )
    empty_boiler = BoilerStatus()
    anchored = anchor_gas_billing_config(req_cfg, prev_cfg, empty_boiler, now_bj)
    # Missing boiler cumulative readings must NOT silently anchor to 0.0
    assert anchored.cycle_anchor_updated_at is None
    assert anchored.cycle_anchor_year is None
    assert anchored.month_anchor_ym is None

    # High precision: CH 3.33 kWh (0.333 m3) + DHW 3.33 kWh (0.333 m3) = 0.666 m3 * 3.30 = 2.1978 -> 2.20
    # Naive pre-rounded: round(0.666, 2)=0.67 * 3.30 = 2.211 -> 2.21 (0.01 drift!)
    boiler = BoilerStatus(
        gas_today_kwh=3.33,
        dhw_gas_today_kwh=3.33,
        gas_yearly_kwh=100.0,
        dhw_gas_yearly_kwh=50.0,
    )
    summary = build_gas_billing_summary(GasBillingConfig(tier1_price=3.30), boiler, now_bj)
    assert summary.today_total_m3 == 0.67
    assert summary.today_total_cost_yuan == 2.20


def test_schedule_engine_weekday_filtering_night_helper_and_dst_safe():
    mon_day = ScheduleBlock(
        id="mon_day", name="周一白天", days=[0], start_time="08:00", end_time="22:00", target_temp=21.5
    )
    sat_day = ScheduleBlock(
        id="sat_day", name="周六白天", days=[5], start_time="08:00", end_time="22:00", target_temp=22.5
    )
    mon_night = ScheduleBlock(
        id="mon_night",
        name="周一夜间",
        days=[0],
        start_time="22:00",
        end_time="08:00",
        target_temp=19.8,
        ramp_down_minutes=30,
        early_coast_minutes=20,
    )
    mid_night = ScheduleBlock(
        id="mid_night",
        name="凌晨夜间",
        days=[0, 1, 2, 3, 4, 5, 6],
        start_time="00:00",
        end_time="07:00",
        target_temp=19.5,
        early_coast_minutes=25,
    )
    assert _is_night_block(mon_night) is True
    assert _is_night_block(mid_night) is True
    assert _is_night_block(mon_day) is False

    # Monday night's prev block must be Monday day (not Saturday day)
    prev_mon = _find_prev_distinct_block([mon_day, sat_day, mon_night], mon_night, weekday=0)
    assert prev_mon is not None and prev_mon.id == "mon_day"

    # Blank slot on Wednesday (wd=2) must NOT blindly return schedules[0] (Monday)
    wed_local = datetime(2026, 12, 23, 12, 0, tzinfo=BEIJING_TZ)  # Wednesday
    ev_blank = evaluate_schedule(
        now_local=wed_local,
        now_utc=wed_local.astimezone(timezone.utc),
        schedules=[mon_day, sat_day],
        override=ManualOverride(active=False),
    )
    assert ev_blank.schedule_name == "默认恒温"
    assert ev_blank.target_temp == 20.8

    # DST transition day in Europe/London (clocks spring forward 2026-03-29 01:00 -> 02:00)
    london_tz = ZoneInfo("Europe/London")
    pre_dst = datetime(2026, 3, 29, 0, 30, tzinfo=london_tz)  # Sunday morning GMT (+0)
    sun_night = mon_night.model_copy(update={"days": [6]})
    coast = resolve_next_bedtime_coast_start(pre_dst, [sun_night])
    assert coast is not None
    assert coast.date() == date(2026, 3, 29)
    assert (coast.hour, coast.minute) == (21, 40)  # Exact wall-clock 21:40 BST, no ±1h DST drift
    assert coast.utcoffset() == timedelta(hours=1)


def test_discovery_humidity_keywords_room_collisions_and_unavailable_gas():
    states = [
        # Non-humidity % entities must NOT pollute humidity list
        {
            "entity_id": "sensor.router_cpu_usage",
            "state": "42",
            "attributes": {"friendly_name": "路由器CPU使用率", "unit_of_measurement": "%"},
        },
        {
            "entity_id": "sensor.purifier_filter_life",
            "state": "80",
            "attributes": {"friendly_name": "净化器滤芯寿命", "unit_of_measurement": "%"},
        },
        # Legitimate humidity sensor without device_class
        {
            "entity_id": "sensor.living_humidity",
            "state": "55",
            "attributes": {"friendly_name": "客厅相对湿度", "unit_of_measurement": "%"},
        },
        # Excluded appliance / non-room temperature keywords
        {"entity_id": "sensor.tank_water_t", "state": "40", "attributes": {"friendly_name": "水箱水温", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.fridge_t", "state": "4", "attributes": {"friendly_name": "冰箱温度", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.feels_like", "state": "19", "attributes": {"friendly_name": "体感温度", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.dew_point", "state": "12", "attributes": {"friendly_name": "露点温度", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.oven_t", "state": "180", "attributes": {"friendly_name": "烤箱温度", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.litter_t", "state": "24", "attributes": {"friendly_name": "猫砂盆温度", "unit_of_measurement": "°C"}},
        # Room ID collision: two sensors normalizing to same base id
        {"entity_id": "sensor.bedroom_temperature", "state": "20.5", "attributes": {"friendly_name": "主卧温度", "device_class": "temperature", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.bedroom_temp", "state": "20.7", "attributes": {"friendly_name": "主卧副温度", "device_class": "temperature", "unit_of_measurement": "°C"}},
        # Temporarily unavailable gas sensor kept in candidates, ranked below online sensor
        {
            "entity_id": "sensor.vaillant_central_heating_gas_today_offline",
            "state": "unavailable",
            "attributes": {"friendly_name": "威能采暖今日燃气消耗（离线）", "device_class": "energy", "unit_of_measurement": "kWh"},
        },
        {
            "entity_id": "sensor.vaillant_central_heating_gas_today_online",
            "state": "12.5",
            "attributes": {"friendly_name": "威能采暖今日燃气消耗（在线）", "device_class": "energy", "unit_of_measurement": "kWh"},
        },
    ]
    res = scan_entities(states)
    assert [c.entity_id for c in res.room_humidity_sensors] == ["sensor.living_humidity"]
    assert len(res.suggested_rooms) == 2
    assert len({r.id for r in res.suggested_rooms}) == 2
    assert len(res.gas_today_sensors) == 2
    assert res.gas_today_sensors[0].entity_id == "sensor.vaillant_central_heating_gas_today_online"
    assert res.gas_today_sensors[1].entity_id == "sensor.vaillant_central_heating_gas_today_offline"
    assert res.gas_today_sensors[0].score > res.gas_today_sensors[1].score


def test_notifier_redaction_granular_cooldown_tz_norm_and_background():
    mock_ha = MagicMock()
    mock_ha.send_notification = AsyncMock(return_value=None)
    notifier = AlertNotifier(mock_ha)
    ha_cfg = HAConfig(notify_enabled=True, notify_service="notify.mobile_app")

    async def _run():
        # 1) URL and Bearer token redaction
        t0_naive = datetime(2026, 12, 22, 10, 0)  # naive datetime
        await notifier.send_rate_limited_alert(
            ha_cfg,
            "calendar_warning",
            "提醒 https://secret.example/cal.ics",
            "Authorization Bearer tok_secret_999 failed",
            t0_naive,
            cooldown_minutes=60,
            target_id="ics",
        )
        args = mock_ha.send_notification.call_args.args
        assert "secret.example" not in args[1]
        assert "tok_secret_999" not in args[2]
        assert "<redacted-url>" in args[1]
        assert "Bearer <redacted>" in args[2]

        # 2) Export & restore cooldown state, then compare with aware timestamp (no TypeError)
        exported = notifier.export_cooldown_state()
        assert build_cooldown_key("calendar_warning", "ics") in exported
        restored = AlertNotifier(mock_ha, cooldown_state=exported)
        mock_ha.send_notification.reset_mock()
        await restored.send_rate_limited_alert(
            ha_cfg,
            "calendar_warning",
            "dup",
            "dup",
            datetime(2026, 12, 22, 10, 10, tzinfo=timezone.utc),
            cooldown_minutes=60,
            target_id="ics",
        )
        mock_ha.send_notification.assert_not_called()

        # 3) Granular cooldown: two different rooms going offline within cooldown BOTH alert
        room_a = RoomReading(id="bed", name="主卧", temp_entity="sensor.bed", simulated=True)
        room_b = RoomReading(id="liv", name="客厅", temp_entity="sensor.liv", simulated=True)
        t1 = datetime(2026, 12, 22, 11, 0, tzinfo=timezone.utc)
        await notifier.process_notifications(ha_cfg, t1, [room_a], ThermalStatus(), BoilerStatus())
        assert mock_ha.send_notification.call_count == 1
        await notifier.process_notifications(
            ha_cfg, t1 + timedelta(minutes=5), [room_a, room_b], ThermalStatus(), BoilerStatus()
        )
        assert mock_ha.send_notification.call_count == 2

        # 4) Background non-blocking task logs error without crashing caller
        failing_ha = MagicMock()
        failing_ha.send_notification = AsyncMock(side_effect=RuntimeError("boom https://secret.url/abc"))
        bg_notifier = AlertNotifier(failing_ha)
        task = bg_notifier.schedule_rate_limited_alert(
            ha_cfg,
            "sensor_offline",
            "t",
            "m",
            t1,
            target_id="study",
        )
        assert task is not None
        await bg_notifier.drain()
        # Failed send rolled back cooldown reservation so retry is allowed
        assert build_cooldown_key("sensor_offline", "study") not in bg_notifier.export_cooldown_state()

    asyncio.run(_run())
