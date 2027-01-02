"""Tiered gas RMB billing calculator with manual meter/bill anchor calibration."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from .models import BoilerStatus, GasBillingConfig, GasBillingSummary
from .numerics import safe_float


def _boiler_yearly_total_m3(boiler: BoilerStatus) -> Optional[float]:
    ch_y = safe_float(boiler.gas_yearly_kwh)
    dhw_y = safe_float(boiler.dhw_gas_yearly_kwh)
    if ch_y is None and dhw_y is None:
        return None
    return ((ch_y or 0.0) + (dhw_y or 0.0)) / 10.0


def _boiler_monthly_total_m3(boiler: BoilerStatus) -> Optional[float]:
    ch_m = safe_float(boiler.gas_monthly_kwh)
    dhw_m = safe_float(boiler.dhw_gas_monthly_kwh)
    if ch_m is None and dhw_m is None:
        return None
    return ((ch_m or 0.0) + (dhw_m or 0.0)) / 10.0


def anchor_gas_billing_config(
    new_cfg: GasBillingConfig,
    prev_cfg: GasBillingConfig,
    boiler: BoilerStatus,
    now_bj: datetime,
) -> GasBillingConfig:
    """Snapshot boiler cumulative counters when user submits manual meter/bill corrections."""
    updated = new_cfg.model_copy()
    ym = now_bj.strftime("%Y-%m")
    yearly_m3 = _boiler_yearly_total_m3(boiler)
    monthly_m3 = _boiler_monthly_total_m3(boiler)

    if updated.cycle_used_manual_m3 is not None:
        if (
            updated.cycle_used_manual_m3 != prev_cfg.cycle_used_manual_m3
            or prev_cfg.cycle_anchor_year != now_bj.year
            or not prev_cfg.cycle_anchor_updated_at
        ):
            if yearly_m3 is not None:
                updated.cycle_anchor_boiler_yearly_m3 = round(yearly_m3, 3)
                updated.cycle_anchor_year = now_bj.year
                updated.cycle_anchor_updated_at = now_bj.isoformat()
            elif prev_cfg.cycle_anchor_year == now_bj.year and prev_cfg.cycle_anchor_updated_at:
                # Preserve existing valid anchor when boiler yearly telemetry is temporarily missing
                updated.cycle_anchor_boiler_yearly_m3 = prev_cfg.cycle_anchor_boiler_yearly_m3
                updated.cycle_anchor_year = prev_cfg.cycle_anchor_year
                updated.cycle_anchor_updated_at = prev_cfg.cycle_anchor_updated_at
            else:
                # Refuse to silently anchor missing yearly counter to 0.0
                updated.cycle_anchor_boiler_yearly_m3 = 0.0
                updated.cycle_anchor_year = None
                updated.cycle_anchor_updated_at = None
    else:
        updated.cycle_anchor_boiler_yearly_m3 = 0.0
        updated.cycle_anchor_year = None
        updated.cycle_anchor_updated_at = None

    month_anchor_bound = False
    if updated.month_total_manual_m3 is not None:
        if (
            updated.month_total_manual_m3 != prev_cfg.month_total_manual_m3
            or prev_cfg.month_anchor_ym != ym
        ):
            if monthly_m3 is not None:
                updated.month_anchor_boiler_monthly_m3 = round(monthly_m3, 3)
                month_anchor_bound = True
            elif prev_cfg.month_anchor_ym == ym and prev_cfg.month_total_manual_m3 is not None:
                updated.month_anchor_boiler_monthly_m3 = prev_cfg.month_anchor_boiler_monthly_m3
                month_anchor_bound = True
            else:
                updated.month_anchor_boiler_monthly_m3 = 0.0
        else:
            month_anchor_bound = True
    else:
        updated.month_anchor_boiler_monthly_m3 = 0.0

    if updated.month_bill_manual_yuan is not None:
        if (
            updated.month_bill_manual_yuan != prev_cfg.month_bill_manual_yuan
            or prev_cfg.month_anchor_ym != ym
        ):
            if monthly_m3 is not None:
                updated.month_bill_anchor_boiler_monthly_m3 = round(monthly_m3, 3)
                month_anchor_bound = True
            elif prev_cfg.month_anchor_ym == ym and prev_cfg.month_bill_manual_yuan is not None:
                updated.month_bill_anchor_boiler_monthly_m3 = prev_cfg.month_bill_anchor_boiler_monthly_m3
                month_anchor_bound = True
            else:
                updated.month_bill_anchor_boiler_monthly_m3 = 0.0
        else:
            month_anchor_bound = True
    else:
        updated.month_bill_anchor_boiler_monthly_m3 = 0.0

    updated.month_anchor_ym = ym if month_anchor_bound else None
    return updated


def _resolve_tier_and_price(cycle_used_m3: float, cfg: GasBillingConfig) -> tuple:
    t1 = max(10.0, float(safe_float(cfg.tier1_limit_m3, 400.0) or 400.0))
    t2 = max(t1 + 10.0, float(safe_float(cfg.tier2_limit_m3, 1000.0) or 1000.0))
    p1 = float(safe_float(cfg.tier1_price, 3.30) or 3.30)
    p2 = float(safe_float(cfg.tier2_price, 3.95) or 3.95)
    p3 = float(safe_float(cfg.tier3_price, 4.95) or 4.95)
    if cycle_used_m3 <= t1:
        return 1, p1, round(t1 - cycle_used_m3, 1)
    if cycle_used_m3 <= t2:
        return 2, p2, round(t2 - cycle_used_m3, 1)
    return 3, p3, None


def _resolve_cycle_anchor_year(cfg: GasBillingConfig, fallback_year: int) -> int:
    if cfg.cycle_anchor_year is not None:
        return int(cfg.cycle_anchor_year)
    if cfg.cycle_anchor_updated_at and len(cfg.cycle_anchor_updated_at) >= 4:
        try:
            return int(cfg.cycle_anchor_updated_at[:4])
        except ValueError:
            pass
    return fallback_year


def build_gas_billing_summary(
    cfg: GasBillingConfig,
    boiler: BoilerStatus,
    now_bj: datetime,
) -> GasBillingSummary:
    """Compute active gas tier, RMB unit price, and CH/total RMB costs with unrounded intermediates."""
    ym = now_bj.strftime("%Y-%m")
    yearly_m3_raw = _boiler_yearly_total_m3(boiler)
    monthly_m3_raw = _boiler_monthly_total_m3(boiler)

    manual_calibrated = False
    manual_cycle = safe_float(cfg.cycle_used_manual_m3)
    has_cycle_anchor = bool(cfg.cycle_anchor_year is not None or cfg.cycle_anchor_updated_at)
    if manual_cycle is not None and has_cycle_anchor and _resolve_cycle_anchor_year(cfg, now_bj.year) == now_bj.year:
        anchor_y = safe_float(cfg.cycle_anchor_boiler_yearly_m3, 0.0) or 0.0
        delta_cycle = max(0.0, yearly_m3_raw - anchor_y) if yearly_m3_raw is not None else 0.0
        cycle_used_m3_raw = manual_cycle + delta_cycle
        manual_calibrated = True
    else:
        cycle_used_m3_raw = yearly_m3_raw if yearly_m3_raw is not None else (manual_cycle or 0.0)

    active_tier, price, next_rem = _resolve_tier_and_price(cycle_used_m3_raw, cfg)

    ch_today_kwh = safe_float(boiler.gas_today_kwh)
    ch_yest_kwh = safe_float(boiler.gas_yesterday_kwh)
    ch_month_kwh = safe_float(boiler.gas_monthly_kwh)
    dhw_today_kwh = safe_float(boiler.dhw_gas_today_kwh)
    dhw_yest_kwh = safe_float(boiler.dhw_gas_yesterday_kwh)

    ch_today_m3 = (ch_today_kwh / 10.0) if ch_today_kwh is not None else None
    ch_yest_m3 = (ch_yest_kwh / 10.0) if ch_yest_kwh is not None else None
    ch_month_m3 = (ch_month_kwh / 10.0) if ch_month_kwh is not None else None

    dhw_today_m3 = (dhw_today_kwh / 10.0) if dhw_today_kwh is not None else 0.0
    dhw_yest_m3 = (dhw_yest_kwh / 10.0) if dhw_yest_kwh is not None else 0.0

    today_total_m3_raw: Optional[float] = (
        (ch_today_m3 or 0.0) + dhw_today_m3
        if (ch_today_kwh is not None or dhw_today_kwh is not None)
        else None
    )
    yest_total_m3_raw: Optional[float] = (
        (ch_yest_m3 or 0.0) + dhw_yest_m3
        if (ch_yest_kwh is not None or dhw_yest_kwh is not None)
        else None
    )

    same_month = cfg.month_anchor_ym == ym
    manual_month_m3 = safe_float(cfg.month_total_manual_m3)
    if manual_month_m3 is not None and same_month:
        anchor_m = safe_float(cfg.month_anchor_boiler_monthly_m3, 0.0) or 0.0
        delta_m = max(0.0, monthly_m3_raw - anchor_m) if monthly_m3_raw is not None else 0.0
        month_total_m3_raw: Optional[float] = manual_month_m3 + delta_m
        manual_calibrated = True
    elif monthly_m3_raw is not None:
        month_total_m3_raw = monthly_m3_raw
    else:
        month_total_m3_raw = None

    manual_month_bill = safe_float(cfg.month_bill_manual_yuan)
    if manual_month_bill is not None and same_month:
        anchor_bill_m = safe_float(cfg.month_bill_anchor_boiler_monthly_m3, 0.0) or 0.0
        delta_bill_m3 = max(0.0, monthly_m3_raw - anchor_bill_m) if monthly_m3_raw is not None else 0.0
        month_total_cost_yuan: Optional[float] = round(manual_month_bill + delta_bill_m3 * price, 2)
        manual_calibrated = True
    elif month_total_m3_raw is not None:
        month_total_cost_yuan = round(month_total_m3_raw * price, 2)
    else:
        month_total_cost_yuan = None

    return GasBillingSummary(
        active_tier=active_tier,
        active_price_per_m3=round(price, 3),
        next_tier_remaining_m3=next_rem,
        cycle_used_m3=round(cycle_used_m3_raw, 2),
        today_ch_cost_yuan=round(ch_today_m3 * price, 2) if ch_today_m3 is not None else None,
        yesterday_ch_cost_yuan=round(ch_yest_m3 * price, 2) if ch_yest_m3 is not None else None,
        month_ch_cost_yuan=round(ch_month_m3 * price, 2) if ch_month_m3 is not None else None,
        today_total_m3=round(today_total_m3_raw, 2) if today_total_m3_raw is not None else None,
        today_total_cost_yuan=round(today_total_m3_raw * price, 2) if today_total_m3_raw is not None else None,
        yesterday_total_cost_yuan=round(yest_total_m3_raw * price, 2) if yest_total_m3_raw is not None else None,
        month_total_m3=round(month_total_m3_raw, 2) if month_total_m3_raw is not None else None,
        month_total_cost_yuan=month_total_cost_yuan,
        manual_calibrated=manual_calibrated,
    )
