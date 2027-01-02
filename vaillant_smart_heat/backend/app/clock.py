"""Deterministic clock abstraction for Vaillant SmartHeat V5."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os

BEIJING_TZ = timezone(timedelta(hours=8))


def resolve_local_time(now_utc: datetime) -> datetime:
    """Convert UTC timestamp to local wall-clock time, defaulting unset container UTC to Beijing CST."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    local_dt = now_utc.astimezone()
    tz_env = os.environ.get("TZ", "").strip()
    if local_dt.utcoffset() == timedelta(0) and not tz_env:
        tz_name = (local_dt.tzname() or "").strip().upper()
        if tz_name in ("", "UTC"):
            return now_utc.astimezone(BEIJING_TZ)
    return local_dt


class Clock:
    """Base clock interface providing UTC, local, and Beijing timestamps."""

    def now_utc(self) -> datetime:
        raise NotImplementedError

    def now_beijing(self) -> datetime:
        return self.now_utc().astimezone(BEIJING_TZ)

    def now_local(self) -> datetime:
        return resolve_local_time(self.now_utc())


class SystemClock(Clock):
    """Production wall-clock implementation."""

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)


class VirtualClock(Clock):
    """Deterministic controllable clock for closed-loop replay and tests."""

    def __init__(self, initial_utc: datetime) -> None:
        if initial_utc.tzinfo is None:
            initial_utc = initial_utc.replace(tzinfo=timezone.utc)
        self._now_utc: datetime = initial_utc.astimezone(timezone.utc)

    def now_utc(self) -> datetime:
        return self._now_utc

    def set_utc(self, dt: datetime) -> None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        self._now_utc = dt.astimezone(timezone.utc)

    def advance(self, seconds: float) -> datetime:
        self._now_utc = self._now_utc + timedelta(seconds=float(seconds))
        return self._now_utc
