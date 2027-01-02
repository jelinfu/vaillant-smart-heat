"""Beijing-time (UTC+8) CH and DHW gas accumulation ledger tracking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from .database import BEIJING_TZ, Database
from .numerics import safe_float as _safe_float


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
                elif prev_cal > 0 and val <= prev_cal * 0.2:
                    # Vaillant gateway daily counter rolled over mid-day (near-zero / sharp drop)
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
            "last_year_bj": last_dt_bj.strftime("%Y"),
            "daily_raw": daily_raw,
            "day_started_at": day_started_at,
            "monthly_raw": {},
            "yearly_raw": {},
            "yearly_cloud_synced": False,
            "prev_year_cloud_ref": None,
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
        raw_yearly: Optional[float] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Advance a Beijing-time daily/monthly/yearly gas ledger regardless of gateway clock."""
        if raw_today is None or raw_today < 0:
            return ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday

        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        now_bj = now_utc.astimezone(BEIJING_TZ)
        today_bj = now_bj.strftime("%Y-%m-%d")
        yesterday_bj = (now_bj - timedelta(days=1)).strftime("%Y-%m-%d")
        month_bj = now_bj.strftime("%Y-%m")
        year_bj = now_bj.strftime("%Y")

        if ledger is None:
            boot = bootstrap_fn() if bootstrap_fn is not None else None
            if boot is not None:
                ledger = boot
            else:
                monthly_init = {month_bj: round(raw_monthly, 4)} if raw_monthly is not None else {}
                yearly_init: Dict[str, float] = {}
                if raw_yearly is not None or raw_monthly is not None:
                    yearly_init[year_bj] = round(max(raw_yearly or 0.0, raw_monthly or 0.0), 4)
                new_ledger: Dict[str, Any] = {
                    "last_raw_today": round(raw_today, 4),
                    "last_day_bj": today_bj,
                    "last_month_bj": month_bj,
                    "last_year_bj": year_bj,
                    "daily_raw": {today_bj: round(raw_today, 4)},
                    "day_started_at": {today_bj: now_bj.isoformat()},
                    "monthly_raw": monthly_init,
                    "yearly_raw": yearly_init,
                    "yearly_cloud_synced": True,
                    "prev_year_cloud_ref": round(raw_yearly, 4) if raw_yearly is not None else None,
                }
                save_fn(new_ledger)
                return new_ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday

        daily_raw: Dict[str, float] = dict(ledger.get("daily_raw") or {})
        day_started_at: Dict[str, str] = dict(ledger.get("day_started_at") or {})
        monthly_raw: Dict[str, float] = dict(ledger.get("monthly_raw") or {})
        yearly_raw: Dict[str, float] = dict(ledger.get("yearly_raw") or {})

        prev = _safe_float(ledger.get("last_raw_today"))
        pending_reset_count = int(_safe_float(ledger.get("pending_reset_count"), 0.0) or 0)
        pending_reset_val = _safe_float(ledger.get("pending_reset_val"))
        prev_pending_count = pending_reset_count
        next_last_raw_today = raw_today
        reset_confirmed = False
        safe_raw_today = _safe_float(raw_today)
        if safe_raw_today is None or safe_raw_today < 0:
            return ledger, raw_today, raw_yesterday, raw_monthly, raw_yesterday
        raw_today = safe_raw_today

        if prev is None:
            delta = 0.0
            pending_reset_count = 0
            pending_reset_val = None
        elif raw_today >= prev:
            delta = raw_today - prev
            pending_reset_count = 0
            pending_reset_val = None
        elif prev > 0 and raw_today <= prev * 0.2:
            # Immediate confirmation for sharp drop / near-zero gateway reset (e.g. ~13:20 CST)
            delta = raw_today
            pending_reset_count = 0
            pending_reset_val = None
            reset_confirmed = True
        elif (prev - raw_today) > reset_drop_threshold:
            # Moderate drop exceeding jitter threshold requires 2 consecutive confirmations
            pending_reset_count += 1
            pending_reset_val = raw_today
            if pending_reset_count >= 2:
                delta = raw_today
                pending_reset_count = 0
                pending_reset_val = None
                reset_confirmed = True
            else:
                delta = 0.0
                next_last_raw_today = prev
        else:
            # Minor cloud rollback / jitter: keep previous high-water mark and ignore
            delta = 0.0
            next_last_raw_today = prev
            pending_reset_count = 0
            pending_reset_val = None
        pending_reset_changed = pending_reset_count != prev_pending_count

        day_rolled = today_bj != ledger.get("last_day_bj")
        month_rolled = month_bj != ledger.get("last_month_bj")
        prev_year_bj = ledger.get("last_year_bj")
        year_rolled = prev_year_bj is not None and year_bj != prev_year_bj
        seeded_month = False
        seeded_year = False
        yearly_cloud_synced = bool(ledger.get("yearly_cloud_synced", True))
        prev_year_cloud_ref = _safe_float(ledger.get("prev_year_cloud_ref"))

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

        if year_rolled:
            # Beijing Jan 1 00:00 reset: ignore stale European-timezone cloud yearly counter until it drops
            yearly_raw[year_bj] = round(delta, 4)
            prev_year_cloud_ref = raw_yearly
            yearly_cloud_synced = not (raw_yearly is not None and raw_yearly > max(delta + 20.0, 50.0))
        elif year_bj not in yearly_raw:
            if raw_yearly is not None or month_bj in monthly_raw or raw_monthly is not None:
                month_base = float(monthly_raw.get(month_bj, raw_monthly or 0.0))
                yearly_raw[year_bj] = round(max(raw_yearly or 0.0, month_base), 4)
                yearly_cloud_synced = True
                prev_year_cloud_ref = raw_yearly
                seeded_year = True
        else:
            cur_y = round(float(yearly_raw[year_bj]) + delta, 4)
            if not yearly_cloud_synced and raw_yearly is not None:
                cloud_dropped = (
                    raw_yearly <= max(cur_y + 20.0, 50.0)
                    or (prev_year_cloud_ref is not None and prev_year_cloud_ref > 0 and raw_yearly < prev_year_cloud_ref * 0.5)
                )
                if cloud_dropped:
                    yearly_cloud_synced = True
                    seeded_year = True
            if yearly_cloud_synced and raw_yearly is not None and raw_yearly > cur_y:
                cur_y = round(raw_yearly, 4)
                seeded_year = True
            yearly_raw[year_bj] = cur_y

        if len(daily_raw) > 40:
            keep_days = sorted(daily_raw.keys())[-40:]
            daily_raw = {k: daily_raw[k] for k in keep_days}
            day_started_at = {k: day_started_at[k] for k in keep_days if k in day_started_at}
        if len(monthly_raw) > 13:
            keep_months = sorted(monthly_raw.keys())[-13:]
            monthly_raw = {k: monthly_raw[k] for k in keep_months}
        if len(yearly_raw) > 3:
            keep_years = sorted(yearly_raw.keys())[-3:]
            yearly_raw = {k: yearly_raw[k] for k in keep_years}

        ledger["last_raw_today"] = round(next_last_raw_today, 4)
        ledger["pending_reset_count"] = pending_reset_count
        ledger["pending_reset_val"] = round(pending_reset_val, 4) if pending_reset_val is not None else None
        ledger["last_day_bj"] = today_bj
        ledger["last_month_bj"] = month_bj
        ledger["last_year_bj"] = year_bj
        ledger["daily_raw"] = daily_raw
        ledger["day_started_at"] = day_started_at
        ledger["monthly_raw"] = monthly_raw
        ledger["yearly_raw"] = yearly_raw
        ledger["yearly_cloud_synced"] = yearly_cloud_synced
        ledger["prev_year_cloud_ref"] = round(prev_year_cloud_ref, 4) if prev_year_cloud_ref is not None else None

        if (
            delta > 0
            or reset_confirmed
            or pending_reset_changed
            or day_rolled
            or month_rolled
            or year_rolled
            or seeded_month
            or seeded_year
        ):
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

    def _read_yearly_raw(
        self,
        ledger: Optional[Dict[str, Any]],
        now_utc: datetime,
        fallback_raw_yearly: Optional[float] = None,
    ) -> Optional[float]:
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        year_bj = now_utc.astimezone(BEIJING_TZ).strftime("%Y")
        if ledger:
            yearly_raw = ledger.get("yearly_raw") or {}
            if year_bj in yearly_raw:
                return float(yearly_raw[year_bj])
        return fallback_raw_yearly

    def get_ch_yearly_raw(
        self,
        now_utc: datetime,
        fallback_raw_yearly: Optional[float] = None,
    ) -> Optional[float]:
        """Return live Beijing-time CH yearly raw gas consumption (kWh) with Jan 1 auto-reset."""
        return self._read_yearly_raw(self.ch_ledger, now_utc, fallback_raw_yearly)

    def get_dhw_yearly_raw(
        self,
        now_utc: datetime,
        fallback_raw_yearly: Optional[float] = None,
    ) -> Optional[float]:
        """Return live Beijing-time DHW yearly raw gas consumption (kWh) with Jan 1 auto-reset."""
        return self._read_yearly_raw(self.dhw_ledger, now_utc, fallback_raw_yearly)

    def update_ch_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        factor: float,
        raw_yearly: Optional[float] = None,
    ) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Track CH gas totals with exact Beijing 00:00 daily/monthly/yearly resets."""
        ledger, today_out, yest_out, mon_out, cal_yest = self.step_ledger(
            self.ch_ledger,
            self.db.save_gas_ledger,
            now_utc,
            raw_today,
            raw_yesterday,
            raw_monthly,
            reset_drop_threshold=0.5,
            bootstrap_fn=lambda: self.bootstrap_ch_ledger_from_telemetry(factor),
            raw_yearly=raw_yearly,
        )
        self.ch_ledger = ledger
        return today_out, yest_out, mon_out, cal_yest

    def update_dhw_ledger(
        self,
        now_utc: datetime,
        raw_today: Optional[float],
        raw_yesterday: Optional[float],
        raw_monthly: Optional[float],
        raw_yearly: Optional[float] = None,
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        """Track DHW gas totals with exact Beijing 00:00 daily/monthly/yearly resets."""
        ledger, today_out, yest_out, mon_out, _ = self.step_ledger(
            self.dhw_ledger,
            self.db.save_dhw_gas_ledger,
            now_utc,
            raw_today,
            raw_yesterday,
            raw_monthly,
            reset_drop_threshold=0.2,
            bootstrap_fn=None,
            raw_yearly=raw_yearly,
        )
        self.dhw_ledger = ledger
        return today_out, yest_out, mon_out
