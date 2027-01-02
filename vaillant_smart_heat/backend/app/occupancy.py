"""Purified ICS shift parser, multi-entity OR presence, and pet-safe lux fusion engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from .clock import BEIJING_TZ
from .models import (
    OccupancyConfig,
    OccupancyMode,
    OccupancyStatus,
    SchedulePhase,
    ShiftEvent,
)
from .numerics import safe_float as _safe_float, sanitize_sensitive_text

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

_MAX_ICS_BYTES = 2 * 1024 * 1024  # 2 MiB safety cap against oversized calendar payloads


def normalize_ics_url(url: str) -> str:
    """Convert webcal:// or webcals:// calendar links to https://."""
    raw = (url or "").strip()
    if raw.lower().startswith("webcal://"):
        return "https://" + raw[len("webcal://"):]
    if raw.lower().startswith("webcals://"):
        return "https://" + raw[len("webcals://"):]
    return raw


def _parse_ics_dt(raw_val: str, params_str: str = "") -> Optional[datetime]:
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


def build_demo_ics(now_utc: datetime) -> str:
    """Build deterministic demo ICS schedule anchored to the injected clock timestamp."""
    now = now_utc.astimezone(BEIJING_TZ)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Vaillant SmartHeat//V5 Demo//CN"]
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


