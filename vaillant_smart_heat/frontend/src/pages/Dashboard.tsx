import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Battery,
  CalendarClock,
  Car,
  Clock,
  Droplets,
  Fan,
  Minus,
  Plus,
  RotateCcw,
  ShieldCheck,
  Thermometer,
  TrendingDown,
  TrendingUp,
  Wind,
} from 'lucide-react';
import { BoilerTelemetryCard } from '../components/dashboard/BoilerTelemetryCard';
import { GlassGlintLayer, useGlassGlint } from '../components/GlassGlintLayer';
import { WeatherWeekCard } from '../components/WeatherWeekCard';
import { useBeijingClock } from '../hooks/useBeijingClock';
import type { BeijingClockValue } from '../hooks/useBeijingClock';
import { formatBeijingHM } from '../utils/time';
import type { ControlSnapshot } from '../types';

interface DashboardProps {
  snapshot: ControlSnapshot;
  clock?: BeijingClockValue;
  onQuickOverride: (target: number) => Promise<boolean | void>;
  onClearOverride: () => Promise<boolean | void>;
  onControlDHW: (body: { operation_mode?: 'on' | 'off'; temperature?: number }) => Promise<boolean | void>;
  onComingHome?: () => Promise<void>;
  onCancelBoost?: () => Promise<void>;
  onHeroClockVisibilityChange?: (visible: boolean) => void;
  busy: boolean;
}

const THERMAL_LABELS: Record<string, { text: string; tone: string }> = {
  standby_coast: { text: '零耗气待机休眠', tone: 'bg-emerald-400/16 text-[#A8E8CA] border-[#91e0bc]/36' },
  preheat_boost: { text: '智能预热快拉', tone: 'bg-amber-400/22 text-[#FFE1B3] border-[#ffce8c]/48' },
  active_burn: { text: '高穿透稳态燃烧', tone: 'bg-amber-400/18 text-[#FFD5A0] border-[#ffce8c]/42' },
  dhw_recover: { text: '洗浴切阀柔和恢复', tone: 'bg-sky-400/16 text-[#BEE4F5] border-sky-200/35' },
  open_loop_failsafe: { text: '气候补偿保底防冻', tone: 'bg-indigo-400/18 text-indigo-200 border-indigo-300/38' },
};

const FAN_BADGE_LABELS: Record<string, { text: string; cls: string }> = {
  active_assist: { text: '助吹中', cls: 'border-[#ffce8c]/38 bg-amber-400/16 text-[#FFD5A0]' },
  scavenge: { text: '余热榨取', cls: 'border-sky-200/35 bg-sky-400/15 text-[#BEE4F5]' },
  emergency_stop: { text: '急停保护', cls: 'border-rose-300/35 bg-rose-500/14 text-rose-200' },
  test: { text: '试转中', cls: 'border-[#ffce8c]/40 bg-amber-400/18 text-[#FFD5A0]' },
  idle_silent: { text: '风扇待命', cls: 'border-[#ffe8cc]/[0.14] bg-[#fff0dc]/[0.06] text-[#E6D2BA]/75' },
};

