"""Tests for 7-day weather forecast aggregation and heating gas estimation."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from fastapi.testclient import TestClient

from app.clock import VirtualClock
from app.main import create_app
from app.models import ScheduleBlock
from app.weather import (
    BEIJING_TZ,
    aggregate_forecast_to_days,
    estimate_day_gas,
    fit_gas_coefficient,
    schedule_daily_mean_target,
)


def test_aggregate_daily_forecast_caps_seven_days_and_skips_past():
    today = date(2026, 12, 5)
    raw = [
        # Past day -> must be skipped
        {
            "datetime": "2026-12-04T12:00:00+08:00",
            "temperature": 11.0,
            "templow": 2.0,
            "condition": "cloudy",
        }
    ]
    for i in range(9):
        d = (today + timedelta(days=i)).isoformat()
        raw.append(
            {
                "datetime": f"{d}T12:00:00+08:00",
                "temperature": 10.0 + i,
                "templow": 2.0 + i,
                "condition": "sunny" if i % 2 == 0 else "rainy",
                "precipitation_probability": 70 if i % 2 else 10,
            }
        )

    days = aggregate_forecast_to_days(raw, source="daily", today_bj=today, max_days=7)
    assert len(days) == 7
    assert days[0]["date"] == "2026-12-05"
    assert days[-1]["date"] == "2026-12-11"
    assert days[0]["temp_high"] == 10.0
    assert days[0]["temp_low"] == 2.0
    assert days[0]["temp_mean"] == 6.0
    assert days[0]["condition_label"] == "晴"
    assert days[1]["condition_label"] == "雨"
    assert days[1]["precipitation_probability"] == 70


def test_aggregate_hourly_forecast_groups_and_picks_daytime_condition():
    today = date(2026, 12, 5)
    raw = [
        {"datetime": "2026-12-05T02:00:00+08:00", "temperature": 4.0, "condition": "clear-night", "precipitation_probability": 5, "precipitation": 0.0},
        {"datetime": "2026-12-05T10:00:00+08:00", "temperature": 11.0, "condition": "cloudy", "precipitation_probability": 40, "precipitation": 0.4},
        {"datetime": "2026-12-05T14:00:00+08:00", "temperature": 14.0, "condition": "cloudy", "precipitation_probability": 20, "precipitation": 0.0},
        {"datetime": "2026-12-05T18:00:00+08:00", "temperature": 9.0, "condition": "rainy", "precipitation_probability": 60, "precipitation": 1.2},
        {"datetime": "2026-12-06T09:00:00+08:00", "temperature": 8.0, "condition": "sunny", "precipitation_probability": 10},
        {"datetime": "2026-12-06T15:00:00+08:00", "temperature": 12.0, "condition": "sunny", "precipitation_probability": 10},
    ]

    days = aggregate_forecast_to_days(raw, source="hourly", today_bj=today, max_days=7)
    assert len(days) == 2
    assert days[0]["date"] == "2026-12-05"
    assert days[0]["temp_high"] == 14.0
    assert days[0]["temp_low"] == 4.0
    assert days[0]["temp_mean"] == 9.0
    assert days[0]["condition"] == "cloudy"
    assert days[0]["condition_label"] == "阴"
    assert days[0]["precipitation_probability"] == 60
    assert days[0]["precipitation"] == 1.6
    assert days[1]["temp_high"] == 12.0
    assert days[1]["temp_low"] == 8.0


def test_schedule_daily_mean_target_with_cross_midnight_block():
    blocks = [
        ScheduleBlock(id="day", name="白天", start_time="07:00", end_time="22:00", target_temp=21.0),
        ScheduleBlock(id="night", name="夜间", start_time="22:00", end_time="07:00", target_temp=18.0),
    ]
    mean_temp = schedule_daily_mean_target(blocks, weekday=4)
    assert mean_temp == 19.88


def test_fit_gas_coefficient_filters_outliers_and_computes_median():
    daily_gas = {
        "2026-12-05": 0.5,   # exclude_day (today)
        "2026-12-04": 2.34,  # dT = 20.29 - 13.88 = 6.41 -> k = 0.3651
        "2026-12-03": 18.76, # k ~ 3.25 > 2.0 -> outlier rejected
        "2026-12-02": 3.0,   # samples = 100 < 200 -> rejected
        "2026-12-01": 0.5,   # dT = 1.0 < 2.0 -> rejected
        "2026-11-30": 3.2,   # dT = 20.0 - 12.0 = 8.0 -> k = 0.4000
        "2026-11-29": 2.1,   # dT = 20.0 - 13.0 = 7.0 -> k = 0.3000
    }
    climate = {
        "2026-12-05": {"outdoor_avg": 14.0, "target_avg": 20.3, "samples": 250},
        "2026-12-04": {"outdoor_avg": 13.88, "target_avg": 20.29, "samples": 288},
        "2026-12-03": {"outdoor_avg": 14.43, "target_avg": 20.20, "samples": 288},
        "2026-12-02": {"outdoor_avg": 14.0, "target_avg": 20.0, "samples": 100},
        "2026-12-01": {"outdoor_avg": 19.0, "target_avg": 20.0, "samples": 288},
        "2026-11-30": {"outdoor_avg": 12.0, "target_avg": 20.0, "samples": 288},
        "2026-11-29": {"outdoor_avg": 13.0, "target_avg": 20.0, "samples": 288},
    }

    k, basis = fit_gas_coefficient(daily_gas, climate, exclude_day="2026-12-05")
    assert basis == 3
    # Sorted valid k: [0.3, 0.3651, 0.4] -> median = 0.3651
    assert k == 0.3651
    assert estimate_day_gas(k, 20.0, 10.0) == 3.65
    assert estimate_day_gas(k, 18.0, 20.0) == 0.0

    k_empty, n_empty = fit_gas_coefficient({}, {})
    assert k_empty is None
    assert n_empty == 0


def test_api_weather_forecast_demo_mode(tmp_path):
    clock = VirtualClock(datetime(2026, 12, 22, 4, 0, tzinfo=BEIJING_TZ).astimezone())
    app = create_app(db_path=tmp_path / "weather_api.db", start_background=False, clock=clock)
    client = TestClient(app)

    resp = client.get("/api/weather/forecast")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["source"] == "daily"
    assert len(data["days"]) == 7
    assert data["days"][0]["is_today"] is True
    today_bj = clock.now_beijing().date().isoformat()
    assert data["days"][0]["date"] == today_bj
