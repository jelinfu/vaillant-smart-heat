import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Battery,
  CalendarClock,
  Car,
  Droplets,
  Flame,
  Gauge,
  Minus,
  Plus,
  RotateCcw,
  ShieldCheck,
  Thermometer,
  TrendingDown,
  TrendingUp,
  Wind,
} from 'lucide-react';
import { WeatherWeekCard } from '../components/WeatherWeekCard';
import type { ControlSnapshot } from '../types';

interface DashboardProps {
  snapshot: ControlSnapshot;
  onQuickOverride: (target: number) => Promise<void>;
  onClearOverride: () => Promise<void>;
  onControlDHW: (body: { operation_mode?: 'on' | 'off'; temperature?: number }) => Promise<void>;
  onComingHome?: () => Promise<void>;
  onCancelBoost?: () => Promise<void>;
  busy: boolean;
}

const DRIVER_LABELS: Record<string, string> = {
  flow_temp: 'Mode A · 出水温度直控',
  heating_curve: 'Mode B · 动态补偿曲线',
  setpoint_offset: 'Mode C · 虚拟室温偏置',
};

const GUARD_LABELS: Record<string, { text: string; tone: string }> = {
  idle: { text: '待机中', tone: 'bg-slate-800 text-slate-300 border-slate-700' },
  burning: { text: '稳态燃烧中', tone: 'bg-amber-500/15 text-amber-300 border-amber-500/30' },
  deadband_hold: { text: '死区保温待机', tone: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' },
};

export const Dashboard: React.FC<DashboardProps> = ({
  snapshot,
  onQuickOverride,
  onClearOverride,
  onControlDHW,
  onComingHome,
  onCancelBoost,
  busy,
}) => {
  const { boiler, controller, guard, rooms } = snapshot;
  const billing = snapshot.gas_billing_summary;
  const commute = snapshot.commute_status;
  const guardBadge = GUARD_LABELS[guard.state] ?? GUARD_LABELS.idle;
  const slopeSign = snapshot.indoor_slope_c_per_h >= 0 ? '+' : '';
  const weightedDisplay =
    snapshot.weighted_temp !== null && snapshot.weighted_temp !== undefined
      ? snapshot.weighted_temp.toFixed(1)
      : '--';
  const isActiveFlow = snapshot.control_mode === 'active' && controller.active_driver_mode === 'flow_temp';
  const isStandbyHold = isActiveFlow && guard.state === 'deadband_hold';
  const dispatchedValue =
    snapshot.last_applied_output ?? boiler.flow_setpoint ?? controller.recommended_command_value;

  const [pendingTarget, setPendingTarget] = useState<number | null>(null);
  const [pendingDhwTemp, setPendingDhwTemp] = useState<number | null>(null);
  const [syncingDhwTemp, setSyncingDhwTemp] = useState<number | null>(null);
  const [syncingDhwMode, setSyncingDhwMode] = useState<'on' | 'off' | null>(null);
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dhwTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dhwTempSyncTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dhwModeSyncTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current);
      }
      if (dhwTimerRef.current !== null) {
        clearTimeout(dhwTimerRef.current);
      }
      if (dhwTempSyncTimerRef.current !== null) {
        clearTimeout(dhwTempSyncTimerRef.current);
      }
      if (dhwModeSyncTimerRef.current !== null) {
        clearTimeout(dhwModeSyncTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (
      syncingDhwTemp !== null &&
      boiler.dhw_setpoint != null &&
      Math.abs(boiler.dhw_setpoint - syncingDhwTemp) < 0.05
    ) {
      setSyncingDhwTemp(null);
      if (dhwTempSyncTimerRef.current !== null) {
        clearTimeout(dhwTempSyncTimerRef.current);
        dhwTempSyncTimerRef.current = null;
      }
    }
  }, [boiler.dhw_setpoint, syncingDhwTemp]);

  useEffect(() => {
    if (syncingDhwMode !== null && boiler.dhw_mode === syncingDhwMode) {
      setSyncingDhwMode(null);
      if (dhwModeSyncTimerRef.current !== null) {
        clearTimeout(dhwModeSyncTimerRef.current);
        dhwModeSyncTimerRef.current = null;
      }
    }
  }, [boiler.dhw_mode, syncingDhwMode]);

  const displayedTarget = pendingTarget ?? snapshot.target_temp;

  const formatOverrideExpiry = (expiresAt?: string | null): string | null => {
    if (!expiresAt) return null;
    const d = new Date(expiresAt);
    if (Number.isNaN(d.getTime())) return null;
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  };
  const overrideUntil = formatOverrideExpiry(snapshot.manual_override.expires_at);

  const nudgeTarget = (delta: number) => {
    const base = pendingTarget ?? snapshot.target_temp;
    const next = Math.min(28.0, Math.max(12.0, Number((base + delta).toFixed(1))));
    if (next === base && pendingTarget === null) return;
    setPendingTarget(next);
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
    }
    debounceTimerRef.current = setTimeout(async () => {
      debounceTimerRef.current = null;
      try {
        await onQuickOverride(next);
      } finally {
        setPendingTarget(null);
      }
    }, 350);
  };

  const handleClear = async () => {
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    setPendingTarget(null);
    await onClearOverride();
  };

  const dhwMin = boiler.dhw_min_temp ?? 35;
  const dhwMax = boiler.dhw_max_temp ?? 65;
  const displayedDhwTemp = pendingDhwTemp ?? syncingDhwTemp ?? boiler.dhw_setpoint ?? 42;
  const dhwIsOn = (syncingDhwMode ?? boiler.dhw_mode ?? 'on') === 'on';
  const dhwSyncing = pendingDhwTemp !== null || syncingDhwTemp !== null || syncingDhwMode !== null;

  const nudgeDhwTemp = (delta: number) => {
    const base = pendingDhwTemp ?? syncingDhwTemp ?? boiler.dhw_setpoint ?? 42;
    const next = Math.min(dhwMax, Math.max(dhwMin, Number((Math.round((base + delta) * 2) / 2).toFixed(1))));
    if (next === base && pendingDhwTemp === null) return;
    setPendingDhwTemp(next);
    if (dhwTimerRef.current !== null) {
      clearTimeout(dhwTimerRef.current);
    }
    dhwTimerRef.current = setTimeout(async () => {
      dhwTimerRef.current = null;
      setSyncingDhwTemp(next);
      setPendingDhwTemp(null);
      if (dhwTempSyncTimerRef.current !== null) {
        clearTimeout(dhwTempSyncTimerRef.current);
      }
      dhwTempSyncTimerRef.current = setTimeout(() => {
        dhwTempSyncTimerRef.current = null;
        setSyncingDhwTemp(null);
      }, 15000);
      await onControlDHW({ temperature: next });
    }, 350);
  };

  const toggleDhwMode = async () => {
    const nextMode: 'on' | 'off' = dhwIsOn ? 'off' : 'on';
    setSyncingDhwMode(nextMode);
    if (dhwModeSyncTimerRef.current !== null) {
      clearTimeout(dhwModeSyncTimerRef.current);
    }
    dhwModeSyncTimerRef.current = setTimeout(() => {
      dhwModeSyncTimerRef.current = null;
      setSyncingDhwMode(null);
    }, 15000);
    await onControlDHW({ operation_mode: nextMode });
  };

  const allFaults = [...(boiler.boiler_faults ?? []), ...(boiler.gateway_faults ?? [])];

  return (
    <div className="space-y-5">
      {/* Boiler & Gateway Fault Banners */}
      {allFaults.length > 0 && (
        <div className="flex items-start gap-3 rounded-2xl border border-rose-500/50 bg-rose-500/15 p-4 text-rose-200">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-300">威能锅炉 / 网关故障代码报警</div>
            <p className="mt-0.5 text-rose-200/90">
              检测到异常故障码：<span className="font-mono font-semibold">{allFaults.join('、')}</span>，请及时排查面板或网关。
            </p>
          </div>
        </div>
      )}

      {boiler.ebus_ok === false && (
        <div className="flex items-start gap-3 rounded-2xl border border-rose-500/50 bg-rose-500/15 p-4 text-rose-200">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-300">eBUS 总线通信断开</div>
            <p className="mt-0.5 text-rose-200/90">
              威能网关当前无法与锅炉本体通信，系统下发的水温指令可能无法生效，请检查总线或电源。
            </p>
          </div>
        </div>
      )}

      {/* Boiler Need Refill Banner */}
      {boiler.need_refill_water && (
        <div className="flex items-start gap-3 rounded-2xl border border-rose-500/40 bg-rose-500/10 p-4 text-rose-200">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-300">锅炉缺水 / 水压偏低预警</div>
            <p className="mt-0.5 text-rose-200/90">
              检测到威能锅炉需要补水{boiler.pressure_bar != null ? `（当前水压 ${boiler.pressure_bar.toFixed(2)} bar）` : ''}，请及时检查补水阀。
            </p>
          </div>
        </div>
      )}

      {/* TRV Choking Diagnostic Banner */}
      {guard.trv_choking_alert && (
        <div className="flex items-start gap-3 rounded-2xl border border-rose-500/40 bg-rose-500/10 p-4 text-rose-200">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-300">暖气片水路/机械温控阀异常预警</div>
            <p className="mt-0.5 text-rose-200/90">{guard.trv_alert_message}</p>
          </div>
        </div>
      )}

      {/* Sensor Offline Curve Simulation Banner */}
      {snapshot.sensor_fallback_active && (
        <div className="flex items-start gap-3 rounded-2xl border border-indigo-500/40 bg-indigo-500/10 p-4 text-indigo-200">
          <Activity className="mt-0.5 h-5 w-5 shrink-0 text-indigo-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-indigo-300">传感器掉线 · 曲线自动模拟室温保护中</div>
            <p className="mt-0.5 text-indigo-200/90">{snapshot.sensor_fallback_message}</p>
          </div>
        </div>
      )}

      {/* Gateway Cloud Offline Banner */}
      {boiler.gateway_offline && (
        <div className="flex items-start gap-3 rounded-2xl border border-rose-500/40 bg-rose-500/10 p-4 text-rose-200">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-300">威能云端连接已断开 · 已暂缓下发</div>
            <p className="mt-0.5 text-rose-200/90">
              检测到威能云端连接离线或主控实体不可用，系统已自动暂停水温下发并隔离该时段数据，重连后将自动恢复同步。
            </p>
          </div>
        </div>
      )}

      {/* Apple Calendar Link Expiry / Sync Warning */}
      {commute?.enabled && commute.calendar_warning && (
        <div className="flex items-start gap-3 rounded-2xl border border-amber-500/40 bg-amber-500/10 p-4 text-amber-200">
          <CalendarClock className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-amber-300">排班日历订阅提醒</div>
            <p className="mt-0.5 text-amber-200/90">{commute.calendar_warning}</p>
          </div>
        </div>
      )}

      {/* Hero Row */}
      <div className="fold-split-grid grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-12">
        {/* Left: Indoor Weighted Temp & Quick Controls */}
        <div className="relative flex flex-col justify-between overflow-hidden rounded-3xl border border-slate-800 bg-gradient-to-br from-slate-900 via-slate-900 to-amber-950/30 p-4 sm:p-6 lg:col-span-7">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-800/90 px-3 py-1 text-xs font-medium text-slate-300">
                <Activity className="h-3.5 w-3.5 text-amber-400" />
                当前排程：{snapshot.active_schedule_name}
              </span>
              {snapshot.schedule_phase === 'preheat' && (
                <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-300">
                  智能预升温
                </span>
              )}
              {snapshot.schedule_phase === 'ramp_down' && (
                <span className="rounded-full border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-xs font-medium text-sky-300">
                  平滑降温中
                </span>
              )}
              {snapshot.schedule_phase === 'early_coast' && (
                <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-xs font-medium text-emerald-300">
                  余热滑行中
                </span>
              )}
            </div>
            <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${guardBadge.tone}`}>
              <ShieldCheck className="h-3.5 w-3.5" />
              {guardBadge.text}
            </span>
          </div>

          {snapshot.schedule_phase_detail && (
            <div className="mt-3 rounded-xl border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs text-amber-200/90">
              {snapshot.schedule_phase_detail}
            </div>
          )}

          {commute?.enabled && (
            <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/90 bg-slate-950/60 px-3 py-2 text-xs">
              <div className="flex items-center gap-2 text-slate-300">
                <CalendarClock className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                <span>{commute.detail}</span>
              </div>
              {commute.state === 'eco_active' && onComingHome && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={onComingHome}
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-medium text-amber-300 transition hover:bg-amber-500/25 disabled:opacity-50"
                >
                  <Car className="h-3.5 w-3.5" /> 准备回家
                </button>
              )}
              {(commute.arrival_boost_active || commute.coming_home_active) && onCancelBoost && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={onCancelBoost}
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition hover:border-rose-500/40 hover:text-rose-200 disabled:opacity-50"
                >
                  取消速暖
                </button>
              )}
            </div>
          )}

          <div className="mt-5 flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between md:flex-col md:items-stretch xl:flex-row xl:items-end xl:justify-between">
            <div>
              <div className="text-xs uppercase tracking-wider text-slate-400">全屋加权真实室温</div>
              <div className="mt-1 flex items-baseline gap-2">
                <span className="text-5xl font-bold tracking-tight text-white sm:text-6xl">{weightedDisplay}</span>
                <span className="text-2xl font-medium text-slate-400">°C</span>
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-slate-300 sm:gap-3">
                <span className="inline-flex items-center gap-1 rounded-lg bg-slate-800/70 px-2.5 py-1">
                  {snapshot.indoor_slope_c_per_h >= 0 ? (
                    <TrendingUp className="h-3.5 w-3.5 text-amber-400" />
                  ) : (
                    <TrendingDown className="h-3.5 w-3.5 text-sky-400" />
                  )}
                  趋势 {slopeSign}
                  {snapshot.indoor_slope_c_per_h.toFixed(2)} °C/h
                </span>
                <span className="rounded-lg bg-slate-800/70 px-2.5 py-1">
                  30分钟预测：<strong className="text-amber-300">{controller.trend_prediction_30m.toFixed(1)}°C</strong>
                </span>
                <span className="rounded-lg bg-slate-800/70 px-2.5 py-1">
                  室外 {snapshot.outdoor_temp !== null && snapshot.outdoor_temp !== undefined ? `${snapshot.outdoor_temp.toFixed(1)}°C` : '--'}
                  {snapshot.forecast_temp_2h !== null && snapshot.forecast_temp_2h !== undefined
                    ? ` · 2h后 ${snapshot.forecast_temp_2h.toFixed(1)}°C`
                    : ''}
                </span>
              </div>
            </div>

            {/* Target Temperature Stepper */}
            <div className="rounded-2xl border border-slate-800 bg-slate-950/70 p-3.5 sm:p-4">
              <div className="text-center text-xs text-slate-400">目标室温设定</div>
              {pendingTarget !== null ? (
                <div className="mt-0.5 text-center text-[11px] text-amber-300/90">松手后自动生效...</div>
              ) : snapshot.manual_override.active && overrideUntil ? (
                <div className="mt-0.5 text-center text-[11px] text-amber-300/80">临时调温 · 至 {overrideUntil}</div>
              ) : null}
              <div className="mt-2 flex items-center justify-between gap-3 sm:justify-center">
                <button
                  disabled={busy || displayedTarget <= 12.0}
                  onClick={() => nudgeTarget(-0.1)}
                  className="flex h-11 w-11 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 transition hover:border-amber-500/50 hover:text-white active:scale-95 disabled:opacity-50"
                  title="降温 0.1°C"
                >
                  <Minus className="h-4 w-4" />
                </button>
                <div className="min-w-[4.5rem] text-center">
                  <span className="text-2xl font-bold text-amber-400">{displayedTarget.toFixed(1)}</span>
                  <span className="ml-0.5 text-sm text-slate-400">°C</span>
                </div>
                <button
                  disabled={busy || displayedTarget >= 28.0}
                  onClick={() => nudgeTarget(0.1)}
                  className="flex h-11 w-11 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 transition hover:border-amber-500/50 hover:text-white active:scale-95 disabled:opacity-50"
                  title="升温 0.1°C"
                >
                  <Plus className="h-4 w-4" />
                </button>
              </div>
              {snapshot.manual_override.active && (
                <button
                  disabled={busy}
                  onClick={handleClear}
                  className="mt-2.5 flex min-h-[36px] w-full items-center justify-center gap-1 rounded-lg bg-amber-500/15 px-2 py-1 text-xs text-amber-300 transition hover:bg-amber-500/25"
                >
                  <RotateCcw className="h-3 w-3" /> 恢复自动排程
                </button>
              )}
            </div>
          </div>
          </div>

          <div className="mt-5 rounded-xl border border-slate-800/80 bg-slate-950/50 px-3.5 py-2.5 text-xs text-slate-300">
            <span className="font-medium text-slate-400">保护状态说明：</span>
            {guard.reason}
          </div>
        </div>

        {/* Right: Vaillant Boiler & Dual-Loop Breakdown */}
        <div className="flex flex-col justify-between rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-6 lg:col-span-5">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <div
                  className={`flex h-9 w-9 items-center justify-center rounded-xl ${
                    boiler.dhw_active
                      ? 'bg-sky-500/20 text-sky-400'
                      : boiler.burning
                      ? 'bg-amber-500/20 text-amber-400'
                      : 'bg-slate-800 text-slate-400'
                  }`}
                >
                  <Flame className="h-5 w-5" />
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-white">威能锅炉实况</h3>
                  <p className="text-xs text-slate-400">
                    {DRIVER_LABELS[controller.active_driver_mode] ?? controller.active_driver_mode}
                  </p>
                </div>
              </div>
              <span
                className={`rounded-full px-2.5 py-1 text-xs font-medium ${
                  boiler.gateway_offline
                    ? 'bg-rose-500/20 text-rose-300'
                    : boiler.dhw_active
                    ? 'bg-sky-500/20 text-sky-300'
                    : boiler.burning
                    ? 'bg-amber-500/20 text-amber-300'
                    : boiler.burn_status_text
                    ? boiler.s08_lockout
                      ? 'bg-indigo-500/20 text-indigo-300'
                      : 'bg-slate-800 text-slate-300'
                    : 'bg-slate-800 text-slate-400'
                }`}
              >
                {boiler.gateway_offline
                  ? '云端断线 · 实体离线'
                  : boiler.dhw_active
                  ? boiler.modulation_pct != null
                    ? `生活热水加热中 · 火力 ${Math.round(boiler.modulation_pct)}%`
                    : '生活热水加热中'
                  : boiler.burning
                  ? boiler.modulation_pct != null
                    ? `采暖燃烧中 · 火力 ${Math.round(boiler.modulation_pct)}%`
                    : '采暖燃烧中'
                  : boiler.burn_status_text || '熄火待机'}
              </span>
            </div>

            <div className="mt-4 grid grid-cols-3 gap-2 sm:gap-2.5">
              <div className="rounded-2xl bg-slate-950/70 p-2.5 sm:p-3">
                <div className="text-[11px] text-slate-400">实时出水</div>
                <div className="mt-1 text-base font-semibold text-white sm:text-lg">
                  {boiler.flow_temp !== null && boiler.flow_temp !== undefined ? `${boiler.flow_temp.toFixed(1)}°C` : '--'}
                </div>
              </div>
              <div className="rounded-2xl bg-slate-950/70 p-2.5 sm:p-3">
                <div className="text-[11px] text-slate-400">实时回水</div>
                <div className="mt-1 text-base font-semibold text-white sm:text-lg">
                  {boiler.return_temp !== null && boiler.return_temp !== undefined ? `${boiler.return_temp.toFixed(1)}°C` : '--'}
                </div>
              </div>
              <div className="rounded-2xl bg-slate-950/70 p-2.5 sm:p-3">
                <div className="text-[11px] text-slate-400">系统水压</div>
                <div className="mt-1 text-base font-semibold text-white sm:text-lg">
                  {boiler.pressure_bar !== null && boiler.pressure_bar !== undefined ? `${boiler.pressure_bar.toFixed(2)} bar` : '--'}
                </div>
              </div>
            </div>

            {(boiler.gas_today_kwh != null || boiler.gas_yesterday_kwh != null || boiler.gas_monthly_kwh != null) && (
              <div className="mt-2 grid grid-cols-3 gap-2 sm:mt-2.5 sm:gap-2.5">
                <div className="rounded-2xl bg-slate-950/70 px-2.5 py-2 sm:px-3 sm:py-2.5">
                  <div className="text-[11px] text-slate-400" title="按北京时间每日 00:00 自动清零">
                    今日采暖 · 0点起
                  </div>
                  <div className="mt-0.5 text-sm font-semibold text-amber-300">
                    {boiler.gas_today_kwh != null ? `${(boiler.gas_today_kwh / 10).toFixed(2)} m³` : '--'}
                  </div>
                  {boiler.gas_today_kwh != null && (
                    <div className="text-[10px] text-slate-500">
                      {billing?.today_ch_cost_yuan != null ? `≈ ¥${billing.today_ch_cost_yuan.toFixed(2)} · ` : ''}
                      {boiler.gas_today_kwh.toFixed(1)} kWh
                      {(boiler.gas_calibration_factor ?? 1) !== 1
                        ? ` · ×${boiler.gas_calibration_factor}`
                        : ' · 未校准'}
                    </div>
                  )}
                </div>
                <div className="rounded-2xl bg-slate-950/70 px-2.5 py-2 sm:px-3 sm:py-2.5">
                  <div className="text-[11px] text-slate-400">昨日采暖</div>
                  <div className="mt-0.5 text-sm font-semibold text-slate-200">
                    {boiler.gas_yesterday_kwh != null ? `${(boiler.gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
                  </div>
                  {boiler.gas_yesterday_kwh != null && (
                    <div className="text-[10px] text-slate-500">
                      {billing?.yesterday_ch_cost_yuan != null ? `≈ ¥${billing.yesterday_ch_cost_yuan.toFixed(2)} · ` : ''}
                      {boiler.gas_yesterday_kwh.toFixed(1)} kWh
                    </div>
                  )}
                </div>
                <div className="rounded-2xl bg-slate-950/70 px-2.5 py-2 sm:px-3 sm:py-2.5">
                  <div className="text-[11px] text-slate-400">本月累计</div>
                  <div className="mt-0.5 text-sm font-semibold text-slate-200">
                    {boiler.gas_monthly_kwh != null ? `${(boiler.gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
                  </div>
                  {boiler.gas_monthly_kwh != null && (
                    <div className="text-[10px] text-slate-500">
                      {billing?.month_ch_cost_yuan != null ? `≈ ¥${billing.month_ch_cost_yuan.toFixed(0)} · ` : ''}
                      {boiler.gas_monthly_kwh.toFixed(0)} kWh
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* Gateway Hardware Diagnostics Strip */}
            {(boiler.pump_running != null ||
              boiler.fan_running != null ||
              boiler.ebus_ok != null ||
              boiler.wifi_rssi != null ||
              boiler.cloud_connected != null) && (
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px]">
                {boiler.cloud_connected != null && (
                  <span
                    title={boiler.cloud_last_update ? `最近更新：${boiler.cloud_last_update}` : undefined}
                    className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                      boiler.cloud_connected
                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                        : 'border-rose-500/40 bg-rose-500/15 text-rose-300 font-semibold'
                    }`}
                  >
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        boiler.cloud_connected ? 'bg-emerald-400' : 'bg-rose-400'
                      }`}
                    />
                    {boiler.cloud_connected ? '云端在线' : '云端断线'}
                    {boiler.cloud_reconnect_count != null && boiler.cloud_reconnect_count > 0
                      ? ` · 重连 ${boiler.cloud_reconnect_count}次`
                      : ''}
                  </span>
                )}
                {boiler.pump_running != null && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                      boiler.pump_running
                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                        : 'border-slate-800 bg-slate-950/60 text-slate-400'
                    }`}
                  >
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        boiler.pump_running ? 'bg-emerald-400' : 'bg-slate-600'
                      }`}
                    />
                    水泵 {boiler.pump_running ? '运行' : '停止'}
                  </span>
                )}
                {boiler.fan_running != null && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                      boiler.fan_running
                        ? 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                        : 'border-slate-800 bg-slate-950/60 text-slate-400'
                    }`}
                  >
                    风机{' '}
                    {boiler.fan_running
                      ? boiler.fan_speed != null && boiler.fan_speed > 0
                        ? `${boiler.fan_speed}rpm`
                        : '运行'
                      : '停止'}
                  </span>
                )}
                {boiler.ebus_ok != null && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                      boiler.ebus_ok
                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                        : 'border-rose-500/40 bg-rose-500/15 text-rose-300 font-semibold'
                    }`}
                  >
                    eBUS {boiler.ebus_ok ? '正常' : '断联'}
                  </span>
                )}
                {boiler.wifi_rssi != null && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                      boiler.wifi_rssi >= -75
                        ? 'border-slate-800 bg-slate-950/60 text-slate-300'
                        : 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                    }`}
                  >
                    Wi-Fi {boiler.wifi_rssi}dBm
                  </span>
                )}
                <span
                  className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                    allFaults.length > 0
                      ? 'border-rose-500/40 bg-rose-500/15 text-rose-300 font-semibold'
                      : 'border-slate-800 bg-slate-950/60 text-emerald-300/90'
                  }`}
                >
                  {allFaults.length > 0 ? `故障 ${allFaults.join(',')}` : '无故障'}
                </span>
              </div>
            )}

            {/* Quick DHW Water Heater Control Strip */}
            {boiler.water_heater_entity && (
              <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs">
                <div className="flex items-center gap-2">
                  <Droplets className={`h-4 w-4 ${dhwIsOn ? 'text-sky-400' : 'text-slate-500'}`} />
                  <span className="font-medium text-slate-200">生活热水</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={toggleDhwMode}
                    className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition disabled:opacity-50 ${
                      dhwIsOn
                        ? 'border-sky-500/40 bg-sky-500/15 text-sky-300 hover:bg-sky-500/25'
                        : 'border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {dhwIsOn ? '已开启' : '已关闭'}
                  </button>
                  {dhwSyncing && (
                    <span className="animate-pulse text-[11px] text-sky-300/80">同步中…</span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={busy || displayedDhwTemp <= dhwMin}
                    onClick={() => nudgeDhwTemp(-0.5)}
                    className="flex h-9 w-9 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 transition hover:border-sky-500/50 hover:text-white active:scale-95 disabled:opacity-40"
                    title="生活热水降温 0.5°C"
                  >
                    <Minus className="h-3.5 w-3.5" />
                  </button>
                  <div className="min-w-[3.4rem] text-center font-semibold text-sky-300">
                    {displayedDhwTemp.toFixed(1)}°C
                  </div>
                  <button
                    type="button"
                    disabled={busy || displayedDhwTemp >= dhwMax}
                    onClick={() => nudgeDhwTemp(0.5)}
                    className="flex h-9 w-9 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 transition hover:border-sky-500/50 hover:text-white active:scale-95 disabled:opacity-40"
                    title="生活热水升温 0.5°C"
                  >
                    <Plus className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Controller Formula Breakdown */}
          <div className="mt-4 rounded-2xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs">
            <div className="flex items-center justify-between text-slate-300">
              <span className="flex items-center gap-1.5 font-medium">
                <Gauge className="h-3.5 w-3.5 text-amber-400" />
                {snapshot.control_mode === 'active'
                  ? isActiveFlow
                    ? '当前下发水温'
                    : '当前下发输出'
                  : '双闭环算法建议输出'}
              </span>
              <span className={`text-sm font-bold ${isStandbyHold ? 'text-sky-300' : 'text-amber-300'}`}>
                {snapshot.control_mode === 'active'
                  ? `${dispatchedValue} ${isStandbyHold ? '°C 待机滑行' : controller.recommended_command_unit}`
                  : `${controller.recommended_command_value} ${controller.recommended_command_unit}`}
              </span>
            </div>
            <div className="mt-2.5 grid grid-cols-4 gap-1.5 text-center">
              <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
                <div className="text-[10px] text-slate-500">前馈补偿</div>
                <div className="font-mono text-slate-200">{controller.feedforward_flow_temp}°</div>
              </div>
              <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
                <div className="text-[10px] text-slate-500">比例 P</div>
                <div className="font-mono text-slate-200">{controller.p_term >= 0 ? `+${controller.p_term}` : controller.p_term}</div>
              </div>
              <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
                <div className="text-[10px] text-slate-500">积分 I</div>
                <div className="font-mono text-slate-200">{controller.i_term >= 0 ? `+${controller.i_term}` : controller.i_term}</div>
              </div>
              <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
                <div className="text-[10px] text-slate-500">斜率阻尼 D</div>
                <div className="font-mono text-sky-300">
                  {controller.d_term < 0 ? `+${Math.abs(controller.d_term)}` : `-${controller.d_term}`}
                </div>
              </div>
            </div>
            <div className="mt-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-[11px] text-slate-400">
              <span>近1小时采暖点火：{guard.cycles_last_hour} 次</span>
              <span>
                {snapshot.control_mode === 'shadow'
                  ? '观察模式：仅计算不下发'
                  : isStandbyHold
                  ? `算法理论值：${controller.recommended_command_value}°C（待机已拦截）`
                  : `算法理论值：${controller.recommended_command_value}${
                      controller.active_driver_mode === 'flow_temp' ? '°C' : ''
                    }`}
              </span>
            </div>
          </div>
        </div>
      </div>

      {/* Full-Width 7-Day Weather & Gas Forecast */}
      <WeatherWeekCard />

      {/* Multi-Room Xiaomi/Aqara Sensor Grid */}
      <div>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
              <Thermometer className="h-4 w-4 text-amber-400" />
              各房间温湿度与加权贡献（小米 / Aqara）
            </h3>
            {(snapshot.schedule_phase === 'ramp_down' || snapshot.schedule_phase === 'preheat') && (
              <span
                className="rounded-full border border-sky-500/30 bg-sky-500/15 px-2.5 py-0.5 text-[11px] font-medium text-sky-300"
                title="正随温控斜坡从上一时段权重平滑过渡至当前时段设定比例"
              >
                权重平滑过渡中
              </span>
            )}
          </div>
          <span className="text-xs text-slate-400">支持开窗骤降 & 异常突变自动隔离</span>
        </div>

        {rooms.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-slate-800 p-8 text-center text-sm text-slate-400">
            尚未绑定房间传感器，请前往「连接与实体向导」一键扫描绑定。
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {rooms.map((room) => {
              const pct = Math.round(room.effective_weight * 100);
              return (
                <div
                  key={room.id}
                  className={`rounded-2xl border p-4 transition ${
                    room.open_window
                      ? 'border-sky-500/50 bg-sky-950/20'
                      : room.spike_rejected
                      ? 'border-orange-500/50 bg-orange-950/20'
                      : room.simulated
                      ? 'border-indigo-500/50 bg-indigo-950/20'
                      : 'border-slate-800 bg-slate-900/80 hover:border-slate-700'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-white">{room.name}</span>
                    {room.open_window ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-sky-500/20 px-2 py-0.5 text-[11px] font-medium text-sky-300">
                        <Wind className="h-3 w-3" /> 疑开窗暂停权重
                      </span>
                    ) : room.spike_rejected ? (
                      <span className="rounded-full bg-orange-500/20 px-2 py-0.5 text-[11px] font-medium text-orange-300">
                        突变已隔离
                      </span>
                    ) : room.simulated ? (
                      <span className="rounded-full bg-indigo-500/20 px-2 py-0.5 text-[11px] font-medium text-indigo-300">
                        曲线模拟 · 权重 {pct}%
                      </span>
                    ) : (
                      <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                        {pct === 0 ? '仅参考 0%' : `权重 ${pct}%`}
                      </span>
                    )}
                  </div>

                  <div className="mt-3 flex items-baseline justify-between">
                    <div className="text-2xl font-bold text-slate-100">
                      {room.temperature !== null && room.temperature !== undefined
                        ? `${room.temperature.toFixed(1)}°C`
                        : '--'}
                    </div>
                    <div className="flex items-center gap-2 text-xs text-slate-400">
                      {room.humidity !== null && room.humidity !== undefined && (
                        <span className="flex items-center gap-1">
                          <Droplets className="h-3.5 w-3.5 text-sky-400" />
                          {room.humidity.toFixed(0)}%
                        </span>
                      )}
                      {room.battery_pct !== null && room.battery_pct !== undefined && (
                        <span
                          className={`flex items-center gap-0.5 ${
                            room.battery_pct <= 20 ? 'text-rose-400 font-semibold' : 'text-emerald-400/80'
                          }`}
                          title="传感器电量"
                        >
                          <Battery className="h-3.5 w-3.5" />
                          {Math.round(room.battery_pct)}%
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                    <div
                      className={`h-full rounded-full transition-all ${
                        room.open_window ? 'bg-sky-500' : 'bg-amber-500'
                      }`}
                      style={{ width: `${Math.min(100, Math.max(4, pct))}%` }}
                    />
                  </div>
                  <div
                    className="mt-1.5 flex items-center justify-between text-[11px] text-slate-400"
                    title={room.temp_entity}
                  >
                    <span>
                      {room.stale
                        ? '传感器离线'
                        : room.open_window
                        ? '疑开窗 · 暂不计入权重'
                        : room.spike_rejected
                        ? '异常跳变 · 已隔离'
                        : room.simulated
                        ? '离线曲线模拟中'
                        : pct === 0
                        ? '仅作面板参考 · 不参与控温'
                        : '在线 · 参与加权控温'}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