async def fetch_ics_text(ics_url: str, now_utc: datetime, demo_mode: bool = False) -> str:
    raw = (ics_url or "").strip()
    if raw.startswith("demo://") or (demo_mode and not raw):
        return build_demo_ics(now_utc)
    url = normalize_ics_url(raw)
    if not (url.startswith("https://") or url.startswith("http://")):
        raise ValueError("日历链接格式无效，请填写 webcal:// 或 https:// 订阅地址")
    timeout = aiohttp.ClientTimeout(total=12)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"User-Agent": "Vaillant-SmartHeat/5.0"}) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status}")
                cl_raw = resp.headers.get("Content-Length")
                if cl_raw is not None:
                    cl_val = _safe_float(cl_raw)
                    if cl_val is not None and cl_val > _MAX_ICS_BYTES:
                        raise RuntimeError("日历订阅响应体超过 2MB 上限")
                chunks: List[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(65536):
                    total += len(chunk)
                    if total > _MAX_ICS_BYTES:
                        raise RuntimeError("日历订阅响应体超过 2MB 上限")
                    chunks.append(chunk)
                return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception as exc:
        raise RuntimeError(sanitize_sensitive_text(str(exc))) from None


def parse_occupancy_state(state_obj: Optional[Dict[str, Any]]) -> Optional[bool]:
    if not state_obj:
        return None
    raw = str(state_obj.get("state", "")).strip().lower()
    if raw in ("", "unknown", "unavailable", "none"):
        return None
    if raw in ("on", "home", "true", "open", "occupied"):
        return True
    if raw in ("off", "not_home", "away", "false", "closed", "clear"):
        return False
    num = _safe_float(raw)
    if num is not None:
        return num > 0.0
    return None


def parse_iso_utc(iso_str: str) -> datetime:
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(timezone.utc)


def find_active_shift(
    now_utc: datetime,
    shifts: List[ShiftEvent],
    leave_early_minutes: int,
    preheat_grace_minutes: int = 0,
) -> Optional[ShiftEvent]:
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


@dataclass
class OccupancyDecision:
    """Output of a single OccupancyEngine evaluation cycle."""

    effective_target: float
    effective_phase: SchedulePhase
    effective_detail: str
    status: OccupancyStatus
    pending_homekit_sync: Optional[str] = None
    trigger_arrival_wake: bool = False


class OccupancyEngine:
    """Stateful multi-entity OR presence + ICS shift preheat + pet-safe lux verification engine."""

    def __init__(self) -> None:
        self._prev_home_occupied: Optional[bool] = None
        self._prev_primary_occupied: Optional[bool] = None
        self._prev_mode: OccupancyMode = "disabled"
        self._away_since: Optional[datetime] = None
        self._shift_checked_key: Optional[str] = None
        self._shift_checked_result: Optional[str] = None
        self._shift_away_overridden_key: Optional[str] = None
        self._arrival_boost_until: Optional[datetime] = None
        self._coming_home_until: Optional[datetime] = None
        self._preheat_latched_key: Optional[str] = None

    def trigger_coming_home(self, now_utc: datetime, minutes: int) -> None:
        mins = max(15, int(minutes))
        self._coming_home_until = now_utc + timedelta(minutes=mins)
        self._arrival_boost_until = now_utc + timedelta(minutes=mins)

    def cancel_arrival_boost(self) -> None:
        self._arrival_boost_until = None
        self._coming_home_until = None

    def reset_state(self) -> None:
        self._prev_home_occupied = None
        self._prev_primary_occupied = None
        self._prev_mode = "disabled"
        self._away_since = None
        self._shift_checked_key = None
        self._shift_checked_result = None
        self._shift_away_overridden_key = None
        self._arrival_boost_until = None
        self._coming_home_until = None
        self._preheat_latched_key = None

    def export_state(self) -> Dict[str, Any]:
        def _dt(v: Optional[datetime]) -> Optional[str]:
            return v.isoformat() if v is not None else None

        return {
            "prev_home_occupied": self._prev_home_occupied,
            "prev_primary_occupied": self._prev_primary_occupied,
            "prev_mode": self._prev_mode,
            "away_since": _dt(self._away_since),
            "shift_checked_key": self._shift_checked_key,
            "shift_checked_result": self._shift_checked_result,
            "shift_away_overridden_key": self._shift_away_overridden_key,
            "arrival_boost_until": _dt(self._arrival_boost_until),
            "coming_home_until": _dt(self._coming_home_until),
            "preheat_latched_key": self._preheat_latched_key,
        }

    def restore_state(self, data: Dict[str, Any], now_utc: datetime) -> None:
        if not isinstance(data, dict):
            return

        def _parse(raw: Any) -> Optional[datetime]:
            if not raw or not isinstance(raw, str):
                return None
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None

        if data.get("prev_home_occupied") is not None:
            self._prev_home_occupied = bool(data["prev_home_occupied"])
        if data.get("prev_primary_occupied") is not None:
            self._prev_primary_occupied = bool(data["prev_primary_occupied"])
        raw_mode = data.get("prev_mode")
        if raw_mode in ("disabled", "occupied_comfort", "away_eco", "partner_home_hold", "commute_preheat", "arrival_boost"):
            self._prev_mode = raw_mode
        self._away_since = _parse(data.get("away_since"))
        self._shift_checked_key = data.get("shift_checked_key") if isinstance(data.get("shift_checked_key"), str) else None
        self._shift_checked_result = data.get("shift_checked_result") if isinstance(data.get("shift_checked_result"), str) else None
        self._shift_away_overridden_key = data.get("shift_away_overridden_key") if isinstance(data.get("shift_away_overridden_key"), str) else None
        self._preheat_latched_key = data.get("preheat_latched_key") if isinstance(data.get("preheat_latched_key"), str) else None
        arr_until = _parse(data.get("arrival_boost_until"))
        self._arrival_boost_until = arr_until if (arr_until and arr_until > now_utc) else None
        com_until = _parse(data.get("coming_home_until"))
        self._coming_home_until = com_until if (com_until and com_until > now_utc) else None

    def _fuse_presence(
        self,
        now_utc: datetime,
        states_map: Dict[str, Dict[str, Any]],
        cfg: OccupancyConfig,
        active_shift: Optional[ShiftEvent],
        override_active: bool,
    ) -> Tuple[Optional[bool], List[str], int, Dict[str, Any]]:
        occ_entities = list(cfg.home_occupancy_entities or [])
        occupied_entities: List[str] = []
        valid_states: List[bool] = []
        for eid in occ_entities:
            parsed = parse_occupancy_state(states_map.get(eid))
            if parsed is True:
                occupied_entities.append(eid)
                valid_states.append(True)
            elif parsed is False:
                valid_states.append(False)

        if occupied_entities:
            primary_occupied: Optional[bool] = True
        elif valid_states:
            primary_occupied = False
        else:
            primary_occupied = None

        shift_key = (
            f"{active_shift.start_iso}|{active_shift.summary}"
            if (cfg.enabled and active_shift is not None)
            else None
        )
        if shift_key is None or (self._shift_checked_key is not None and self._shift_checked_key != shift_key):
            self._shift_checked_key = None
            self._shift_checked_result = None
            self._shift_away_overridden_key = None

        if self._prev_primary_occupied is False and primary_occupied is True:
            self._shift_away_overridden_key = None
            if self._shift_checked_key == shift_key:
                self._shift_checked_result = "home"
        if primary_occupied is not None:
            self._prev_primary_occupied = primary_occupied

        raw_home_occupied: Optional[bool] = primary_occupied
        bypass_away_debounce = False
        pending_homekit_sync: Optional[str] = None

        pres_eid = (cfg.presence_sensor_entity or "").strip()
        lux_eid = (cfg.illuminance_sensor_entity or "").strip()
        has_aux = bool(pres_eid and lux_eid)
        pres_occ = parse_occupancy_state(states_map.get(pres_eid)) if pres_eid else None
        lux_val = _safe_float((states_map.get(lux_eid) or {}).get("state")) if lux_eid else None
        lux_state = "disabled"
        lux_detail = ""
        shift_overridden = bool(shift_key is not None and self._shift_away_overridden_key == shift_key)

        if primary_occupied is False or shift_overridden:
            short_outing_bright = bool(
                primary_occupied is False
                and not shift_overridden
                and cfg.enabled
                and cfg.away_mode_scope == "any_away"
                and active_shift is None
                and cfg.any_away_require_dark
                and lux_val is not None
                and lux_val >= cfg.light_on_lux_threshold
            )
            if has_aux:
                if pres_occ is True and lux_val is not None:
                    if lux_val >= cfg.light_on_lux_threshold:
                        self._shift_away_overridden_key = None
                        if shift_key is not None and self._shift_checked_key == shift_key:
                            self._shift_checked_result = "home"
                        raw_home_occupied = True
                        lux_state = "confirmed_human"
                        lux_detail = (
                            f"客厅人在 + 光照 {lux_val:.0f} lux (≥{cfg.light_on_lux_threshold:.0f})，确认有人回家"
                        )
                        if (
                            primary_occupied is False
                            and cfg.sync_homekit_occupancy_switch
                            and self._prev_home_occupied is False
                        ):
                            pending_homekit_sync = "turn_on"
                    else:
                        lux_state = "pet_filtered"
                        lux_detail = (
                            f"客厅触发但光照偏暗 ({lux_val:.0f} lux < {cfg.light_on_lux_threshold:.0f})，"
                            "已过滤防宠物误判"
                        )
                        if shift_overridden:
                            raw_home_occupied = False
                            bypass_away_debounce = True
                elif short_outing_bright:
                    raw_home_occupied = True
                    lux_state = "short_outing_light_hold"
                    lux_detail = (
                        f"短时外出亮灯保持（客厅 {lux_val:.0f} lux ≥ {cfg.light_on_lux_threshold:.0f}），"
                        "暂不切入离家节能"
                    )
                elif shift_overridden:
                    raw_home_occupied = False
                    bypass_away_debounce = True
                    lux_state = "shift_missed_away_synced"
                    lux_detail = "班表出门核验为离家，温和节能运行中"
                else:
                    lux_state = "sensor_idle"
                    lux_detail = (
                        f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                        if lux_val is not None
                        else "等待人在/光照传感器上报"
                    )
            elif short_outing_bright:
                raw_home_occupied = True
                lux_state = "short_outing_light_hold"
                lux_detail = (
                    f"短时外出亮灯保持（客厅 {lux_val:.0f} lux ≥ {cfg.light_on_lux_threshold:.0f}），暂不切入离家节能"
                )
            elif shift_overridden:
                raw_home_occupied = False
                bypass_away_debounce = True
                lux_state = "shift_missed_away_synced"
                lux_detail = "班表出门核验为离家，温和节能运行中"

        elif cfg.enabled and active_shift is not None and not override_active and primary_occupied is True:
            shift_start_dt = parse_iso_utc(active_shift.start_iso)
            shift_end_dt = parse_iso_utc(active_shift.end_iso)
            shift_depart_dt = (
                parse_iso_utc(active_shift.depart_home_iso)
                if active_shift.depart_home_iso
                else (shift_start_dt - timedelta(minutes=max(0, int(cfg.leave_early_minutes))))
            )
            check_before = max(0, int(cfg.shift_away_check_before_min))
            check_at = max(shift_depart_dt, shift_start_dt - timedelta(minutes=check_before))
            if check_before > 0 and check_at <= now_utc < shift_end_dt and has_aux:
                if self._shift_checked_key != shift_key:
                    if (
                        pres_occ is False
                        and lux_val is not None
                        and lux_val <= cfg.light_off_lux_threshold
                    ):
                        self._shift_checked_key = shift_key
                        self._shift_checked_result = "missed_away"
                        self._shift_away_overridden_key = shift_key
                        raw_home_occupied = False
                        bypass_away_debounce = True
                        lux_state = "shift_missed_away_synced"
                        lux_detail = (
                            f"上班前核验：客厅无人且关灯 ({lux_val:.0f} lux ≤ {cfg.light_off_lux_threshold:.0f})，"
                            "判定 HomeKit 漏切离家"
                        )
                        if cfg.sync_homekit_occupancy_switch:
                            pending_homekit_sync = "turn_off"
                    elif pres_occ is not None or lux_val is not None:
                        self._shift_checked_key = shift_key
                        self._shift_checked_result = "home"
                        lux_state = "shift_checked_home"
                        lux_val_str = f"{lux_val:.0f} lux" if lux_val is not None else "未知光照"
                        state_desc = "有人" if pres_occ is True else "亮灯/非关灯状态"
                        lux_detail = f"上班前核验：客厅{state_desc} ({lux_val_str})，确认家中有人，维持舒适供暖"
                    else:
                        lux_state = "sensor_idle"
                        lux_detail = "上班前核验：等待客厅人在/光照传感器数据"
                elif self._shift_checked_result == "home":
                    lux_state = "shift_checked_home"
                    lux_detail = "本次班表已核验家中有人，维持正常舒适供暖"
                else:
                    lux_state = (
                        "confirmed_human"
                        if (pres_occ is True and lux_val is not None and lux_val >= cfg.light_on_lux_threshold)
                        else "sensor_idle"
                    )
                    lux_detail = (
                        f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                        if lux_val is not None
                        else "等待人在/光照传感器上报"
                    )
            elif has_aux:
                lux_state = (
                    "confirmed_human"
                    if (pres_occ is True and lux_val is not None and lux_val >= cfg.light_on_lux_threshold)
                    else "sensor_idle"
                )
                lux_detail = (
                    f"客厅传感器待命中（当前 {lux_val:.0f} lux）"
                    if lux_val is not None
                    else "等待人在/光照传感器上报"
                )
        elif has_aux:
            lux_state = (
                "confirmed_human"
                if (pres_occ is True and lux_val is not None and lux_val >= cfg.light_on_lux_threshold)
                else "sensor_idle"
            )
            lux_detail = (
                f"非排班时段不触发离家核验（当前 {lux_val:.0f} lux）"
                if lux_val is not None
                else "非排班时段传感器待命"
            )

        debounce_sec = max(0, int(cfg.away_debounce_minutes)) * 60
        away_debounce_rem = 0
        if raw_home_occupied is True:
            self._away_since = None
            home_occupied: Optional[bool] = True
        elif raw_home_occupied is False:
            if not bypass_away_debounce and self._prev_home_occupied is True and debounce_sec > 0:
                if self._away_since is None:
                    self._away_since = now_utc
                elapsed = (now_utc - self._away_since).total_seconds()
                if elapsed >= debounce_sec:
                    home_occupied = False
                else:
                    home_occupied = True
                    away_debounce_rem = max(1, int(debounce_sec - elapsed))
            else:
                self._away_since = None
                home_occupied = False
        else:
            home_occupied = None

        lux_meta = {
            "presence_sensor_occupied": pres_occ,
            "current_illuminance_lux": round(lux_val, 1) if lux_val is not None else None,
            "presence_lux_state": lux_state,
            "presence_lux_detail": lux_detail,
            "pending_homekit_sync": pending_homekit_sync,
        }
        return home_occupied, occupied_entities, away_debounce_rem, lux_meta

    def evaluate(
        self,
        *,
        now_utc: datetime,
        base_target: float,
        base_phase: SchedulePhase,
        base_detail: str,
        current_temp: Optional[float],
        outdoor_temp: Optional[float],
        warmup_rate_c_per_h: float,
        cfg: OccupancyConfig,
        shifts: List[ShiftEvent],
        states_map: Dict[str, Dict[str, Any]],
        last_sync_at: Optional[str],
        sync_error: Optional[str],
        override_active: bool,
        bedtime_coast_start_utc: Optional[datetime] = None,
    ) -> OccupancyDecision:
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        active_shift_for_pres = (
            find_active_shift(now_utc, shifts, cfg.leave_early_minutes, cfg.preheat_grace_minutes)
            if cfg.enabled
            else None
        )
        home_occupied, occupied_entities, away_debounce_rem, lux_meta = self._fuse_presence(
            now_utc, states_map, cfg, active_shift_for_pres, override_active
        )

        trigger_arrival_wake = False
        if base_phase in ("early_coast", "ramp_down"):
            self._arrival_boost_until = None
            self._coming_home_until = None
        elif (
            cfg.enabled
            and home_occupied is True
            and self._prev_home_occupied is False
            and self._prev_mode == "away_eco"
            and (current_temp is None or current_temp < base_target - 0.25)
        ):
            self._arrival_boost_until = now_utc + timedelta(minutes=cfg.arrival_boost_minutes)
            self._coming_home_until = None
            trigger_arrival_wake = True

        if home_occupied is not None:
            self._prev_home_occupied = home_occupied

        horizon_7d = now_utc + timedelta(days=7)
        grace_td = timedelta(minutes=max(0, int(cfg.preheat_grace_minutes)))
        upcoming_list: List[ShiftEvent] = []
        within_7d = 0
        active_shift: Optional[ShiftEvent] = None
        grace_shift: Optional[ShiftEvent] = None
        next_shift: Optional[ShiftEvent] = None

        for ev in shifts:
            ev_start = parse_iso_utc(ev.start_iso)
            ev_depart = (
                parse_iso_utc(ev.depart_home_iso)
                if ev.depart_home_iso
                else (ev_start - timedelta(minutes=max(0, int(cfg.leave_early_minutes))))
            )
            ev_arrival = parse_iso_utc(ev.arrival_home_iso)
            if ev_arrival >= now_utc:
                upcoming_list.append(ev)
            if ev_depart <= horizon_7d and ev_arrival >= now_utc:
                within_7d += 1
            if ev_depart <= now_utc <= ev_arrival and active_shift is None:
                active_shift = ev
            elif grace_td.total_seconds() > 0 and ev_arrival < now_utc <= ev_arrival + grace_td and grace_shift is None:
                grace_shift = ev
            elif ev_depart > now_utc and next_shift is None:
                next_shift = ev

        warning: Optional[str] = None
        if cfg.enabled:
            if sync_error:
                safe_err = sanitize_sensitive_text(sync_error)
                warning = f"日历同步异常（{safe_err}），请检查日历订阅链接（ICS）是否有效"
            elif cfg.ics_url.strip() and within_7d == 0:
                warning = "未来 7 天未读到任何排班日程，请检查日历订阅链接是否过期或排班关键词是否正确"

        coming_active = (
            self._coming_home_until is not None
            and now_utc < self._coming_home_until
            and base_phase not in ("early_coast", "ramp_down")
        )
        boost_active = (
            self._arrival_boost_until is not None
            and now_utc < self._arrival_boost_until
            and base_phase not in ("early_coast", "ramp_down")
            and (current_temp is None or current_temp < base_target - 0.12)
        )

        common = dict(
            enabled=cfg.enabled,
            home_occupied=home_occupied,
            occupancy_entities=list(cfg.home_occupancy_entities or []),
            occupied_entities=occupied_entities,
            away_debounce_remaining_sec=away_debounce_rem,
            presence_sensor_occupied=lux_meta["presence_sensor_occupied"],
            current_illuminance_lux=lux_meta["current_illuminance_lux"],
            presence_lux_state=lux_meta["presence_lux_state"],
            presence_lux_detail=lux_meta["presence_lux_detail"],
            arrival_boost_active=boost_active,
            arrival_boost_until=(
                self._arrival_boost_until.astimezone(BEIJING_TZ).isoformat()
                if boost_active and self._arrival_boost_until
                else None
            ),
            coming_home_active=coming_active,
            coming_home_until=(
                self._coming_home_until.astimezone(BEIJING_TZ).isoformat()
                if coming_active and self._coming_home_until
                else None
            ),
            active_shift=active_shift,
            next_shift=next_shift,
            upcoming_shifts_count=len(upcoming_list),
            upcoming_shifts=upcoming_list[:6],
            last_sync_at=last_sync_at,
            calendar_warning=warning,
        )

        eff_target = base_target
        eff_phase = base_phase
        eff_detail = base_detail
        mode: OccupancyMode = "occupied_comfort"
        detail_msg = "居家常规运行"

        if not cfg.enabled:
            mode = "disabled"
            self._preheat_latched_key = None
            detail_msg = "排班通勤节能未开启"
        elif override_active:
            mode = "occupied_comfort"
            self._preheat_latched_key = None
            detail_msg = "临时手动调温覆盖中，排班节能暂停"
        elif boost_active or coming_active:
            mode = "arrival_boost" if boost_active else "commute_preheat"
            eff_phase = "preheat"
            detail_msg = (
                f"归家速暖脉冲生效中（快速拉升暖气片温度 → {base_target:.1f}°C）"
                if boost_active
                else f"收到回家信号，提前预升温至 {base_target:.1f}°C"
            )
            eff_detail = detail_msg
        elif active_shift is not None:
            active_shift_key = f"{active_shift.start_iso}|{active_shift.summary}"
            if self._preheat_latched_key is not None and self._preheat_latched_key != active_shift_key:
                self._preheat_latched_key = None
            arrival_dt = parse_iso_utc(active_shift.arrival_home_iso)
            mins_to_arrival = (arrival_dt - now_utc).total_seconds() / 60.0
            outdoor = outdoor_temp if outdoor_temp is not None else 5.0
            cold_factor = max(0.85, min(1.45, 1.0 + max(0.0, (10.0 - outdoor) * 0.025)))
            eff_rate = max(0.35, warmup_rate_c_per_h / cold_factor)
            ref_t = current_temp if current_temp is not None else cfg.eco_target_temp
            deficit = max(0.0, base_target - ref_t)
            req_preheat_min = min(75, max(20, math.ceil((deficit / eff_rate) * 60.0) + 10))
            arrival_hhmm = arrival_dt.astimezone(BEIJING_TZ).strftime("%H:%M")
            preheat_start_hhmm = (arrival_dt - timedelta(minutes=req_preheat_min)).astimezone(BEIJING_TZ).strftime("%H:%M")
            near_bedtime = (
                bedtime_coast_start_utc is not None
                and (bedtime_coast_start_utc - arrival_dt).total_seconds() < 3600.0
            )
            preheat_triggered = (
                (mins_to_arrival <= req_preheat_min or self._preheat_latched_key == active_shift_key)
                and not near_bedtime
                and base_phase not in ("early_coast", "ramp_down")
            )
            if preheat_triggered:
                if home_occupied is True:
                    self._preheat_latched_key = None
                    mode = "partner_home_hold"
                    detail_msg = f"排班尾声（{active_shift.summary}）· 家中有人，维持 {base_target:.1f}°C"
                else:
                    # Monotonic latch: once commute_preheat starts, shrinking deficit never bounces back to away_eco
                    self._preheat_latched_key = active_shift_key
                    mode = "commute_preheat"
                    eff_phase = "preheat"
                    detail_msg = f"预计 {arrival_hhmm} 下班到家，归家预升温中 → {base_target:.1f}°C"
                    eff_detail = detail_msg
            else:
                if near_bedtime or base_phase in ("early_coast", "ramp_down"):
                    self._preheat_latched_key = None
                shift_start_dt = parse_iso_utc(active_shift.start_iso)
                outbound_window = now_utc < shift_start_dt
                if home_occupied is True:
                    mode = "partner_home_hold"
                    detail_msg = (
                        f"即将上班（{active_shift.summary}）· 家中有人，保持 {base_target:.1f}°C"
                        if outbound_window
                        else f"上班时段（{active_shift.summary}）· 家中有人，保持 {base_target:.1f}°C"
                    )
                else:
                    eco_t = round(min(base_target, cfg.eco_target_temp), 1)
                    mode = "away_eco"
                    eff_target = eco_t
                    if eff_phase == "preheat":
                        eff_phase = "steady"
                    if near_bedtime:
                        detail_msg = (
                            f"排班通勤节能（{active_shift.summary} · {eco_t:.1f}°C）· "
                            f"预计 {arrival_hhmm} 到家临近睡前降温，暂不提前猛烧"
                        )
                    else:
                        detail_msg = (
                            f"排班通勤节能（{active_shift.summary} · {eco_t:.1f}°C）· "
                            f"预计 {preheat_start_hhmm} 提前回暖"
                        )
                    eff_detail = detail_msg
        elif grace_shift is not None and home_occupied is not True and base_phase not in ("early_coast", "ramp_down"):
            self._preheat_latched_key = None
            arrival_dt = parse_iso_utc(grace_shift.arrival_home_iso)
            grace_end_dt = arrival_dt + grace_td
            near_bedtime = (
                bedtime_coast_start_utc is not None
                and (bedtime_coast_start_utc - arrival_dt).total_seconds() < 3600.0
            )
            if not near_bedtime:
                mode = "commute_preheat"
                eff_phase = "preheat"
                common["active_shift"] = grace_shift
                arrival_hhmm = arrival_dt.astimezone(BEIJING_TZ).strftime("%H:%M")
                grace_end_hhmm = grace_end_dt.astimezone(BEIJING_TZ).strftime("%H:%M")
                detail_msg = f"已过预计到家时间（{arrival_hhmm}），保温等待归家至 {grace_end_hhmm} → {base_target:.1f}°C"
                eff_detail = detail_msg
        elif cfg.away_mode_scope == "any_away" and home_occupied is False:
            self._preheat_latched_key = None
            eco_t = round(min(base_target, cfg.eco_target_temp), 1)
            mode = "away_eco"
            eff_target = eco_t
            if eff_phase == "preheat":
                eff_phase = "steady"
            detail_msg = f"全员离家节能中（{eco_t:.1f}°C）· 回家自动触发速暖脉冲"
            eff_detail = detail_msg
        elif next_shift is not None:
            self._preheat_latched_key = None
            dep_dt = (
                parse_iso_utc(next_shift.depart_home_iso)
                if next_shift.depart_home_iso
                else (parse_iso_utc(next_shift.start_iso) - timedelta(minutes=max(0, int(cfg.leave_early_minutes))))
            )
            dep_bj = dep_dt.astimezone(BEIJING_TZ)
            detail_msg = f"居家常规运行 · 预计 {dep_bj.strftime('%m/%d %H:%M')} 出门（{next_shift.summary}）"
        else:
            self._preheat_latched_key = None

        if away_debounce_rem > 0 and cfg.enabled:
            rem_min = max(1, (away_debounce_rem + 59) // 60)
            detail_msg = f"{detail_msg} · 全员离开防抖确认剩 {rem_min} 分钟"

        # Clean up expired boost/coming-home windows after reaching near-target
        if not boost_active and self._arrival_boost_until is not None:
            if (current_temp is not None and current_temp >= base_target - 0.12) or now_utc >= self._arrival_boost_until:
                self._arrival_boost_until = None
        if self._coming_home_until is not None and (
            now_utc >= self._coming_home_until
            or (current_temp is not None and current_temp >= base_target - 0.12)
        ):
            self._coming_home_until = None

        self._prev_mode = mode
        return OccupancyDecision(
            effective_target=eff_target,
            effective_phase=eff_phase,
            effective_detail=eff_detail,
            status=OccupancyStatus(mode=mode, detail=detail_msg, **common),
            pending_homekit_sync=lux_meta["pending_homekit_sync"],
            trigger_arrival_wake=trigger_arrival_wake,
        )
