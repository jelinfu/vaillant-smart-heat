"""Beijing-time (UTC+8) CH and DHW gas accumulation ledger tracking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from .database import BEIJING_TZ, Database


def _safe_float(val: Any) -> Optional[float]:
    try:
        if val in (None, "", "unknown", "unavailable"):
            return None
        return float(val)
    except (ValueError, TypeError):
        return None


class BeijingGasLedgerService:
    """Maintains Beijing midnight (00:00 CST) daily and monthly gas totals independently of gateway clock."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.ch_ledger: Optional[Dict[str, Any]] = self.db.load_gas_ledger()
        self.dhw_ledger: Optional[Dict[str, Any]] = self.db.load_dhw_gas_ledger()

    def reset(self) -> None:
        """Reset cached and persisted Beijing-time CH & DHW gas ledgers."""
        self.ch_ledger = None
        self.dhw_ledger = None
        self.db.delete_gas_ledger()
        self.db.delete_dhw_gas_ledger()

    @staticmethod
    def is_full_beijing_day(started_iso: Optional[str]) -> bool:
        """Return True if recording for that Beijing day started near 00:00 CST."""
        if not started_iso:
            return False
        try:
            dt = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
        except ValueError:
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_bj = dt.astimezone(BEIJING_TZ)
        return dt_bj.hour == 0 and dt_bj.minute <= 30

    def bootstrap_ch_ledger_from_telemetry(self, factor: float) -> Optional[Dict[str, Any]]:
        """Backfill Beijing-time daily gas totals from existing DB telemetry samples."""
        rows = self.db.query_gas_telemetry_history(days=3)
        if not rows:
            return None

        scale = max(0.01, float(factor))
        daily_raw: Dict[str, float] = {}
        day_started_at: Dict[str, str] = {}
        prev_cal: Optional[float] = None
        last_dt_bj: Optional[datetime] = None

        for r in rows:
            val = _safe_float(r.get("gas_today_kwh"))
            if val is None or val < 0:
                continue
            try:
                dt = datetime.fromisoformat(str(r["ts"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_bj = dt.astimezone(BEIJING_TZ)
            day_bj = dt_bj.strftime("%Y-%m-%d")

            if day_bj not in day_started_at:
                day_started_at[day_bj] = dt_bj.isoformat()
                daily_raw.setdefault(day_bj, 0.0)

            if prev_cal is not None:
                if val >= prev_cal:
                    delta_cal = val - prev_cal
                elif (prev_cal - val) > 0.2:
                    # Vaillant gateway daily counter rolled over mid-day
                    delta_cal = val
                else:
                    delta_cal = 0.0
                daily_raw[day_bj] = round(daily_raw[day_bj] + (delta_cal / scale), 4)

            prev_cal = val
            last_dt_bj = dt_bj

        if prev_cal is None or last_dt_bj is None:
            return None

        return {
            "last_raw_today": round(prev_cal / scale, 4),
            "last_day_bj": last_dt_bj.strftime("%Y-%m-%d"),
            "last_month_bj": last_dt_bj.strftime("%Y-%m"),
            "daily_raw": daily_raw,
            "day_started_at": day_started_at,
            "monthly_raw": {},
        }

    def step_ledger(
        self,
        ledger: Optional[Dict[str, Any]],
        save_fn: Callable[[Dict[str, Any]], None],
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        reset_drop_threshold: float,
        bootstrap_fn: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Advance a Beijing-time daily/monthly gas ledger regardless of gateway clock."""
        if raw_today is None or raw_today < 0:
            return ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday

        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        now_bj = now_utc.astimezone(BEIJING_TZ)
        today_bj = now_bj.strftime("%Y-%m-%d")
        yesterday_bj = (now_bj - timedelta(days=1)).strftime("%Y-%m-%d")
        month_bj = now_bj.strftime("%Y-%m")

        if ledger is None:
            boot = bootstrap_fn() if bootstrap_fn is not None else None
            if boot is not None:
                ledger = boot
            else:
                monthly_init = {month_bj: round(raw_monthly, 4)} if raw_monthly is not None else {}
                new_ledger: Dict[str, Any] = {
                    "last_raw_today": round(raw_today, 4),
                    "last_day_bj": today_bj,
                    "last_month_bj": month_bj,
                    "daily_raw": {today_bj: round(raw_today, 4)},
                    "day_started_at": {today_bj: now_bj.isoformat()},
                    "monthly_raw": monthly_init,
                }
                save_fn(new_ledger)
                return new_ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday

        daily_raw: Dict[str, float] = dict(ledger.get("daily_raw") or {})
        day_started_at: Dict[str, str] = dict(ledger.get("day_started_at") or {})
        monthly_raw: Dict[str, float] = dict(ledger.get("monthly_raw") or {})

        prev = _safe_float(ledger.get("last_raw_today"))
        if prev is None:
            delta = 0.0
        elif raw_today >= prev:
            delta = raw_today - prev
        elif (prev - raw_today) > reset_drop_threshold:
            # Vaillant counter reset mid-day (e.g. ~13:20 CST)
            delta = raw_today
        else:
            delta = 0.0

        day_rolled = today_bj != ledger.get("last_day_bj")
        month_rolled = month_bj != ledger.get("last_month_bj")
        seeded_month = False

        if day_rolled:
            daily_raw[today_bj] = round(delta, 4)
            day_started_at[today_bj] = now_bj.isoformat()
        else:
            if today_bj not in day_started_at:
                day_started_at[today_bj] = now_bj.isoformat()
            daily_raw[today_bj] = round(float(daily_raw.get(today_bj, 0.0)) + delta, 4)

        if month_rolled:
            monthly_raw[month_bj] = round(delta, 4)
        elif month_bj not in monthly_raw:
            if raw_monthly is not None:
                monthly_raw[month_bj] = round(raw_monthly, 4)
                seeded_month = True
        else:
            monthly_raw[month_bj] = round(float(monthly_raw.get(month_bj, 0.0)) + delta, 4)

        if len(daily_raw) > 40:
            keep_days = sorted(daily_raw.keys())[-40:]
            daily_raw = {k: daily_raw[k] for k in keep_days}
            day_started_at = {k: day_started_at[k] for k in keep_days if k in day_started_at}
        if len(monthly_raw) > 13:
            keep_months = sorted(monthly_raw.keys())[-13:]
            monthly_raw = {k: monthly_raw[k] for k in keep_months}

        ledger["last_raw_today"] = round(raw_today, 4)
        ledger["last_day_bj"] = today_bj
        ledger["last_month_bj"] = month_bj
        ledger["daily_raw"] = daily_raw
        ledger["day_started_at"] = day_started_at
        ledger["monthly_raw"] = monthly_raw

        if delta > 0 or day_rolled or month_rolled or seeded_month:
            save_fn(ledger)

        today_out = float(daily_raw.get(today_bj, 0.0))
        if yesterday_bj in daily_raw and self.is_full_beijing_day(day_started_at.get(yesterday_bj)):
            yesterday_out: Optional[float] = float(daily_raw[yesterday_bj])
        else:
            yesterday_out = raw_yesterday

        monthly_out: Optional[float] = (
            float(monthly_raw[month_bj]) if month_bj in monthly_raw else raw_monthly
        )
        return ledger, today_out, yesterday_out, monthly_out, yesterday_out

    def update_ch_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        factor: float,
    ) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Track CH gas totals with exact Beijing 00:00 daily/monthly resets."""
        ledger, today_out, yest_out, mon_out, cal_yest = self.step_ledger(
            self.ch_ledger,
            self.db.save_gas_ledger,
            now_utc,
            raw_today,
            raw_yesterday,
            raw_monthly,
            reset_drop_threshold=0.5,
            bootstrap_fn=lambda: self.bootstrap_ch_ledger_from_telemetry(factor),
        )
        self.ch_ledger = ledger
        return today_out, yest_out, mon_out, cal_yest

    def update_dhw_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        """Track DHW gas totals with exact Beijing 00:00 daily/monthly resets."""
        ledger, today_out, yest_out, mon_out, _ = self.step_ledger(
            self.dhw_ledger,
            self.db.save_dhw_gas_ledger,
            now_utc,
            raw_today,
            raw_yesterday,
            raw_monthly,
            reset_drop_threshold=0.2,
            bootstrap_fn=None,
        )
        self.dhw_ledger = ledger
        return today_out, yest_out, mon_out
