"""Multi-room radiator hydronic balancing diagnostic analyzer."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .models import HydronicBalanceReport, HydronicRoomMetric, RoomSensorConfig, ScheduleBlock
from .numerics import safe_elapsed_sec, safe_float

TelemetryRowTuple = Tuple[datetime, bool, Dict[str, Any]]


def _parse_ts(val: Any) -> datetime:
    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def analyze_hydronic_balance(
    telemetry_rows: List[Dict[str, Any]],
    rooms_cfg: List[RoomSensorConfig],
    schedules: List[ScheduleBlock],
    window_hours: Optional[int] = None,
) -> HydronicBalanceReport:
    """Compare per-room firing heating rates and steady-state spreads to guide TRV/valve tuning."""
    participating: List[RoomSensorConfig] = []
    for r in rooms_cfg:
        if not r.enabled:
            continue
        def_w = safe_float(r.default_weight, 0.0) or 0.0
        max_w = max(
            [def_w]
            + [safe_float((blk.room_weights or {}).get(r.id), 0.0) or 0.0 for blk in schedules]
        )
        if max_w > 0.0:
            participating.append(r)

    clean_rows = [
        row for row in telemetry_rows if (row.get("data_quality") or "clean") == "clean"
    ]
    if len(participating) < 2:
        return HydronicBalanceReport(
            status="insufficient_firing",
            clean_samples=len(clean_rows),
            headline="参与控温房间少于 2 个，暂无需进行水力平衡诊断",
            advice="当前仅启用 1 个主要参与房间（设为 0% 的纯参考传感器不纳入暖气片平衡对比）。",
            rooms=[
                HydronicRoomMetric(
                    room_id=r.id,
                    name=r.name,
                    weight_pct=round((safe_float(r.default_weight, 0.0) or 0.0) * 100),
                )
                for r in participating
            ],
        )

    # Steady-state room means on clean telemetry
    mean_acc: Dict[str, List[float]] = {r.id: [] for r in participating}
    raw_dated_rows: List[Tuple[datetime, Dict[str, Any]]] = []
    for row in clean_rows:
        try:
            ts = _parse_ts(row["ts"])
        except Exception:
            continue
        rtemps = row.get("room_temps") or {}
        for r in participating:
            val = safe_float(rtemps.get(r.id))
            if val is not None:
                mean_acc[r.id].append(val)
        raw_dated_rows.append((ts, row))

    raw_dated_rows.sort(key=lambda item: item[0])

    parsed_rows: List[TelemetryRowTuple] = []
    prev_gas: Optional[float] = None
    prev_ts: Optional[datetime] = None
    for ts, row in raw_dated_rows:
        burning = bool(row.get("boiler_burning"))
        gas_val = safe_float(row.get("gas_today_kwh"))
        app_val = safe_float(row.get("applied_output"))

        gas_increased = False
        if gas_val is not None and prev_gas is not None and prev_ts is not None:
            dt_min = safe_elapsed_sec(ts.timestamp(), prev_ts.timestamp()) / 60.0
            dg = gas_val - prev_gas
            if 0.0 < dt_min <= 15.0 and dg >= 0.05 and (app_val is None or app_val >= 35.0):
                gas_increased = True

        prev_gas = gas_val
        prev_ts = ts
        parsed_rows.append((ts, burning or gas_increased, row.get("room_temps") or {}))

    # Cluster intermittent boiler burning waves (gap <= 22 min, >= 15 min span, >= 2 burn samples)
    episodes: List[List[TelemetryRowTuple]] = []
    current_ep: List[TelemetryRowTuple] = []
    for item in parsed_rows:
        ts, burning, _ = item
        if not burning:
            continue
        if not current_ep:
            current_ep = [item]
        else:
            gap_min = (ts - current_ep[-1][0]).total_seconds() / 60.0
            if gap_min <= 22.0:
                current_ep.append(item)
            else:
                if len(current_ep) >= 2 and (current_ep[-1][0] - current_ep[0][0]).total_seconds() >= 900:
                    episodes.append(current_ep)
                current_ep = [item]
    if current_ep and len(current_ep) >= 2 and (current_ep[-1][0] - current_ep[0][0]).total_seconds() >= 900:
        episodes.append(current_ep)

    gain_sum: Dict[str, float] = {r.id: 0.0 for r in participating}
    hour_sum: Dict[str, float] = {r.id: 0.0 for r in participating}
    valid_ep_count = 0
    total_firing_min = 0

    for ep in episodes:
        avg_temps: List[float] = []
        for _, _, rt in ep:
            vals = [v for r in participating if (v := safe_float(rt.get(r.id))) is not None]
            avg_temps.append((sum(vals) / len(vals)) if vals else -999.0)
        peak_avg = max(avg_temps)
        end_idx = len(ep) - 1
        for idx, avg_t in enumerate(avg_temps):
            if avg_t >= peak_avg - 0.02 and (ep[idx][0] - ep[0][0]).total_seconds() >= 900:
                end_idx = idx
                break

        dur_h = (ep[end_idx][0] - ep[0][0]).total_seconds() / 3600.0
        if dur_h < 0.24:
            continue
        deltas: Dict[str, float] = {}
        for r in participating:
            v0 = safe_float(ep[0][2].get(r.id))
            v1 = safe_float(ep[end_idx][2].get(r.id))
            if v0 is not None and v1 is not None:
                deltas[r.id] = v1 - v0
        if len(deltas) < 2:
            continue
        avg_rise = sum(deltas.values()) / len(deltas)
        if avg_rise < 0.08:
            continue
        valid_ep_count += 1
        total_firing_min += int(round(dur_h * 60.0))
        for rid, delta in deltas.items():
            gain_sum[rid] += delta
            hour_sum[rid] += dur_h

    room_means = {
        r.id: (round(sum(vals) / len(vals), 2) if vals else None)
        for r, vals in ((r, mean_acc[r.id]) for r in participating)
    }
    valid_means = [m for m in room_means.values() if m is not None]
    house_avg = (sum(valid_means) / len(valid_means)) if valid_means else None

    raw_rates: Dict[str, float] = {}
    for r in participating:
        if hour_sum[r.id] > 0:
            raw_rates[r.id] = round(gain_sum[r.id] / hour_sum[r.id], 2)

    max_rate = max(raw_rates.values()) if raw_rates else 0.0

    total_w = sum(max(0.0, safe_float(r.default_weight, 0.0) or 0.0) for r in participating)
    metrics: List[HydronicRoomMetric] = []
    for r in participating:
        m = room_means[r.id]
        spread = round(m - house_avg, 2) if (m is not None and house_avg is not None) else None
        rate = raw_rates.get(r.id)
        ratio = (
            int(round(max(0.0, min(100.0, (rate / max_rate) * 100.0))))
            if (rate is not None and max_rate > 0.05)
            else None
        )
        rw = max(0.0, safe_float(r.default_weight, 0.0) or 0.0)
        wpct = round((rw / total_w) * 100) if total_w > 0 else 0
        metrics.append(
            HydronicRoomMetric(
                room_id=r.id,
                name=r.name,
                weight_pct=wpct,
                mean_temp=m,
                spread_from_avg_c=spread,
                heating_rate_c_per_h=rate,
                rate_ratio_pct=ratio,
            )
        )

    if window_hours is not None and window_hours > 0:
        win_label = f"近 {int(window_hours)}h"
    elif len(raw_dated_rows) >= 2:
        span_h = max(1, int(round((raw_dated_rows[-1][0] - raw_dated_rows[0][0]).total_seconds() / 3600.0)))
        win_label = f"近 {span_h}h"
    else:
        win_label = "当前统计窗口"

    if (valid_ep_count < 3 and not (valid_ep_count >= 2 and total_firing_min >= 60)) or len(raw_rates) < 2:
        spread_vals = [m.spread_from_avg_c for m in metrics if m.spread_from_avg_c is not None]
        spread_span = (max(spread_vals) - min(spread_vals)) if len(spread_vals) >= 2 else 0.0
        return HydronicBalanceReport(
            status="insufficient_firing",
            firing_episodes=valid_ep_count,
            firing_minutes=total_firing_min,
            clean_samples=len(clean_rows),
            headline=f"{win_label} 有效升温波段 {valid_ep_count} 次（累计 {total_firing_min} 分钟），当前稳态室间温差 {spread_span:.2f}°C",
            advice="由于系统长期稳定恒温且间歇小火维持，明显升温波段较少；继续运行积累更多晨起或归家升温段后会自动给出阀门微调建议。",
            rooms=metrics,
        )

    with_rates = [m for m in metrics if m.heating_rate_c_per_h is not None and m.rate_ratio_pct is not None]
    slowest = min(with_rates, key=lambda m: (m.heating_rate_c_per_h if m.heating_rate_c_per_h is not None else 0.0))
    fastest = max(with_rates, key=lambda m: (m.heating_rate_c_per_h if m.heating_rate_c_per_h is not None else 0.0))
    spread_vals = [m.spread_from_avg_c for m in metrics if m.spread_from_avg_c is not None]
    spread_span = (max(spread_vals) - min(spread_vals)) if len(spread_vals) >= 2 else 0.0

    slow_ratio = slowest.rate_ratio_pct if slowest.rate_ratio_pct is not None else 100
    slow_spread = slowest.spread_from_avg_c if slowest.spread_from_avg_c is not None else 0.0
    if (
        slowest.room_id != fastest.room_id
        and slow_ratio < 75
        and slow_spread <= -0.25
    ):
        slow_rate = slowest.heating_rate_c_per_h if slowest.heating_rate_c_per_h is not None else 0.0
        fast_rate = fastest.heating_rate_c_per_h if fastest.heating_rate_c_per_h is not None else 0.0
        if slow_rate < 0.0:
            headline = (
                f"{slowest.name}在升温波段反而下降 {abs(slow_rate):.2f}°C/h"
                f"（{fastest.name}升温 +{fast_rate:.2f}°C/h），稳态低 {abs(slow_spread):.2f}°C"
            )
            advice = (
                f"检测到「{slowest.name}」在采暖点火期间室温不升反降，建议优先排查门窗漏风/冷风渗透、"
                "机械温控阀（TRV）是否误关小或暖气片积气；若确认无冷风，再微开该房下回水角阀 1/4 圈。"
            )
        else:
            lag_pct = max(0, 100 - slow_ratio)
            headline = f"{slowest.name}升温比{fastest.name}慢 {lag_pct}%，稳态低 {abs(slow_spread):.2f}°C"
            advice = (
                f"建议将「{slowest.name}」暖气片下回水角阀逆时针微开 1/4 圈（同时确认机械温控阀已在 5 档全开）；"
                f"若「{fastest.name}」经常先过热，可把该房回水阀顺时针微关 1/4 圈分流，能减少锅炉盲目拉高出水温度。"
            )
        return HydronicBalanceReport(
            status="tune_recommended",
            firing_episodes=valid_ep_count,
            firing_minutes=total_firing_min,
            clean_samples=len(clean_rows),
            headline=headline,
            advice=advice,
            rooms=metrics,
        )

    if spread_span >= 0.6:
        coldest = min((m for m in metrics if m.spread_from_avg_c is not None), key=lambda m: m.spread_from_avg_c or 0.0)
        warmest = max((m for m in metrics if m.spread_from_avg_c is not None), key=lambda m: m.spread_from_avg_c or 0.0)
        return HydronicBalanceReport(
            status="tune_recommended",
            firing_episodes=valid_ep_count,
            firing_minutes=total_firing_min,
            clean_samples=len(clean_rows),
            headline=f"各房间稳态温差达 {spread_span:.2f}°C（{warmest.name}偏暖、{coldest.name}偏凉）",
            advice=(
                f"「{coldest.name}」长期低于全屋均温 {abs(coldest.spread_from_avg_c or 0):.2f}°C，建议微开「{coldest.name}」回水阀 1/4 圈，"
                f"并适当调小「{warmest.name}」回水流量，让全屋温差控制在 0.4°C 以内更省气。"
            ),
            rooms=metrics,
        )

    return HydronicBalanceReport(
        status="balanced",
        firing_episodes=valid_ep_count,
        firing_minutes=total_firing_min,
        clean_samples=len(clean_rows),
        headline=f"水力平衡良好 · {len(metrics)} 个主要房间稳态温差仅 {spread_span:.2f}°C",
        advice="各路暖气片分配均匀，锅炉无需拉高水温即可同步达温，目前阀门开度无需调整。",
        rooms=metrics,
    )
