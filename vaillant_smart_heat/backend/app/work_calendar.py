"""Apple Calendar (.ics / webcal://) shift parser & 2-person commute eco evaluator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any, Dict, List, Literal, Optional, Tuple

import aiohttp

from .models import CommuteEcoStatus, ControllerParams, ShiftEvent, WorkCalendarConfig

BEIJING_TZ = timezone(timedelta(hours=8))

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

SchedulePhase = Literal["steady", "preheat", "ramp_down", "early_coast", "override"]


def normalize_ics_url(url: str) -> str:
    """Convert webcal:// or webcals:// calendar links to https://."""
    raw = (url or "").strip()
    if raw.lower().startswith("webcal://"):
        return "https://" + raw[len("webcal://"):]
    if raw.lower().startswith("webcals://"):
        return "https://" + raw[len("webcals://"):]
    return raw


def _parse_ics_dt(raw_val: str, params_str: str = "") -> Optional[datetime]:
    """Parse an ICS date-time value into UTC datetime; returns None for all-day VALUE=DATE."""
    val = (raw_val or "").strip()
    if not val:
        return None
    params_upper = params_str.upper()
    if "VALUE=DATE" in params_upper and "VALUE=DATE-TIME" not in params_upper:
        return None
    if len(val) == 8 and val.isdigit():
        return None

    tzid: Optional[str] = None
    for part in params_str.split(";"):
        if part.upper().startswith("TZID="):
            tzid = part.split("=", 1)[1].strip().strip('"')
            break

    is_utc = val.endswith("Z")
    core = val[:-1] if is_utc else val
    dt: Optional[datetime] = None
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            dt = datetime.strptime(core, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        return None

    if is_utc:
        return dt.replace(tzinfo=timezone.utc)

    tz_obj: Any = BEIJING_TZ
    if tzid and ZoneInfo is not None:
        try:
            tz_obj = ZoneInfo(tzid)
        except Exception:
            tz_obj = BEIJING_TZ
    return dt.replace(tzinfo=tz_obj).astimezone(timezone.utc)


def _parse_ics_duration(raw_dur: str) -> Optional[timedelta]:
    m = re.match(
        r"^[+-]?P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$",
        (raw_dur or "").strip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return timedelta(
        weeks=int(m.group("weeks") or 0),
        days=int(m.group("days") or 0),
        hours=int(m.group("hours") or 0),
        minutes=int(m.group("minutes") or 0),
        seconds=int(m.group("seconds") or 0),
    )


def _unescape_ics_text(text: str) -> str:
    return (
        text.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def parse_ics_shifts(
    ics_text: str,
    work_keywords: str,
    now_utc: datetime,
    commute_minutes: int = 35,
    leave_early_minutes: int = 60,
) -> List[ShiftEvent]:
    """Parse timed VEVENT shifts filtered by work keywords within [-4h, +14d]."""
    if not ics_text:
        return []
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text)
    keywords = [k.strip().lower() for k in re.split(r"[,，;；]+", work_keywords or "") if k.strip()]

    window_start = now_utc - timedelta(hours=4)
    window_end = now_utc + timedelta(days=14)
    commute_td = timedelta(minutes=max(0, int(commute_minutes)))
    leave_early_td = timedelta(minutes=max(0, int(leave_early_minutes)))

    events: List[Tuple[datetime, ShiftEvent]] = []
    in_event = False
    cur: Dict[str, Tuple[str, str]] = {}

    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            in_event = True
            cur = {}
            continue
        if upper == "END:VEVENT":
            if in_event:
                status_val = cur.get("STATUS", ("", ""))[1].upper()
                if status_val != "CANCELLED" and "DTSTART" in cur:
                    summary = _unescape_ics_text(cur.get("SUMMARY", ("", "排班"))[1]) or "排班"
                    if not keywords or any(kw in summary.lower() for kw in keywords):
                        dt_start = _parse_ics_dt(cur["DTSTART"][1], cur["DTSTART"][0])
                        if dt_start is not None:
                            dt_end: Optional[datetime] = None
                            if "DTEND" in cur:
                                dt_end = _parse_ics_dt(cur["DTEND"][1], cur["DTEND"][0])
                            if dt_end is None and "DURATION" in cur:
                                dur = _parse_ics_duration(cur["DURATION"][1])
                                if dur is not None:
                                    dt_end = dt_start + dur
                            if dt_end is None:
                                dt_end = dt_start + timedelta(hours=8)
                            if dt_end > dt_start and dt_end >= window_start and dt_start <= window_end:
                                depart = dt_start - leave_early_td
                                arrival = dt_end + commute_td
                                events.append(
                                    (
                                        dt_start,
                                        ShiftEvent(
                                            summary=summary,
                                            depart_home_iso=depart.astimezone(BEIJING_TZ).isoformat(),
                                            start_iso=dt_start.astimezone(BEIJING_TZ).isoformat(),
                                            end_iso=dt_end.astimezone(BEIJING_TZ).isoformat(),
                                            arrival_home_iso=arrival.astimezone(BEIJING_TZ).isoformat(),
                                        ),
                                    )
                                )
            in_event = False
            cur = {}
            continue
        if not in_event or ":" not in line:
            continue
        left, val = line.split(":", 1)
        if ";" in left:
            prop, params_str = left.split(";", 1)
        else:
            prop, params_str = left, ""
        cur[prop.strip().upper()] = (params_str, val)

    events.sort(key=lambda pair: pair[0])
    return [ev for _, ev in events]


def build_demo_ics(now_utc: Optional[datetime] = None) -> str:
    """Build deterministic demo ICS schedule containing timed work shifts."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(BEIJING_TZ)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Vaillant SmartHeat//Demo//CN"]
    for day_offset, label, start_h, end_h in (
        (0, "白班", 9, 18),
        (1, "白班", 9, 18),
        (2, "夜班值班", 14, 22),
        (4, "白班", 8, 17),
    ):
        d = (now + timedelta(days=day_offset)).date()
        s = datetime(d.year, d.month, d.day, start_h, 0, tzinfo=BEIJING_TZ)
        e = datetime(d.year, d.month, d.day, end_h, 0, tzinfo=BEIJING_TZ)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:demo-shift-{day_offset}@smartheat",
                f"SUMMARY:{label}",
                f"DTSTART;TZID=Asia/Shanghai:{s.strftime('%Y%m%dT%H%M%S')}",
                f"DTEND;TZID=Asia/Shanghai:{e.strftime('%Y%m%dT%H%M%S')}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


async def fetch_ics_text(ics_url: str, demo_mode: bool = False) -> str:
    """Fetch remote ICS calendar feed or generate demo feed when using demo://."""
    raw = (ics_url or "").strip()
    if raw.startswith("demo://") or (demo_mode and not raw):
        return build_demo_ics()
    url = normalize_ics_url(raw)
    if not (url.startswith("https://") or url.startswith("http://")):
        raise ValueError("日历链接格式无效，请填写 webcal:// 或 https:// 订阅地址")
    timeout = aiohttp.ClientTimeout(total=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers={"User-Agent": "Vaillant-SmartHeat/2.0"}) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}")
            return await resp.text()


def parse_occupancy_state(state_obj: Optional[Dict[str, Any]]) -> Optional[bool]:
    """Parse HA HomeKit occupancy / person / zone.home entity into bool or None."""
    if not state_obj:
        return None
    raw = str(state_obj.get("state", "")).strip().lower()
    if raw in ("", "unknown", "unavailable", "none"):
        return None
    if raw in ("on", "home", "true", "open", "occupied"):
        return True
    if raw in ("off", "not_home", "away", "false", "closed", "clear"):
        return False
    try:
        num = float(raw)
        return num > 0.0
    except ValueError:
        return None


def parse_iso_utc(iso_str: str) -> datetime:
    """Parse an ISO timestamp string into UTC timezone."""
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(timezone.utc)


_parse_iso_utc = parse_iso_utc


def find_active_shift(
    now_utc: datetime,
    shifts: List[ShiftEvent],
    leave_early_minutes: int,
    preheat_grace_minutes: int = 0,
) -> Optional[ShiftEvent]:
    """Return the first shift whose [depart_home, arrival_home + grace] window spans now_utc."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    grace_td = timedelta(minutes=max(0, int(preheat_grace_minutes)))
    for ev in shifts:
        ev_start = parse_iso_utc(ev.start_iso)
        ev_depart = (
            parse_iso_utc(ev.depart_home_iso)
            if ev.depart_home_iso
            else (ev_start - timedelta(minutes=max(0, int(leave_early_minutes))))
        )
        ev_arrival = parse_iso_utc(ev.arrival_home_iso)
        if ev_depart <= now_utc <= ev_arrival + grace_td:
            return ev
    return None


def has_early_departure_shift(
    now_utc: datetime,
    shifts: List[ShiftEvent],
    leave_early_minutes: int,
    cutoff_hhmm: str = "09:30",
) -> bool:
    """Return True if today (Beijing date) has a scheduled shift departing at or before cutoff_hhmm."""
    if not shifts:
        return False
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_bj = now_utc.astimezone(BEIJING_TZ)
    parts = cutoff_hhmm.split(":")
    cutoff_min = int(parts[0]) * 60 + int(parts[1])
    for ev in shifts:
        ev_start = parse_iso_utc(ev.start_iso)
        ev_depart = (
            parse_iso_utc(ev.depart_home_iso)
            if ev.depart_home_iso
            else (ev_start - timedelta(minutes=max(0, int(leave_early_minutes))))
        )
        dep_bj = ev_depart.astimezone(BEIJING_TZ)
        if dep_bj.date() == now_bj.date():
            dep_min = dep_bj.hour * 60 + dep_bj.minute
            if dep_min <= cutoff_min and ev_depart >= now_utc - timedelta(minutes=30):
                return True
    return False


def evaluate_commute_eco(
    *,
    now_utc: datetime,
    base_target: float,
    base_phase: SchedulePhase,
    base_detail: str,
    current_temp: Optional[float],
    outdoor_temp: Optional[float],
    params: ControllerParams,
    cfg: WorkCalendarConfig,
    shifts: List[ShiftEvent],
    home_occupied: Optional[bool],
    coming_home_until: Optional[datetime],
    arrival_boost_until: Optional[datetime],
    last_sync_at: Optional[str],
    sync_error: Optional[str],
    override_active: bool,
    bedtime_coast_start_utc: Optional[datetime] = None,
) -> Tuple[float, SchedulePhase, str, CommuteEcoStatus]:
    """Compute effective target temp & CommuteEcoStatus from Apple Calendar + HomeKit presence."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    horizon_7d = now_utc + timedelta(days=7)
    grace_td = timedelta(minutes=max(0, int(cfg.preheat_grace_minutes)))
    upcoming_list: List[ShiftEvent] = []
    within_7d = 0
    active_shift: Optional[ShiftEvent] = None
    grace_shift: Optional[ShiftEvent] = None
    next_shift: Optional[ShiftEvent] = None

    for ev in shifts:
        ev_start = _parse_iso_utc(ev.start_iso)
        ev_depart = (
            _parse_iso_utc(ev.depart_home_iso)
            if ev.depart_home_iso
            else (ev_start - timedelta(minutes=max(0, int(cfg.leave_early_minutes))))
        )
        ev_arrival = _parse_iso_utc(ev.arrival_home_iso)
        if ev_arrival >= now_utc:
            upcoming_list.append(ev)
        if ev_depart <= horizon_7d and ev_arrival >= now_utc:
            within_7d += 1
        if ev_depart <= now_utc <= ev_arrival and active_shift is None:
            active_shift = ev
        elif (
            grace_td.total_seconds() > 0
            and ev_arrival < now_utc <= ev_arrival + grace_td
            and grace_shift is None
        ):
            grace_shift = ev
        elif ev_depart > now_utc and next_shift is None:
            next_shift = ev

    warning: Optional[str] = None
    if cfg.enabled:
        if sync_error:
            warning = f"日历同步异常（{sync_error}），请检查日历订阅链接（ICS）是否有效"
        elif cfg.ics_url.strip() and within_7d == 0:
            warning = "未来 7 天未读到任何排班日程，请检查日历订阅链接是否过期或排班关键词是否正确"

    coming_active = (
        coming_home_until is not None
        and now_utc < coming_home_until
        and base_phase not in ("early_coast", "ramp_down")
    )
    boost_active = (
        arrival_boost_until is not None
        and now_utc < arrival_boost_until
        and base_phase not in ("early_coast", "ramp_down")
        and (current_temp is None or current_temp < base_target - 0.12)
    )

    if not cfg.enabled:
        return (
            base_target,
            base_phase,
            base_detail,
            CommuteEcoStatus(
                enabled=False,
                state="disabled",
                home_occupied=home_occupied,
                upcoming_shifts_count=len(upcoming_list),
                upcoming_shifts=upcoming_list[:6],
                last_sync_at=last_sync_at,
                detail="排班通勤节能未开启",
            ),
        )

    if override_active:
        return (
            base_target,
            base_phase,
            base_detail,
            CommuteEcoStatus(
                enabled=True,
                state="normal",
                home_occupied=home_occupied,
                arrival_boost_active=boost_active,
                arrival_boost_until=arrival_boost_until.astimezone(BEIJING_TZ).isoformat() if boost_active and arrival_boost_until else None,
                coming_home_active=coming_active,
                coming_home_until=coming_home_until.astimezone(BEIJING_TZ).isoformat() if coming_active and coming_home_until else None,
                active_shift=active_shift,
                next_shift=next_shift,
                upcoming_shifts_count=len(upcoming_list),
                upcoming_shifts=upcoming_list[:6],
                last_sync_at=last_sync_at,
                calendar_warning=warning,
                detail="临时手动调温覆盖中，排班节能暂停",
            ),
        )

    base_status = dict(
        enabled=True,
        home_occupied=home_occupied,
        arrival_boost_active=boost_active,
        arrival_boost_until=arrival_boost_until.astimezone(BEIJING_TZ).isoformat() if boost_active and arrival_boost_until else None,
        coming_home_active=coming_active,
        coming_home_until=coming_home_until.astimezone(BEIJING_TZ).isoformat() if coming_active and coming_home_until else None,
        active_shift=active_shift,
        next_shift=next_shift,
        upcoming_shifts_count=len(upcoming_list),
        upcoming_shifts=upcoming_list[:6],
        last_sync_at=last_sync_at,
        calendar_warning=warning,
    )

    if boost_active or coming_active:
        msg = (
            f"🔥 归家速暖脉冲生效中（快速拉升暖气片温度 → {base_target:.1f}°C）"
            if boost_active
            else f"🚗 收到回家信号，提前预升温至 {base_target:.1f}°C"
        )
        return (
            base_target,
            "preheat",
            msg,
            CommuteEcoStatus(
                state="arrival_boost" if boost_active else "preheating_home",
                detail=msg,
                **base_status,
            ),
        )

    if active_shift is not None:
        arrival_dt = _parse_iso_utc(active_shift.arrival_home_iso)
        mins_to_arrival = (arrival_dt - now_utc).total_seconds() / 60.0

        outdoor = outdoor_temp if outdoor_temp is not None else 5.0
        cold_factor = max(0.85, min(1.45, 1.0 + max(0.0, (10.0 - outdoor) * 0.025)))
        eff_rate = max(0.35, params.estimated_warmup_rate_c_per_h / cold_factor)
        ref_t = current_temp if current_temp is not None else cfg.eco_target_temp
        deficit = max(0.0, base_target - ref_t)
        req_preheat_min = min(75, max(20, math.ceil((deficit / eff_rate) * 60.0) + 10))

        arrival_hhmm = arrival_dt.astimezone(BEIJING_TZ).strftime("%H:%M")
        preheat_start_hhmm = (arrival_dt - timedelta(minutes=req_preheat_min)).astimezone(BEIJING_TZ).strftime("%H:%M")
        near_bedtime = (
            bedtime_coast_start_utc is not None
            and (bedtime_coast_start_utc - arrival_dt).total_seconds() < 3600.0
        )

        if mins_to_arrival <= req_preheat_min and not near_bedtime:
            if home_occupied is True:
                msg = f"📅 排班尾声（{active_shift.summary}）· 家中有人，维持 {base_target:.1f}°C"
                return (
                    base_target,
                    base_phase,
                    base_detail,
                    CommuteEcoStatus(state="partner_home_hold", detail=msg, **base_status),
                )
            msg = f"📅 预计 {arrival_hhmm} 下班到家，归家预升温中 → {base_target:.1f}°C"
            return (
                base_target,
                "preheat",
                msg,
                CommuteEcoStatus(state="preheating_home", detail=msg, **base_status),
            )

        shift_start_dt = _parse_iso_utc(active_shift.start_iso)
        outbound_window = now_utc < shift_start_dt

        if home_occupied is True:
            msg = (
                f"📅 即将上班（{active_shift.summary}）· 家中有人，保持 {base_target:.1f}°C"
                if outbound_window
                else f"📅 上班时段（{active_shift.summary}）· 家中有人，保持 {base_target:.1f}°C"
            )
            return (
                base_target,
                base_phase,
                base_detail,
                CommuteEcoStatus(state="partner_home_hold", detail=msg, **base_status),
            )

        eco_t = round(min(base_target, cfg.eco_target_temp), 1)
        if near_bedtime:
            msg = (
                f"📅 排班通勤节能（{active_shift.summary} · {eco_t:.1f}°C）"
                f"· 预计 {arrival_hhmm} 到家临近睡前降温，暂不提前猛烧预热"
            )
        elif outbound_window:
            msg = f"📅 已出门去上班（{active_shift.summary} · {eco_t:.1f}°C）· 预计 {preheat_start_hhmm} 提前回暖"
        else:
            msg = f"📅 排班通勤节能（{active_shift.summary} · {eco_t:.1f}°C）· 预计 {preheat_start_hhmm} 提前回暖"
        return (
            eco_t,
            base_phase,
            msg,
            CommuteEcoStatus(state="eco_active", detail=msg, **base_status),
        )

    if (
        grace_shift is not None
        and home_occupied is not True
        and base_phase not in ("early_coast", "ramp_down")
    ):
        arrival_dt = _parse_iso_utc(grace_shift.arrival_home_iso)
        grace_end_dt = arrival_dt + grace_td
        near_bedtime = (
            bedtime_coast_start_utc is not None
            and (bedtime_coast_start_utc - arrival_dt).total_seconds() < 3600.0
        )
        if not near_bedtime:
            arrival_hhmm = arrival_dt.astimezone(BEIJING_TZ).strftime("%H:%M")
            grace_end_hhmm = grace_end_dt.astimezone(BEIJING_TZ).strftime("%H:%M")
            msg = f"📅 已过预计到家时间（{arrival_hhmm}），保温等待归家至 {grace_end_hhmm} → {base_target:.1f}°C"
            grace_status = dict(base_status, active_shift=grace_shift)
            return (
                base_target,
                "preheat",
                msg,
                CommuteEcoStatus(state="preheating_home", detail=msg, **grace_status),
            )

    if cfg.away_mode_scope == "any_away" and home_occupied is False:
        eco_t = round(min(base_target, cfg.eco_target_temp), 1)
        msg = f"🏠 全员离家节能中（{eco_t:.1f}°C）· 回家自动触发速暖脉冲"
        return (
            eco_t,
            base_phase,
            msg,
            CommuteEcoStatus(state="eco_active", detail=msg, **base_status),
        )

    if next_shift is not None:
        dep_dt = (
            _parse_iso_utc(next_shift.depart_home_iso)
            if next_shift.depart_home_iso
            else (_parse_iso_utc(next_shift.start_iso) - timedelta(minutes=max(0, int(cfg.leave_early_minutes))))
        )
        dep_bj = dep_dt.astimezone(BEIJING_TZ)
        msg = f"居家常规运行 · 预计 {dep_bj.strftime('%m/%d %H:%M')} 出门（{next_shift.summary}）"
    else:
        msg = "居家常规运行"
    return (
        base_target,
        base_phase,
        base_detail,
        CommuteEcoStatus(state="normal", detail=msg, **base_status),
    )