export const Dashboard: React.FC<DashboardProps> = ({
  snapshot,
  clock: clockProp,
  onQuickOverride,
  onClearOverride,
  onControlDHW,
  onComingHome,
  onCancelBoost,
  onHeroClockVisibilityChange,
  busy,
}) => {
  const { boiler, strategy, thermal, rooms } = snapshot;
  const occupancy = snapshot.occupancy_status;
  const isScheduledPreheat =
    snapshot.schedule_phase === 'preheat' ||
    occupancy?.mode === 'commute_preheat' ||
    occupancy?.mode === 'arrival_boost';
  const thermalBadge =
    thermal.state === 'active_burn' && strategy.boiler_type === 'condensing_modulating'
      ? { text: '连续低温燃烧', tone: THERMAL_LABELS.active_burn.tone }
      : thermal.state === 'preheat_boost' && !isScheduledPreheat
      ? { text: '大欠温快拉', tone: THERMAL_LABELS.preheat_boost.tone }
      : THERMAL_LABELS[thermal.state] ?? THERMAL_LABELS.standby_coast;
  const slopeSign = snapshot.indoor_slope_c_per_h >= 0 ? '+' : '';
  const weightedDisplay =
    snapshot.weighted_temp !== null && snapshot.weighted_temp !== undefined
      ? snapshot.weighted_temp.toFixed(1)
      : '--';
  const localClock = useBeijingClock(snapshot.timestamp, !clockProp);
  const clock = clockProp ?? localClock;
  const heroClockRef = useRef<HTMLDivElement | null>(null);
  const { orbRef: heroGlintRef, glintHandlers: heroGlintHandlers } = useGlassGlint();

  const [pendingTarget, setPendingTarget] = useState<number | null>(null);
  const [pendingDhwTemp, setPendingDhwTemp] = useState<number | null>(null);
  const [syncingDhwTemp, setSyncingDhwTemp] = useState<number | null>(null);
  const [syncingDhwMode, setSyncingDhwMode] = useState<'on' | 'off' | null>(null);
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dhwTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dhwTempSyncTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dhwModeSyncTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const overrideSeqRef = useRef(0);
  const dhwTempSeqRef = useRef(0);
  const dhwModeSeqRef = useRef(0);

  useEffect(() => {
    const el = heroClockRef.current;
    if (!el || !onHeroClockVisibilityChange) return;
    if (typeof IntersectionObserver === 'undefined') {
      onHeroClockVisibilityChange(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]) {
          onHeroClockVisibilityChange(entries[0].isIntersecting);
        }
      },
      { rootMargin: '-60px 0px 0px 0px', threshold: 0.1 }
    );
    observer.observe(el);
    return () => {
      observer.disconnect();
      onHeroClockVisibilityChange(false);
    };
  }, [onHeroClockVisibilityChange]);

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

  const overrideUntil = formatBeijingHM(snapshot.manual_override.expires_at);

  const nudgeTarget = (delta: number) => {
    const base = pendingTarget ?? snapshot.target_temp;
    const next = Math.min(28.0, Math.max(12.0, Number((base + delta).toFixed(1))));
    if (next === base && pendingTarget === null) return;
    setPendingTarget(next);
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
    }
    const seq = ++overrideSeqRef.current;
    debounceTimerRef.current = setTimeout(async () => {
      debounceTimerRef.current = null;
      try {
        const ok = await onQuickOverride(next);
        if (overrideSeqRef.current !== seq) return;
        if (ok === false) {
          setPendingTarget(null);
          return;
        }
        setPendingTarget(null);
      } catch {
        if (overrideSeqRef.current === seq) {
          setPendingTarget(null);
        }
      }
    }, 350);
  };

  const handleClear = async () => {
    overrideSeqRef.current += 1;
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    setPendingTarget(null);
    await onClearOverride();
  };

  const clearDhwTempSyncTimer = () => {
    if (dhwTempSyncTimerRef.current !== null) {
      clearTimeout(dhwTempSyncTimerRef.current);
      dhwTempSyncTimerRef.current = null;
    }
  };

  const clearDhwModeSyncTimer = () => {
    if (dhwModeSyncTimerRef.current !== null) {
      clearTimeout(dhwModeSyncTimerRef.current);
      dhwModeSyncTimerRef.current = null;
    }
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
    const seq = ++dhwTempSeqRef.current;
    dhwTimerRef.current = setTimeout(async () => {
      dhwTimerRef.current = null;
      if (dhwTempSeqRef.current !== seq) return;
      setSyncingDhwTemp(next);
      setPendingDhwTemp(null);
      clearDhwTempSyncTimer();
      dhwTempSyncTimerRef.current = setTimeout(() => {
        dhwTempSyncTimerRef.current = null;
        if (dhwTempSeqRef.current === seq) {
          setSyncingDhwTemp(null);
        }
      }, 15000);
      try {
        const ok = await onControlDHW({ temperature: next });
        if (dhwTempSeqRef.current !== seq) return;
        if (ok === false) {
          clearDhwTempSyncTimer();
          setSyncingDhwTemp(null);
          setPendingDhwTemp(null);
        }
      } catch {
        if (dhwTempSeqRef.current === seq) {
          clearDhwTempSyncTimer();
          setSyncingDhwTemp(null);
          setPendingDhwTemp(null);
        }
      }
    }, 350);
  };

  const toggleDhwMode = async () => {
    const nextMode: 'on' | 'off' = dhwIsOn ? 'off' : 'on';
    const seq = ++dhwModeSeqRef.current;
    setSyncingDhwMode(nextMode);
    clearDhwModeSyncTimer();
    dhwModeSyncTimerRef.current = setTimeout(() => {
      dhwModeSyncTimerRef.current = null;
      if (dhwModeSeqRef.current === seq) {
        setSyncingDhwMode(null);
      }
    }, 15000);
    try {
      const ok = await onControlDHW({ operation_mode: nextMode });
      if (dhwModeSeqRef.current !== seq) return;
      if (ok === false) {
        clearDhwModeSyncTimer();
        setSyncingDhwMode(null);
      }
    } catch {
      if (dhwModeSeqRef.current === seq) {
        clearDhwModeSyncTimer();
        setSyncingDhwMode(null);
      }
    }
  };

  const allFaults = [...(boiler.boiler_faults ?? []), ...(boiler.gateway_faults ?? [])];
  const isStandbyHold = thermal.state === 'standby_coast';
  const comfortProgressPct =
    snapshot.weighted_temp !== null && snapshot.weighted_temp !== undefined
      ? Math.max(15, Math.min(100, 100 - Math.max(0, displayedTarget - snapshot.weighted_temp) * 35))
      : 50;

  return (
    <div className="space-y-5">
      {/* Boiler & Gateway Fault Banners */}
      {allFaults.length > 0 && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-rose-400/40 bg-rose-500/14 p-4 text-rose-100">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-200">威能锅炉 / 网关故障代码报警</div>
            <p className="mt-0.5 text-rose-100/90">
              检测到异常故障码：<span className="font-mono font-semibold">{allFaults.join('、')}</span>，请及时排查面板或网关。
            </p>
          </div>
        </div>
      )}

      {boiler.ebus_ok === false && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-rose-400/40 bg-rose-500/14 p-4 text-rose-100">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-200">eBUS 总线通信断开</div>
            <p className="mt-0.5 text-rose-100/90">
              威能网关当前无法与锅炉本体通信，系统下发的水温指令可能无法生效，请检查总线或电源。
            </p>
          </div>
        </div>
      )}

      {/* Boiler Need Refill Banner */}
      {boiler.need_refill_water && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-rose-400/35 bg-rose-500/12 p-4 text-rose-100">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-200">锅炉缺水 / 水压偏低预警</div>
            <p className="mt-0.5 text-rose-100/90 tabular-nums">
              检测到威能锅炉需要补水{boiler.pressure_bar != null ? `（当前水压 ${boiler.pressure_bar.toFixed(2)} bar）` : ''}，请及时检查补水阀。
            </p>
          </div>
        </div>
      )}

      {/* TRV Choking Diagnostic Banner */}
      {thermal.trv_choking_alert && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-rose-400/35 bg-rose-500/12 p-4 text-rose-100">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-200">暖气片水路/机械温控阀异常预警</div>
            <p className="mt-0.5 text-rose-100/90">{thermal.trv_alert_message}</p>
          </div>
        </div>
      )}

      {/* Reliability Self-Healing / Fail-Safe Compact Banner (hidden when normal) */}
      {snapshot.reliability &&
        snapshot.reliability.degraded_mode !== 'normal' &&
        snapshot.reliability.degraded_mode !== 'gateway_offline' &&
        snapshot.reliability.headline && (
          <div
            className={`glass-banner flex items-center gap-2.5 rounded-2xl border px-4 py-3 text-xs ${
              snapshot.reliability.degraded_mode === 'open_loop_failsafe'
                ? 'border-amber-300/40 bg-amber-400/14 text-amber-100'
                : 'border-sky-300/35 bg-sky-400/12 text-sky-100'
            }`}
          >
            <ShieldCheck className="h-4 w-4 shrink-0" />
            <span className="font-medium">{snapshot.reliability.headline}</span>
          </div>
        )}

      {/* Sensor Offline Curve Simulation Banner */}
      {snapshot.sensor_fallback_active && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-indigo-300/35 bg-indigo-400/12 p-4 text-indigo-100">
          <Activity className="mt-0.5 h-5 w-5 shrink-0 text-indigo-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-indigo-200">传感器掉线 · 曲线自动模拟室温保护中</div>
            <p className="mt-0.5 text-indigo-100/90">{snapshot.sensor_fallback_message}</p>
          </div>
        </div>
      )}

      {/* Gateway Cloud Offline Banner */}
      {boiler.gateway_offline && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-rose-400/35 bg-rose-500/12 p-4 text-rose-100">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-rose-200">威能云端连接已断开 · 已暂缓下发</div>
            <p className="mt-0.5 text-rose-100/90">
              检测到威能云端连接离线或主控实体不可用，系统已自动暂停水温下发并隔离该时段数据，重连后将自动恢复同步。
            </p>
          </div>
        </div>
      )}

      {/* Apple Calendar Link Expiry / Sync Warning */}
      {occupancy?.enabled && occupancy.calendar_warning && (
        <div className="glass-banner flex items-start gap-3 rounded-2xl border border-amber-300/35 bg-amber-400/12 p-4 text-amber-100">
          <CalendarClock className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" />
          <div className="text-sm leading-relaxed">
            <div className="font-semibold text-amber-200">排班日历订阅提醒</div>
            <p className="mt-0.5 text-amber-100/90">{occupancy.calendar_warning}</p>
          </div>
        </div>
      )}

      {/* Hero Row */}
      <div className="fold-split-grid grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-12">
        {/* Left: Indoor Weighted Temp & Quick Controls */}
        <div
          {...heroGlintHandlers}
          className="glass-hero relative flex flex-col justify-between rounded-[30px] p-5 sm:p-7 lg:col-span-7"
        >
          <GlassGlintLayer orbRef={heroGlintRef} />
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="glass-pill inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium text-[#F5E8D8]">
                <Activity className="h-3.5 w-3.5 text-[#FFD5A0]" />
                当前排程：{snapshot.active_schedule_name}
              </span>
              {snapshot.schedule_phase === 'preheat' && (
                <span className="rounded-full border border-[#ffce8c]/40 bg-amber-400/18 px-2.5 py-1 text-xs font-medium text-[#FFD5A0] shadow-[inset_0_1px_0_rgba(255,248,236,0.22)]">
                  智能预升温
                </span>
              )}
              {snapshot.schedule_phase === 'ramp_down' && (
                <span className="rounded-full border border-sky-200/35 bg-sky-400/16 px-2.5 py-1 text-xs font-medium text-[#BEE4F5] shadow-[inset_0_1px_0_rgba(255,248,236,0.2)]">
                  平滑降温中
                </span>
              )}
              {snapshot.schedule_phase === 'early_coast' && (
                <span className="rounded-full border border-[#91e0bc]/35 bg-emerald-400/16 px-2.5 py-1 text-xs font-medium text-[#A8E8CA] shadow-[inset_0_1px_0_rgba(255,248,236,0.2)]">
                  余热滑行中
                </span>
              )}
            </div>
            <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium shadow-[inset_0_1px_0_rgba(255,248,236,0.18)] ${thermalBadge.tone}`}>
              <ShieldCheck className="h-3.5 w-3.5" />
              {thermalBadge.text}
            </span>
          </div>

          {snapshot.schedule_phase_detail && (
            <div className="mt-3 rounded-2xl border border-[#ffce8c]/28 bg-amber-400/10 px-3 py-2 text-xs text-[#FFE5BE] shadow-[inset_0_1px_0_rgba(255,248,236,0.14)]">
              {snapshot.schedule_phase_detail}
            </div>
          )}

          {occupancy?.enabled && (
            <div className="glass-well mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-2xl px-3.5 py-2.5 text-xs">
              <div className="flex items-center gap-2 text-[#F5E8D8]/90">
                <CalendarClock className="h-3.5 w-3.5 shrink-0 text-[#FFD5A0]" />
                <span>{occupancy.detail}</span>
              </div>
              {occupancy.mode === 'away_eco' && onComingHome && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={onComingHome}
                  className="glass-press inline-flex shrink-0 items-center gap-1 rounded-xl border border-[#ffce8c]/38 bg-amber-400/18 px-2.5 py-1 text-[11px] font-medium text-[#FFD5A0] shadow-[inset_0_1px_0_rgba(255,248,236,0.2)] transition-colors duration-150 hover:bg-amber-400/28 disabled:opacity-50"
                >
                  <Car className="h-3.5 w-3.5" /> 准备回家
                </button>
              )}
              {(occupancy.arrival_boost_active || occupancy.coming_home_active) && onCancelBoost && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={onCancelBoost}
                  className="glass-button inline-flex shrink-0 items-center gap-1 rounded-xl px-2.5 py-1 text-[11px] font-medium text-[#F5E8D8] hover:border-rose-400/40 hover:text-rose-200 disabled:opacity-50"
                >
                  取消速暖
                </button>
              )}
            </div>
          )}

          <div className="mt-6 flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between md:flex-col md:items-stretch xl:flex-row xl:items-end xl:justify-between">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2.5">
                <div className="text-[11px] font-medium tracking-[0.08em] text-[#EAD8C4]/72">全屋加权真实室温</div>
                <div
                  ref={heroClockRef}
                  className="glass-pill inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] tabular-nums text-[#F5E8D8]/90"
                  title={clock.isStale ? `后端数据同步于 ${clock.snapshotHm}` : `实时同步 (${clock.snapshotHm})`}
                >
                  <Clock className="h-3 w-3 text-[#FFD5A0]/90" />
                  <span>{clock.label}</span>
                  <span className="text-[#ffe8cc]/30">·</span>
                  <span className={`inline-flex items-center gap-1 ${clock.isStale ? 'text-amber-300' : 'text-[#A8E8CA]'}`}>
                    <span className={`h-1.5 w-1.5 rounded-full ${clock.isStale ? 'bg-amber-300' : 'bg-[#70CAA1]'}`} />
                    {clock.isStale ? `同步于 ${clock.snapshotHm}` : '实时同步'}
                  </span>
                </div>
              </div>
              <div className="mt-3 flex items-baseline gap-2 tabular-nums">
                <span
                  className={`text-5xl font-semibold leading-none tracking-[-0.035em] text-[#FFFBF5] sm:text-[4.25rem] ${
                    isStandbyHold ? '' : 'drop-shadow-[0_4px_26px_rgba(245,158,66,0.28)]'
                  }`}
                >
                  {weightedDisplay}
                </span>
                <span className="text-2xl font-light text-[#EEDEC8]/65">°C</span>
              </div>
              {/* Subtle thermal attainment hairline bar (GPU scaleX) */}
              <div className="mt-4 max-w-[240px]">
                <div className="h-[3.5px] w-full overflow-hidden rounded-full bg-[#fff4e6]/[0.11]">
                  <div
                    className={`bar-scale h-full w-full rounded-full ${
                      isStandbyHold
                        ? 'bg-gradient-to-r from-[#4EA885] to-[#98E0C0]'
                        : 'bg-gradient-to-r from-[#E88A38] to-[#F8C47C]'
                    }`}
                    style={{ transform: `scaleX(${(comfortProgressPct / 100).toFixed(3)})` }}
                  />
                </div>
              </div>
              <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-[#F5E8D8]/90 sm:gap-2.5">
                <span className="glass-pill inline-flex items-center gap-1 rounded-full px-2.5 py-1 tabular-nums">
                  {snapshot.indoor_slope_c_per_h >= 0 ? (
                    <TrendingUp className="h-3.5 w-3.5 text-[#FFD5A0]" />
                  ) : (
                    <TrendingDown className="h-3.5 w-3.5 text-[#BEE4F5]" />
                  )}
                  趋势 {slopeSign}
                  {snapshot.indoor_slope_c_per_h.toFixed(2)} °C/h
                </span>
                <span className="glass-pill rounded-full px-2.5 py-1 tabular-nums">
                  30分钟预测：<strong className="text-[#FFD5A0]">{strategy.trend_prediction_30m.toFixed(1)}°C</strong>
                </span>
                <span className="glass-pill rounded-full px-2.5 py-1 tabular-nums">
                  室外 {snapshot.outdoor_temp !== null && snapshot.outdoor_temp !== undefined ? `${snapshot.outdoor_temp.toFixed(1)}°C` : '--'}
                  {snapshot.forecast_temp_2h !== null && snapshot.forecast_temp_2h !== undefined
                    ? ` · 2h后 ${snapshot.forecast_temp_2h.toFixed(1)}°C`
                    : ''}
                </span>
              </div>
            </div>

            {/* Target Temperature Stepper */}
            <div className="glass-well shrink-0 rounded-[22px] p-4 sm:min-w-[188px]">
              <div className="text-center text-[11px] font-medium text-[#E6D2BA]/75">目标室温设定</div>
              {pendingTarget !== null ? (
                <div className="mt-0.5 text-center text-[11px] text-[#FFD5A0]/90">松手后自动生效...</div>
              ) : snapshot.manual_override.active && overrideUntil ? (
                <div className="mt-0.5 text-center text-[11px] text-[#FFD5A0]/85">临时调温 · 至 {overrideUntil}</div>
              ) : (
                <div className="mt-0.5 text-center text-[11px] text-[#D8C2AA]/60">跟随排程基准</div>
              )}
              <div className="mt-2.5 flex items-center justify-between gap-3 sm:justify-center">
                <button
                  type="button"
                  disabled={busy || displayedTarget <= 12.0}
                  onClick={() => nudgeTarget(-0.1)}
                  className="glass-button flex h-11 w-11 items-center justify-center rounded-2xl text-[#FFF9F0] disabled:opacity-45"
                  aria-label="目标室温降温 0.1 摄氏度"
                  title="降温 0.1°C"
                >
                  <Minus className="h-4 w-4" />
                </button>
                <div className="min-w-[4.5rem] text-center tabular-nums">
                  <span className="text-[26px] font-semibold tracking-tight text-[#FFD5A0]">{displayedTarget.toFixed(1)}</span>
                  <span className="ml-0.5 text-sm text-[#E6D2BA]/70">°C</span>
                </div>
                <button
                  type="button"
                  disabled={busy || displayedTarget >= 28.0}
                  onClick={() => nudgeTarget(0.1)}
                  className="glass-button flex h-11 w-11 items-center justify-center rounded-2xl text-[#FFF9F0] disabled:opacity-45"
                  aria-label="目标室温升温 0.1 摄氏度"
                  title="升温 0.1°C"
                >
                  <Plus className="h-4 w-4" />
                </button>
              </div>
              {snapshot.manual_override.active && (
                <button
                  disabled={busy}
                  onClick={handleClear}
                  className="glass-press mt-2.5 flex min-h-[36px] w-full items-center justify-center gap-1 rounded-xl border border-[#ffce8c]/35 bg-amber-400/16 px-2 py-1 text-xs font-medium text-[#FFD5A0] shadow-[inset_0_1px_0_rgba(255,248,236,0.2)] transition-colors duration-150 hover:bg-amber-400/24"
                >
                  <RotateCcw className="h-3 w-3" /> 恢复自动排程
                </button>
              )}
            </div>
          </div>
          </div>

          <div className="glass-well mt-6 flex flex-wrap items-center justify-between gap-2 rounded-2xl px-3.5 py-2.5 text-xs text-[#F5E8D8]/88">
            <div className="flex items-center gap-2">
              <span
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                  isStandbyHold ? 'bg-[#70CAA1]' : thermal.state === 'active_burn' || thermal.state === 'preheat_boost' ? 'bg-[#F4A34A]' : thermal.state === 'dhw_recover' ? 'bg-[#7CC4E8]' : 'bg-[#A5B4FC]'
                }`}
              />
              <span>
                <span className="font-medium text-[#E6D2BA]/70">热力学状态：</span>
                {thermal.reason}
              </span>
            </div>
            {(Boolean(thermal.post_dhw_recovery_remaining_sec) ||
              thermal.deficit_relaxed ||
              thermal.sensor_lag_guard_active ||
              thermal.predictive_wake_triggered ||
              thermal.equilibrium_standby_triggered) && (
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
                {Boolean(thermal.post_dhw_recovery_remaining_sec) && (
                  <span className="rounded-full border border-sky-200/35 bg-sky-400/15 px-2 py-0.5 text-[#BEE4F5]">
                    浴后柔和恢复 · 剩 {Math.max(1, Math.ceil((thermal.post_dhw_recovery_remaining_sec ?? 0) / 60))} 分钟
                  </span>
                )}
                {thermal.deficit_relaxed && (
                  <span className="rounded-full border border-[#ffce8c]/35 bg-amber-400/15 px-2 py-0.5 text-[#FFD5A0]">
                    欠温 {thermal.deficit_duration_min ?? 0} 分钟 · 已放宽节流至 1.0°C
                  </span>
                )}
                {thermal.sensor_lag_guard_active && (
                  <span className="rounded-full border border-indigo-300/35 bg-indigo-400/15 px-2 py-0.5 text-indigo-200">
                    传感器滞后保护 · {thermal.sensor_lag_minutes ?? 0} 分钟
                  </span>
                )}
                {thermal.predictive_wake_triggered && (
                  <span className="rounded-full border border-[#ffce8c]/35 bg-amber-400/15 px-2 py-0.5 text-[#FFD5A0]">
                    斜率预判提前唤醒
                  </span>
                )}
                {thermal.equilibrium_standby_triggered && (
                  <span className="rounded-full border border-[#91e0bc]/36 bg-emerald-400/16 px-2 py-0.5 text-[#A8E8CA]">
                    低负荷热平衡滑行
                  </span>
                )}
              </div>
            )}
          </div>
        </div>

        <BoilerTelemetryCard
          snapshot={snapshot}
          busy={busy}
          displayedDhwTemp={displayedDhwTemp}
          dhwMin={dhwMin}
          dhwMax={dhwMax}
          dhwIsOn={dhwIsOn}
          dhwSyncing={dhwSyncing}
          allFaults={allFaults}
          onNudgeDhwTemp={nudgeDhwTemp}
          onToggleDhwMode={toggleDhwMode}
        />
      </div>

      {/* Full-Width 7-Day Weather & Gas Forecast */}
      <WeatherWeekCard />

      {/* Multi-Room Xiaomi/Aqara Sensor Grid */}
      <div>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-[#FFF9F0]">
              <Thermometer className="h-4 w-4 text-[#FFD5A0]" />
              各房间温湿度与加权贡献（小米 / Aqara）
            </h3>
            {(snapshot.schedule_phase === 'ramp_down' || snapshot.schedule_phase === 'preheat') && (
              <span
                className="rounded-full border border-sky-200/30 bg-sky-400/15 px-2.5 py-0.5 text-[11px] font-medium text-[#BEE4F5]"
                title="正随温控斜坡从上一时段权重平滑过渡至当前时段设定比例"
              >
                权重平滑过渡中
              </span>
            )}
          </div>
          <span className="text-xs text-[#E6D2BA]/70">支持开窗骤降 & 异常突变自动隔离</span>
        </div>

        {rooms.length === 0 ? (
          <div className="glass-surface rounded-3xl border-dashed p-8 text-center text-sm text-[#E6D2BA]/80">
            尚未绑定房间传感器，请前往「连接与实体向导」一键扫描绑定。
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {rooms.map((room) => {
              const pct = Math.round(room.effective_weight * 100);
              return (
                <div
                  key={room.id}
                  className={`glass-surface rounded-[24px] p-4 ${
                    room.open_window
                      ? '!border-sky-300/45 shadow-[inset_0_1px_0_rgba(186,230,253,0.35),0_16px_38px_-18px_rgba(14,165,233,0.42)]'
                      : room.spike_rejected
                      ? '!border-orange-300/45 shadow-[inset_0_1px_0_rgba(254,215,170,0.3),0_16px_38px_-18px_rgba(249,115,22,0.4)]'
                      : room.simulated
                      ? '!border-indigo-300/45 shadow-[inset_0_1px_0_rgba(199,210,254,0.3),0_16px_38px_-18px_rgba(99,102,241,0.4)]'
                      : ''
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-[#FFF9F0]">{room.name}</span>
                    {room.open_window ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-sky-200/35 bg-sky-400/18 px-2 py-0.5 text-[11px] font-medium text-[#BEE4F5]">
                        <Wind className="h-3 w-3" /> 疑开窗暂停权重
                      </span>
                    ) : room.spike_rejected ? (
                      <span className="rounded-full border border-orange-300/35 bg-orange-400/18 px-2 py-0.5 text-[11px] font-medium text-orange-200">
                        突变已隔离
                      </span>
                    ) : room.frozen ? (
                      <span className="rounded-full border border-[#ffce8c]/35 bg-amber-400/18 px-2 py-0.5 text-[11px] font-medium text-[#FFD5A0]">
                        数据冻结
                      </span>
                    ) : room.active_source === 'backup' ? (
                      <span className="rounded-full border border-sky-200/35 bg-sky-400/18 px-2 py-0.5 text-[11px] font-medium text-[#BEE4F5]">
                        备路 · 权重 {pct}%
                      </span>
                    ) : room.simulated ? (
                      <span className="rounded-full border border-indigo-300/35 bg-indigo-400/18 px-2 py-0.5 text-[11px] font-medium text-indigo-200">
                        曲线模拟 · 权重 {pct}%
                      </span>
                    ) : (
                      <span className="glass-pill rounded-full px-2 py-0.5 text-[11px] text-[#F5E8D8]">
                        {pct === 0 ? '仅参考 0%' : `权重 ${pct}%`}
                      </span>
                    )}
                  </div>

                  <div className="mt-3 flex items-baseline justify-between">
                    <div className="text-2xl font-semibold tracking-tight tabular-nums text-[#FFF9F0]">
                      {room.temperature !== null && room.temperature !== undefined
                        ? `${room.temperature.toFixed(1)}°C`
                        : '--'}
                    </div>
                    <div className="flex items-center gap-2 text-xs tabular-nums text-[#E6D2BA]/78">
                      {room.humidity !== null && room.humidity !== undefined && (
                        <span className="flex items-center gap-1">
                          <Droplets className="h-3.5 w-3.5 text-[#BEE4F5]" />
                          {room.humidity.toFixed(0)}%
                        </span>
                      )}
                      {room.battery_pct !== null && room.battery_pct !== undefined && (
                        <span
                          className={`flex items-center gap-0.5 ${
                            room.battery_pct <= 20 ? 'text-rose-300 font-semibold' : 'text-[#A8E8CA]/90'
                          }`}
                          title="传感器电量"
                        >
                          <Battery className="h-3.5 w-3.5" />
                          {Math.round(room.battery_pct)}%
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-[#fff4e6]/[0.10]">
                    <div
                      className={`bar-scale h-full w-full rounded-full ${
                        room.open_window
                          ? 'bg-[#8BC8E2]'
                          : pct === 0
                          ? 'bg-[#ffe8cc]/25'
                          : 'bg-gradient-to-r from-[#E88A38] to-[#F8C47C]'
                      }`}
                      style={{ transform: `scaleX(${(Math.min(100, Math.max(4, pct)) / 100).toFixed(3)})` }}
                    />
                  </div>
                  <div
                    className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-[#E6D2BA]/68"
                    title={room.temp_entity}
                  >
                    <span className="truncate">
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
                    {room.fan_status?.enabled && room.fan_status.state !== 'disabled' && (() => {
                      const fb = FAN_BADGE_LABELS[room.fan_status.state] ?? FAN_BADGE_LABELS.idle_silent;
                      return (
                        <span
                          title={room.fan_status.reason}
                          className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${fb.cls}`}
                        >
                          <Fan className="h-2.5 w-2.5" />
                          {room.fan_status.fan_on
                            ? `${room.fan_status.gear_label ?? `${room.fan_status.target_speed_pct}%`}`
                            : fb.text}
                        </span>
                      );
                    })()}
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
