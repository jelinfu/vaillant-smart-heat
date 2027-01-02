"""Single-source-of-truth schedule, Optimal Start preheat, and ramp-down engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Optional, Tuple

from .models import ManualOverride, ScheduleBlock, SchedulePhase


def _parse_hhmm(hhmm: str) -> int:
    parts = hhmm.split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _format_hhmm(minutes_of_day: int) -> str:
    m = minutes_of_day % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _is_night_block(blk: ScheduleBlock) -> bool:
    start_m = _parse_hhmm(blk.start_time)
    end_m = _parse_hhmm(blk.end_time)
    return (start_m > end_m) or (start_m == 0 and 0 < end_m <= 720)


def _block_ends_on_weekday(blk: ScheduleBlock, end_wd: int) -> bool:
    if not blk.days:
        return True
    start_m = _parse_hhmm(blk.start_time)
    end_m = _parse_hhmm(blk.end_time)
    if start_m > end_m:
        return ((end_wd - 1) % 7) in blk.days
    return end_wd in blk.days


def _block_matches_time(blk: ScheduleBlock, weekday: int, now_min: int) -> bool:
    start_m = _parse_hhmm(blk.start_time)
    end_m = _parse_hhmm(blk.end_time)
    if start_m <= end_m:
        if blk.days and weekday not in blk.days:
            return False
        return start_m <= now_min < end_m
    # Cross-midnight block: >= start_m belongs to today; < end_m belongs to yesterday's weekday
    if now_min >= start_m:
        return (not blk.days) or (weekday in blk.days)
    prev_wd = (weekday - 1) % 7
    if now_min < end_m:
        return (not blk.days) or (prev_wd in blk.days)
    return False


def _blend_weights(
    w_from: Dict[str, float],
    w_to: Dict[str, float],
    progress: float,
) -> Dict[str, float]:
    keys = set(w_from.keys()) | set(w_to.keys())
    sum_from = sum(max(0.0, float(w_from.get(k, 0.0))) for k in keys)
    sum_to = sum(max(0.0, float(w_to.get(k, 0.0))) for k in keys)
    p = max(0.0, min(1.0, progress))
    return {
        k: round(
            (1.0 - p) * (max(0.0, float(w_from.get(k, 0.0))) / sum_from if sum_from > 0 else 0.0)
            + p * (max(0.0, float(w_to.get(k, 0.0))) / sum_to if sum_to > 0 else 0.0),
            4,
        )
        for k in keys
    }


def _find_next_distinct_block(
    now_local: datetime,
    schedules: List[ScheduleBlock],
    active_block: ScheduleBlock,
) -> Optional[Tuple[ScheduleBlock, int]]:
    now_min = now_local.hour * 60 + now_local.minute
    best: Optional[Tuple[ScheduleBlock, int]] = None
    for day_offset in (0, 1):
        wd = (now_local.weekday() + day_offset) % 7
        for blk in schedules:
            if blk.id == active_block.id:
                continue
            if blk.days and wd not in blk.days:
                continue
            start_m = _parse_hhmm(blk.start_time)
            diff = day_offset * 1440 + start_m - now_min
            if 0 < diff <= 1440:
                if best is None or diff < best[1]:
                    best = (blk, diff)
    return best


def _find_prev_distinct_block(
    schedules: List[ScheduleBlock],
    active_block: ScheduleBlock,
    weekday: Optional[int] = None,
) -> Optional[ScheduleBlock]:
    for blk in schedules:
        if blk.id != active_block.id and blk.end_time == active_block.start_time:
            if weekday is None or _block_ends_on_weekday(blk, weekday):
                return blk
    if weekday is not None:
        same_day_others = [
            b for b in schedules
            if b.id != active_block.id and (not b.days or weekday in b.days)
        ]
        return same_day_others[-1] if same_day_others else None
    others = [b for b in schedules if b.id != active_block.id]
    return others[-1] if others else None


def _compute_required_preheat_minutes(
    matched_target: float,
    capped_target: float,
    max_preheat_minutes: int,
    current_temp: Optional[float],
    outdoor_temp: Optional[float],
    warmup_rate_c_per_h: float,
) -> int:
    block_delta = capped_target - matched_target
    room_delta = (capped_target - current_temp) if current_temp is not None else 0.0
    ref_deficit = max(block_delta, room_delta)
    t_out = outdoor_temp if outdoor_temp is not None else 5.0
    cold_factor = max(0.85, min(1.45, 1.0 + max(0.0, (10.0 - t_out) * 0.025)))
    eff_rate = max(0.35, warmup_rate_c_per_h / cold_factor)
    return min(
        max_preheat_minutes,
        max(15, int(math.ceil((ref_deficit / eff_rate) * 60.0)) + 10),
    )


def resolve_next_bedtime_coast_start(
    now_local: datetime,
    schedules: List[ScheduleBlock],
) -> Optional[datetime]:
    """Return local datetime when the next overnight sleep early-coast begins, if configured."""
    if not schedules:
        return None
    best: Optional[datetime] = None
    for blk in schedules:
        if not _is_night_block(blk):
            continue
        start_m = _parse_hhmm(blk.start_time)
        effective_start_m = 1440 if start_m == 0 else start_m
        coast_m = max(0, effective_start_m - max(0, int(blk.early_coast_minutes)))
        for day_offset in (0, 1):
            # Block starting at 00:00 belongs to next day's weekday; late-evening belongs to day_offset weekday
            eff_wd = (now_local.weekday() + day_offset + (1 if start_m == 0 else 0)) % 7
            if blk.days and eff_wd not in blk.days:
                continue
            target_date = now_local.date() + timedelta(days=day_offset + (coast_m // 1440))
            coast_min_of_day = coast_m % 1440
            candidate = datetime(
                target_date.year,
                target_date.month,
                target_date.day,
                coast_min_of_day // 60,
                coast_min_of_day % 60,
                tzinfo=now_local.tzinfo,
            )
            if candidate >= now_local - timedelta(hours=4):
                if best is None or candidate < best:
                    best = candidate
                break
    return best


@dataclass
class ScheduleEvaluation:
    """Complete single-pass schedule resolution result."""

    schedule_name: str
    target_temp: float
    room_weights: Dict[str, float]
    override: ManualOverride
    phase: SchedulePhase
    detail: str
    coast_floor_temp: Optional[float]
    is_night_block: bool
    approaching_preheat: bool


def evaluate_schedule(
    *,
    now_local: datetime,
    now_utc: datetime,
    schedules: List[ScheduleBlock],
    override: ManualOverride,
    current_temp: Optional[float] = None,
    outdoor_temp: Optional[float] = None,
    warmup_rate_c_per_h: float = 1.2,
    preheat_target_cap: Optional[float] = None,
    approaching_lead_min: int = 20,
    preheat_latch: Optional[Dict[str, Any]] = None,
) -> ScheduleEvaluation:
    """Single source of truth for active schedule, Optimal Start, ramp-down, and preheat anticipation."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    eff_override = override
    if override.active and override.expires_at:
        try:
            exp = datetime.fromisoformat(override.expires_at.replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if now_utc >= exp:
                eff_override = ManualOverride(active=False)
        except ValueError:
            eff_override = ManualOverride(active=False)

    now_min = now_local.hour * 60 + now_local.minute
    weekday = now_local.weekday()

    matched_block: Optional[ScheduleBlock] = None
    for blk in schedules:
        if _block_matches_time(blk, weekday, now_min):
            matched_block = blk
            break
    if matched_block is None and schedules:
        matched_block = next((blk for blk in schedules if not blk.days or weekday in blk.days), None)

    if eff_override.active:
        if preheat_latch is not None:
            preheat_latch.clear()
        weights = dict(matched_block.room_weights) if matched_block else {}
        return ScheduleEvaluation(
            schedule_name=f"临时调温 ({eff_override.reason or '手动覆盖'})",
            target_temp=eff_override.target_temp,
            room_weights=weights,
            override=eff_override,
            phase="override",
            detail="手动临时调温生效中，暂按临时目标控温",
            coast_floor_temp=None,
            is_night_block=False,
            approaching_preheat=False,
        )

    if matched_block is None:
        return ScheduleEvaluation(
            schedule_name="默认恒温",
            target_temp=20.8,
            room_weights={},
            override=eff_override,
            phase="steady",
            detail="",
            coast_floor_temp=None,
            is_night_block=False,
            approaching_preheat=False,
        )

    sched_name = matched_block.name
    target_temp = matched_block.target_temp
    weights = dict(matched_block.room_weights)
    is_night_block = _is_night_block(matched_block)

    next_info = _find_next_distinct_block(now_local, schedules, matched_block)
    if next_info is not None:
        next_blk, mins_to_next = next_info
        # 1) Smart Pre-Heat (Optimal Start) before a warmer upcoming block
        if (
            next_blk.preheat_enabled
            and next_blk.target_temp > matched_block.target_temp
            and next_blk.max_preheat_minutes > 0
        ):
            capped_target = next_blk.target_temp
            is_capped = False
            if preheat_target_cap is not None and preheat_target_cap < next_blk.target_temp:
                capped_target = max(matched_block.target_temp, round(float(preheat_target_cap), 1))
                is_capped = True
            if capped_target > matched_block.target_temp:
                required_min = _compute_required_preheat_minutes(
                    matched_block.target_temp,
                    capped_target,
                    next_blk.max_preheat_minutes,
                    current_temp,
                    outdoor_temp,
                    warmup_rate_c_per_h,
                )
                latch_key = f"{next_blk.id}|{next_blk.start_time}|{capped_target:.1f}"
                latched = bool(preheat_latch is not None and preheat_latch.get("key") == latch_key)
                if mins_to_next <= required_min or latched:
                    eff_required_min = required_min
                    prev_max_ramp = matched_block.target_temp
                    if latched and preheat_latch is not None:
                        try:
                            eff_required_min = max(required_min, int(preheat_latch.get("required_min", required_min)))
                        except (TypeError, ValueError):
                            eff_required_min = required_min
                        try:
                            prev_max_ramp = float(preheat_latch.get("max_ramp_target", matched_block.target_temp))
                        except (TypeError, ValueError):
                            prev_max_ramp = matched_block.target_temp
                    progress = max(0.0, min(1.0, 1.0 - (mins_to_next / float(max(1, eff_required_min)))))
                    raw_ramp_target = round(
                        matched_block.target_temp + (capped_target - matched_block.target_temp) * progress,
                        2,
                    )
                    ramp_target = round(max(prev_max_ramp, raw_ramp_target), 2)
                    if preheat_latch is not None:
                        preheat_latch["key"] = latch_key
                        preheat_latch["required_min"] = eff_required_min
                        preheat_latch["max_ramp_target"] = ramp_target
                    blended = _blend_weights(matched_block.room_weights, next_blk.room_weights, progress)
                    detail = (
                        f"早班日温和预升温中：预计 {next_blk.start_time} 达温 {capped_target:.1f}°C"
                        f"（提前 {eff_required_min} 分钟启动，当前斜坡目标 {ramp_target:.1f}°C）"
                        if is_capped
                        else f"智能预升温中：预计 {next_blk.start_time} 准时达温 {capped_target:.1f}°C"
                        f"（提前 {eff_required_min} 分钟启动，当前斜坡目标 {ramp_target:.1f}°C）"
                    )
                    return ScheduleEvaluation(
                        schedule_name=sched_name,
                        target_temp=ramp_target,
                        room_weights=blended,
                        override=eff_override,
                        phase="preheat",
                        detail=detail,
                        coast_floor_temp=None,
                        is_night_block=is_night_block,
                        approaching_preheat=True,
                    )
                if preheat_latch is not None:
                    preheat_latch.clear()
                if mins_to_next <= required_min + max(0, int(approaching_lead_min)):
                    return ScheduleEvaluation(
                        schedule_name=sched_name,
                        target_temp=target_temp,
                        room_weights=weights,
                        override=eff_override,
                        phase="steady",
                        detail=f"即将进入预升温（预计 {mins_to_next - required_min} 分钟后起坡）",
                        coast_floor_temp=None,
                        is_night_block=is_night_block,
                        approaching_preheat=True,
                    )

        # 2) Early Coasting before a cooler upcoming block
        if (
            next_blk.target_temp < matched_block.target_temp
            and next_blk.early_coast_minutes > 0
            and mins_to_next <= next_blk.early_coast_minutes
        ):
            coast_elapsed = next_blk.early_coast_minutes - mins_to_next
            if next_blk.ramp_down_minutes > 0:
                total_span = next_blk.early_coast_minutes + next_blk.ramp_down_minutes
                progress = max(0.0, min(1.0, coast_elapsed / float(max(1, total_span))))
                drop = (matched_block.target_temp - next_blk.target_temp) * progress
            else:
                progress = 1.0 - (mins_to_next / float(max(1, next_blk.early_coast_minutes)))
                drop = min(0.4, matched_block.target_temp - next_blk.target_temp) * progress
            ramp_target = round(matched_block.target_temp - drop, 2)
            return ScheduleEvaluation(
                schedule_name=sched_name,
                target_temp=ramp_target,
                room_weights=weights,
                override=eff_override,
                phase="early_coast",
                detail=f"睡前余热滑行中：距 {next_blk.start_time} 降温还有 {mins_to_next} 分钟，柔和收力利用余热",
                coast_floor_temp=next_blk.target_temp,
                is_night_block=is_night_block,
                approaching_preheat=False,
            )

    # 3) Smooth Ramp-Down at the start of a cooler block
    if matched_block.ramp_down_minutes > 0:
        active_start = _parse_hhmm(matched_block.start_time)
        active_end = _parse_hhmm(matched_block.end_time)
        block_start_wd = (weekday - 1) % 7 if (active_start > active_end and now_min < active_end) else weekday
        prev_blk = _find_prev_distinct_block(schedules, matched_block, weekday=block_start_wd)
        if prev_blk is not None and prev_blk.target_temp > matched_block.target_temp:
            active_start = _parse_hhmm(matched_block.start_time)
            elapsed_min = (now_min - active_start) % 1440
            if 0 <= elapsed_min < matched_block.ramp_down_minutes:
                coast_offset = matched_block.early_coast_minutes if matched_block.early_coast_minutes > 0 else 0
                total_span = coast_offset + matched_block.ramp_down_minutes
                progress = (coast_offset + elapsed_min) / float(max(1, total_span))
                ramp_target = round(
                    prev_blk.target_temp - (prev_blk.target_temp - matched_block.target_temp) * progress,
                    2,
                )
                blended = _blend_weights(prev_blk.room_weights, matched_block.room_weights, progress)
                ramp_end = _format_hhmm(active_start + matched_block.ramp_down_minutes)
                return ScheduleEvaluation(
                    schedule_name=sched_name,
                    target_temp=ramp_target,
                    room_weights=blended,
                    override=eff_override,
                    phase="ramp_down",
                    detail=(
                        f"睡前平滑降温中：{matched_block.start_time}→{ramp_end} 从 {prev_blk.target_temp:.1f}°C "
                        f"缓缓降至 {matched_block.target_temp:.1f}°C（当前斜坡 {ramp_target:.1f}°C）"
                    ),
                    coast_floor_temp=matched_block.target_temp,
                    is_night_block=is_night_block,
                    approaching_preheat=False,
                )

    if preheat_latch is not None:
        preheat_latch.clear()
    return ScheduleEvaluation(
        schedule_name=sched_name,
        target_temp=target_temp,
        room_weights=weights,
        override=eff_override,
        phase="steady",
        detail="",
        coast_floor_temp=None,
        is_night_block=is_night_block,
        approaching_preheat=False,
    )
