"""7-day weather forecast aggregation and degree-day heating gas estimation."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .schedule_engine import _block_matches_time
from .models import ScheduleBlock

BEIJING_TZ = timezone(timedelta(hours=8))

CONDITION_LABELS: Dict[str, str] = {
    "sunny": "晴",
    "clear-night": "晴",
    "partlycloudy": "多云",
    "cloudy": "阴",
    "rainy": "雨",
    "pouring": "大雨",
    "snowy": "雪",
    "snowy-rainy": "雨夹雪",
    "fog": "雾",
    "hail": "冰雹",
    "windy": "大风",
    "windy-variant": "大风",
    "lightning": "雷暴",
    "lightning-rainy": "雷阵雨",
    "exceptional": "异常",
}


def _to_float(val: Any) -> Optional[float]:
    try:
        if val is None:
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def _parse_dt_bj(val: Any) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BEIJING_TZ)


def _mean_of(high: Optional[float], low: Optional[float]) -> Optional[float]:
    if high is not None and low is not None:
        return round((high + low) / 2.0, 1)
    return high if high is not None else low


def aggregate_forecast_to_days(
    raw: List[Dict[str, Any]],
    source: str,
    today_bj: date,
    max_days: int = 7,
) -> List[Dict[str, Any]]:
    """Normalize HA forecast items (daily / twice_daily / hourly) into per-day rows."""
    groups: Dict[date, List[Tuple[datetime, Dict[str, Any]]]] = {}
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        dt = _parse_dt_bj(item.get("datetime"))
        if dt is None or dt.date() < today_bj:
            continue
        groups.setdefault(dt.date(), []).append((dt, item))

    days: List[Dict[str, Any]] = []
    for d in sorted(groups.keys())[:max_days]:
        entries = groups[d]
        if source == "daily":
            _, it = entries[0]
            high = _to_float(it.get("temperature"))
            low = _to_float(it.get("templow"))
            if high is not None and low is not None and low > high:
                high, low = low, high
            condition = it.get("condition")
            pop = _to_float(it.get("precipitation_probability"))
            precip = _to_float(it.get("precipitation"))
        else:
            temps: List[float] = []
            pops: List[float] = []
            precips: List[float] = []
            for _, it in entries:
                for key in ("temperature", "templow"):
                    v = _to_float(it.get(key))
                    if v is not None:
                        temps.append(v)
                p = _to_float(it.get("precipitation_probability"))
                if p is not None:
                    pops.append(p)
                pr = _to_float(it.get("precipitation"))
                if pr is not None:
                    precips.append(pr)
            high = max(temps) if temps else None
            low = min(temps) if temps else None
            daytime = [it.get("condition") for dt, it in entries if 8 <= dt.hour <= 20 and it.get("condition")]
            pool = daytime or [it.get("condition") for _, it in entries if it.get("condition")]
            condition = Counter(pool).most_common(1)[0][0] if pool else None
            pop = max(pops) if pops else None
            precip = round(sum(precips), 1) if precips else None

        days.append(
            {
                "date": d.isoformat(),
                "weekday": d.weekday(),
                "condition": condition,
                "condition_label": CONDITION_LABELS.get(str(condition), str(condition) if condition else "--"),
                "temp_high": round(high, 1) if high is not None else None,
                "temp_low": round(low, 1) if low is not None else None,
                "temp_mean": _mean_of(high, low),
                "precipitation_probability": pop,
                "precipitation": precip,
            }
        )
    return days


def schedule_daily_mean_target(
    schedules: List[ScheduleBlock],
    weekday: int,
    fallback: float = 20.0,
) -> float:
    """Time-weighted mean schedule target temperature for a weekday (15-min resolution)."""
    if not schedules:
        return round(fallback, 2)
    day_default = next((b for b in schedules if not b.days or weekday in b.days), None)
    total = 0.0
    for slot in range(96):
        minute = slot * 15
        blk = next((b for b in schedules if _block_matches_time(b, weekday, minute)), None)
        if blk is None:
            total += day_default.target_temp if day_default else fallback
        else:
            total += blk.target_temp
    return round(total / 96.0, 2)


def fit_gas_coefficient(
    daily_gas_m3: Dict[str, float],
    daily_climate: Dict[str, Dict[str, float]],
    exclude_day: Optional[str] = None,
    max_days: int = 14,
) -> Tuple[Optional[float], int]:
    """Fit gas k (m³ per °C·day) = gas / (target_avg - outdoor_avg) from full real days."""
    ks: List[float] = []
    for day in sorted(daily_gas_m3.keys(), reverse=True):
        if day == exclude_day:
            continue
        clim = daily_climate.get(day)
        gas = _to_float(daily_gas_m3.get(day))
        if not clim or gas is None or gas <= 0:
            continue
        if float(clim.get("samples", 0)) < 200:
            continue
        out_avg = _to_float(clim.get("outdoor_avg"))
        tgt_avg = _to_float(clim.get("target_avg"))
        if out_avg is None or tgt_avg is None:
            continue
        d_t = tgt_avg - out_avg
        if d_t < 2.0:
            continue
        k = gas / d_t
        if 0.03 <= k <= 2.0:
            ks.append(k)
        if len(ks) >= max_days:
            break
    if not ks:
        return None, 0
    ks_sorted = sorted(ks)
    mid = len(ks_sorted) // 2
    median = ks_sorted[mid] if len(ks_sorted) % 2 else (ks_sorted[mid - 1] + ks_sorted[mid]) / 2.0
    return round(median, 4), len(ks)


def estimate_day_gas(k: Optional[float], target_avg: float, outdoor_mean: Optional[float]) -> Optional[float]:
    if k is None or outdoor_mean is None:
        return None
    return round(k * max(0.0, target_avg - outdoor_mean), 2)
