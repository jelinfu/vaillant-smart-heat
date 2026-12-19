"""Tiered gas RMB billing calculator with manual meter/bill anchor calibration."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from .models import BoilerStatus, GasBillingConfig, GasBillingSummary


def _boiler_yearly_total_m3(boiler: BoilerStatus) -> float:
    return round(((boiler.gas_yearly_kwh or 0.0) + (boiler.dhw_gas_yearly_kwh or 0.0)) / 10.0, 3)


def _boiler_monthly_total_m3(boiler: BoilerStatus) -> float:
    return round(((boiler.gas_monthly_kwh or 0.0) + (boiler.dhw_gas_monthly_kwh or 0.0)) / 10.0, 3)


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
            updated.cycle_anchor_boiler_yearly_m3 = yearly_m3
            updated.cycle_anchor_year = now_bj.year
            updated.cycle_anchor_updated_at = now_bj.isoformat()
    else:
        updated.cycle_anchor_boiler_yearly_m3 = 0.0
        updated.cycle_anchor_year = None
        updated.cycle_anchor_updated_at = None

    if updated.month_total_manual_m3 is not None:
        if (
            updated.month_total_manual_m3 != prev_cfg.month_total_manual_m3
            or prev_cfg.month_anchor_ym != ym
        ):
            updated.month_anchor_boiler_monthly_m3 = monthly_m3
            updated.month_anchor_ym = ym
    else:
        updated.month_anchor_boiler_monthly_m3 = 0.0

    if updated.month_bill_manual_yuan is not None:
        if (
            updated.month_bill_manual_yuan != prev_cfg.month_bill_manual_yuan
            or prev_cfg.month_anchor_ym != ym
        ):
            updated.month_bill_anchor_boiler_monthly_m3 = monthly_m3
            updated.month_anchor_ym = ym
    else:
        updated.month_bill_anchor_boiler_monthly_m3 = 0.0

    if updated.month_total_manual_m3 is None and updated.month_bill_manual_yuan is None:
        updated.month_anchor_ym = None

    return updated


def _resolve_tier_and_price(cycle_used_m3: float, cfg: GasBillingConfig) -> tuple:
    t1 = max(10.0, float(cfg.tier1_limit_m3))
    t2 = max(t1 + 10.0, float(cfg.tier2_limit_m3))
    if cycle_used_m3 <= t1:
        return 1, float(cfg.tier1_price), round(t1 - cycle_used_m3, 1)
    if cycle_used_m3 <= t2:
        return 2, float(cfg.tier2_price), round(t2 - cycle_used_m3, 1)
    return 3, float(cfg.tier3_price), None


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
    """Compute active gas tier, RMB unit price, and CH/total RMB costs."""
    ym = now_bj.strftime("%Y-%m")
    yearly_m3 = _boiler_yearly_total_m3(boiler)
    monthly_m3 = _boiler_monthly_total_m3(boiler)

    manual_calibrated = False
    if cfg.cycle_used_manual_m3 is not None and _resolve_cycle_anchor_year(cfg, now_bj.year) == now_bj.year:
        delta_cycle = max(0.0, yearly_m3 - float(cfg.cycle_anchor_boiler_yearly_m3 or 0.0))
        cycle_used_m3 = round(float(cfg.cycle_used_manual_m3) + delta_cycle, 2)
        manual_calibrated = True
    else:
        cycle_used_m3 = round(yearly_m3, 2)

    active_tier, price, next_rem = _resolve_tier_and_price(cycle_used_m3, cfg)

    ch_today_m3 = (boiler.gas_today_kwh / 10.0) if boiler.gas_today_kwh is not None else None
    ch_yest_m3 = (boiler.gas_yesterday_kwh / 10.0) if boiler.gas_yesterday_kwh is not None else None
    ch_month_m3 = (boiler.gas_monthly_kwh / 10.0) if boiler.gas_monthly_kwh is not None else None

    dhw_today_m3 = (boiler.dhw_gas_today_kwh / 10.0) if boiler.dhw_gas_today_kwh is not None else 0.0
    dhw_yest_m3 = (boiler.dhw_gas_yesterday_kwh / 10.0) if boiler.dhw_gas_yesterday_kwh is not None else 0.0

    today_total_m3: Optional[float] = (
        round((ch_today_m3 or 0.0) + dhw_today_m3, 2)
        if (boiler.gas_today_kwh is not None or boiler.dhw_gas_today_kwh is not None)
        else None
    )
    yest_total_m3: Optional[float] = (
        round((ch_yest_m3 or 0.0) + dhw_yest_m3, 2)
        if (boiler.gas_yesterday_kwh is not None or boiler.dhw_gas_yesterday_kwh is not None)
        else None
    )

    same_month = cfg.month_anchor_ym == ym
    if cfg.month_total_manual_m3 is not None and same_month:
        delta_m = max(0.0, monthly_m3 - float(cfg.month_anchor_boiler_monthly_m3 or 0.0))
        month_total_m3: Optional[float] = round(float(cfg.month_total_manual_m3) + delta_m, 2)
        manual_calibrated = True
    elif boiler.gas_monthly_kwh is not None or boiler.dhw_gas_monthly_kwh is not None:
        month_total_m3 = round(monthly_m3, 2)
    else:
        month_total_m3 = None

    if cfg.month_bill_manual_yuan is not None and same_month:
        delta_bill_m3 = max(0.0, monthly_m3 - float(cfg.month_bill_anchor_boiler_monthly_m3 or 0.0))
        month_total_cost_yuan: Optional[float] = round(float(cfg.month_bill_manual_yuan) + delta_bill_m3 * price, 2)
        manual_calibrated = True
    elif month_total_m3 is not None:
        month_total_cost_yuan = round(month_total_m3 * price, 2)
    else:
        month_total_cost_yuan = None

    return GasBillingSummary(
        active_tier=active_tier,
        active_price_per_m3=round(price, 3),
        next_tier_remaining_m3=next_rem,
        cycle_used_m3=cycle_used_m3,
        today_ch_cost_yuan=round(ch_today_m3 * price, 2) if ch_today_m3 is not None else None,
        yesterday_ch_cost_yuan=round(ch_yest_m3 * price, 2) if ch_yest_m3 is not None else None,
        month_ch_cost_yuan=round(ch_month_m3 * price, 2) if ch_month_m3 is not None else None,
        today_total_m3=today_total_m3,
        today_total_cost_yuan=round(today_total_m3 * price, 2) if today_total_m3 is not None else None,
        yesterday_total_cost_yuan=round(yest_total_m3 * price, 2) if yest_total_m3 is not None else None,
        month_total_m3=month_total_m3,
        month_total_cost_yuan=month_total_cost_yuan,
        manual_calibrated=manual_calibrated,
    )
