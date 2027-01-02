import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Coins,
  Flame,
  History,
  Sliders,
  Wrench,
  X,
} from 'lucide-react';
import { api } from '../api';
import { GlassConfirmModal } from '../components/GlassConfirmModal';
import { LearningReviewPanel } from '../components/analytics/LearningReviewPanel';
import { ReplaySandboxCard } from '../components/analytics/ReplaySandboxCard';
import { TelemetryEventChart } from '../components/analytics/TelemetryEventChart';
import { formatBeijingTime } from '../utils/time';
import type {
  ControlActionLog,
  ControlSnapshot,
  GasBillingConfig,
  HeatingSystemProfile,
  HydronicBalanceReport,
  LearningSnapshot,
  TelemetryPoint,
  WeatherForecastResponse,
} from '../types';

interface AnalyticsProps {
  snapshot?: ControlSnapshot | null;
  profile?: HeatingSystemProfile;
  autoApplyLearning?: boolean;
  gasBilling?: GasBillingConfig;
  onSaveGasBilling?: (gb: GasBillingConfig) => Promise<void>;
  onRefresh?: () => Promise<void>;
}

const DEFAULT_GAS_BILLING: GasBillingConfig = {
  tier1_price: 3.3,
  tier2_price: 3.95,
  tier3_price: 4.95,
  tier1_limit_m3: 400,
  tier2_limit_m3: 1000,
  cycle_used_manual_m3: null,
  month_total_manual_m3: null,
  month_bill_manual_yuan: null,
};

export const Analytics: React.FC<AnalyticsProps> = ({
  snapshot,
  profile,
  autoApplyLearning = false,
  gasBilling,
  onSaveGasBilling,
  onRefresh,
}) => {
  const [range, setRange] = useState<'today' | 6 | 24 | 72>('today');
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [learning, setLearning] = useState<LearningSnapshot[]>([]);
  const [actions, setActions] = useState<ControlActionLog[]>([]);
  const [hydronic, setHydronic] = useState<HydronicBalanceReport | null>(null);
  const [forecast, setForecast] = useState<WeatherForecastResponse | null>(null);
  const [billCfg, setBillCfg] = useState<GasBillingConfig>(() => gasBilling ?? DEFAULT_GAS_BILLING);
  const lastServerBillRef = useRef<string>(JSON.stringify(gasBilling ?? DEFAULT_GAS_BILLING));
  const [showBillingEdit, setShowBillingEdit] = useState(false);
  const [savingBill, setSavingBill] = useState(false);
  const [simDeltaC, setSimDeltaC] = useState<number>(-0.5);
  const [runningLearn, setRunningLearn] = useState(false);
  const [showAllLearning, setShowAllLearning] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const loadAbortRef = useRef<AbortController | null>(null);
  const [confirmAction, setConfirmAction] = useState<{
    title: string;
    description: string;
    confirmLabel: string;
    onConfirm: () => Promise<void>;
  } | null>(null);

  const showToast = (text: string, ok = true) => setToast({ ok, text });

  useEffect(() => {
    if (!gasBilling) return;
    const incoming = JSON.stringify(gasBilling);
    if (incoming !== lastServerBillRef.current) {
      lastServerBillRef.current = incoming;
      setBillCfg(gasBilling);
    }
  }, [gasBilling]);

  const loadAll = useCallback(
    async (r: 'today' | 6 | 24 | 72 = range) => {
      loadAbortRef.current?.abort();
      const controller = new AbortController();
      loadAbortRef.current = controller;
      const { signal } = controller;

      try {
        const [telResp, learnList, actResp, hydResp, fcResp] = await Promise.all([
          r === 'today'
            ? api.getTelemetry(24, 'today', { signal })
            : api.getTelemetry(r, 'rolling', { signal }),
          api.getLearningHistory({ signal }),
          api.getActions(30, { signal }),
          api.getHydronicBalance(72, { signal }).catch((e: unknown) => {
            if (e instanceof Error && e.name === 'AbortError') throw e;
            return null;
          }),
          api.getWeatherForecast(false, { signal }).catch((e: unknown) => {
            if (e instanceof Error && e.name === 'AbortError') throw e;
            return null;
          }),
        ]);
        if (signal.aborted) return;
        setTelemetry(telResp.items);
        setLearning(learnList);
        setActions(actResp.items);
        if (hydResp) setHydronic(hydResp);
        if (fcResp) setForecast(fcResp);
        setLoadError(null);
      } catch (e: unknown) {
        if (signal.aborted) return;
        if (e instanceof Error && e.name === 'AbortError') return;
        setLoadError(e instanceof Error ? e.message : '加载趋势与复盘数据失败，请稍后重试');
      }
    },
    [range]
  );

  useEffect(() => {
    loadAll(range);
    return () => {
      loadAbortRef.current?.abort();
    };
  }, [range, loadAll]);

  const handleRunLearning = async () => {
    setRunningLearn(true);
    setToast(null);
    try {
      const prevIds = new Set(learning.map((item) => item.id));
      const snap = await api.runLearning(autoApplyLearning);
      if (prevIds.has(snap.id)) {
        showToast(`本次学习结论与最新方案 #${snap.id} 一致，已原地刷新时间和指标，未重复新增卡片。`, true);
      } else if (!autoApplyLearning && snap.status === 'pending') {
        showToast(`已生成待确认学习建议 #${snap.id}（尚未改动线上参数）：${snap.summary}`, true);
      } else {
        showToast(`自学习复盘完成：${snap.summary}`, true);
      }
      await loadAll(range);
      if (autoApplyLearning && onRefresh) {
        await onRefresh();
      }
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '执行失败', false);
    } finally {
      setRunningLearn(false);
    }
  };

  const handleApplyLearning = async (id: number) => {
    try {
      await api.applyLearning(id);
      showToast(`已采纳建议 #${id}，新参数已立即写入并生效。`, true);
      await loadAll(range);
      if (onRefresh) await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '采纳失败', false);
    }
  };

  const handleDismissLearning = async (id: number) => {
    try {
      await api.dismissLearning(id);
      showToast(`已忽略学习建议 #${id}，线上参数保持不变。`, true);
      await loadAll(range);
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '操作失败', false);
    }
  };

  const handleRollback = (id: number) => {
    setConfirmAction({
      title: `回滚至快照 #${id} 修改前的版本？`,
      description: '控制器参数将立即恢复为本次自学习调整前的数值。',
      confirmLabel: '确认回滚',
      onConfirm: async () => {
        setConfirmAction(null);
        try {
          await api.rollbackLearning(id);
          showToast(`已将控制器参数回滚至快照 #${id} 修改前的版本。`, true);
          await loadAll(range);
          if (onRefresh) await onRefresh();
        } catch (e: unknown) {
          showToast(e instanceof Error ? e.message : '回滚失败', false);
        }
      },
    });
  };

  const handleClearTelemetry = () => {
    setConfirmAction({
      title: '清空历史采样、指令日志与学习记录？',
      description: '清空后不可恢复，系统将从当前时刻重新采集真实运行数据。',
      confirmLabel: '确认清空重录',
      onConfirm: async () => {
        setConfirmAction(null);
        try {
          const res = await api.clearTelemetry();
          showToast(res.message, true);
          await loadAll(range);
        } catch (e: unknown) {
          showToast(e instanceof Error ? e.message : '清空失败', false);
        }
      },
    });
  };

  const boiler = snapshot?.boiler;
  const billingSummary = snapshot?.gas_billing_summary;
  const burningCount = telemetry.filter((p) => p.boiler_burning).length;
  const burnPct = telemetry.length > 0 ? Math.round((burningCount / telemetry.length) * 100) : null;
  const dayDeltaPct =
    boiler?.gas_today_kwh != null && boiler?.gas_yesterday_kwh != null && boiler.gas_yesterday_kwh > 0
      ? Math.round(((boiler.gas_today_kwh - boiler.gas_yesterday_kwh) / boiler.gas_yesterday_kwh) * 100)
      : null;

  const simSavings = useMemo(() => {
    const k = forecast?.gas_k_m3_per_cday;
    if (k == null || !forecast?.days?.length) return null;
    const price = billingSummary?.active_price_per_m3 ?? billCfg.tier1_price ?? 3.3;
    let baseWeekM3 = 0;
    let simWeekM3 = 0;
    forecast.days.forEach((d) => {
      if (d.temp_mean == null) return;
      const baseDay = Math.max(0, k * Math.max(0, d.target_avg - d.temp_mean));
      const simDay = Math.max(0, k * Math.max(0, d.target_avg + simDeltaC - d.temp_mean));
      baseWeekM3 += baseDay;
      simWeekM3 += simDay;
    });
    const scale7 = 7 / Math.max(1, forecast.days.length);
    const weekDeltaM3 = (simWeekM3 - baseWeekM3) * scale7;
    const weekDeltaYuan = weekDeltaM3 * price;
    const monthDeltaM3 = weekDeltaM3 * (30 / 7);
    const monthDeltaYuan = monthDeltaM3 * price;
    return {
      k,
      weekDeltaM3: Number(weekDeltaM3.toFixed(2)),
      weekDeltaYuan: Number(weekDeltaYuan.toFixed(1)),
      monthDeltaM3: Number(monthDeltaM3.toFixed(1)),
      monthDeltaYuan: Number(monthDeltaYuan.toFixed(0)),
    };
  }, [forecast, simDeltaC, billingSummary?.active_price_per_m3, billCfg.tier1_price]);

  const handleSaveBilling = async () => {
    if (!onSaveGasBilling) return;
    setSavingBill(true);
    try {
      await onSaveGasBilling(billCfg);
      lastServerBillRef.current = JSON.stringify(billCfg);
      showToast('阶梯气价与实测修正数据已保存，实时账单已同步更新。', true);
      setShowBillingEdit(false);
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '保存气价设置失败', false);
    } finally {
      setSavingBill(false);
    }
  };

  return (
    <div className="space-y-6">
      {loadError && (
        <div
          role="alert"
          aria-live="assertive"
          className="flex items-center justify-between gap-2 rounded-xl border border-rose-400/35 bg-rose-500/12 px-4 py-3 text-xs text-rose-200"
        >
          <span>{loadError}</span>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={() => loadAll(range)}
              className="rounded-lg border border-rose-300/30 bg-rose-500/20 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-500/30"
            >
              重试
            </button>
            <button
              type="button"
              onClick={() => setLoadError(null)}
              aria-label="关闭错误提示"
              className="rounded-lg p-1 opacity-75 hover:bg-white/10 hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {toast && (
        <div
          role="status"
          aria-live="polite"
          className={`flex items-center justify-between gap-2 rounded-xl border px-4 py-3 text-xs ${
            toast.ok
              ? 'border-amber-300/30 bg-amber-500/10 text-amber-200'
              : 'border-rose-400/35 bg-rose-500/12 text-rose-300'
          }`}
        >
          <span>{toast.text}</span>
          <button
            type="button"
            onClick={() => setToast(null)}
            aria-label="关闭提示"
            className="shrink-0 rounded-lg p-1 text-current opacity-75 hover:bg-white/10 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Gas Energy & Burn Efficiency Summary */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
          <div className="flex items-center gap-1.5 text-xs text-[#D8C2AA]/72">
            <Flame className="h-3.5 w-3.5 text-amber-400" />
            今日采暖耗气（0点重置）
          </div>
          <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#FFD5A0] sm:text-2xl">
            {boiler?.gas_today_kwh != null ? `${(boiler.gas_today_kwh / 10).toFixed(2)} m³` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
            {boiler?.gas_today_kwh != null
              ? `${boiler.gas_today_kwh.toFixed(1)} kWh${
                  (boiler.gas_calibration_factor ?? 1) !== 1
                    ? ` · 校准 ×${boiler.gas_calibration_factor}`
                    : ' · 可在向导页校准'
                }`
              : '等待威能统计同步'}
          </div>
        </div>

        <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
          <div className="text-xs text-[#D8C2AA]/72">昨日采暖耗气</div>
          <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#FFF9F0] sm:text-2xl">
            {boiler?.gas_yesterday_kwh != null ? `${(boiler.gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
            {boiler?.gas_yesterday_kwh != null
              ? `${boiler.gas_yesterday_kwh.toFixed(1)} kWh${dayDeltaPct !== null ? ` · 今日同比 ${dayDeltaPct >= 0 ? `+${dayDeltaPct}` : dayDeltaPct}%` : ''}`
              : '--'}
          </div>
        </div>

        <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
          <div className="text-xs text-[#D8C2AA]/72">本月累计耗气</div>
          <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#F5E8D8] sm:text-2xl">
            {boiler?.gas_monthly_kwh != null ? `${(boiler.gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
            {boiler?.gas_monthly_kwh != null ? `${boiler.gas_monthly_kwh.toFixed(0)} kWh` : '--'}
          </div>
        </div>

        <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
          <div className="text-xs text-[#D8C2AA]/72">
            {range === 'today' ? '今日采暖燃烧占比（0点起）' : `近 ${range}h 锅炉燃烧占比`}
          </div>
          <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#BEE4F5] sm:text-2xl">
            {burnPct !== null ? `${burnPct}%` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
            {telemetry.length > 0 ? `共 ${telemetry.length} 个采样点（含 ${burningCount} 次燃烧态）` : '暂无采样数据'}
          </div>
        </div>
      </div>

      {/* DHW & Yearly Gas Summary */}
      {(boiler?.dhw_gas_today_kwh != null ||
        boiler?.dhw_gas_yesterday_kwh != null ||
        boiler?.dhw_gas_monthly_kwh != null ||
        boiler?.gas_yearly_kwh != null ||
        boiler?.dhw_gas_yearly_kwh != null) && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
            <div className="text-xs text-[#D8C2AA]/72">今日生活热水耗气</div>
            <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#BEE4F5] sm:text-2xl">
              {boiler?.dhw_gas_today_kwh != null ? `${(boiler.dhw_gas_today_kwh / 10).toFixed(2)} m³` : '--'}
            </div>
            <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
              {boiler?.dhw_gas_today_kwh != null
                ? `${boiler.dhw_gas_today_kwh.toFixed(2)} kWh · ×${boiler.dhw_gas_calibration_factor ?? 1}`
                : '--'}
            </div>
          </div>

          <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
            <div className="text-xs text-[#D8C2AA]/72">昨日生活热水耗气</div>
            <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#FFF9F0] sm:text-2xl">
              {boiler?.dhw_gas_yesterday_kwh != null ? `${(boiler.dhw_gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
            </div>
            <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
              {boiler?.dhw_gas_yesterday_kwh != null ? `${boiler.dhw_gas_yesterday_kwh.toFixed(1)} kWh` : '--'}
            </div>
          </div>

          <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
            <div className="text-xs text-[#D8C2AA]/72">本月生活热水累计</div>
            <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#F5E8D8] sm:text-2xl">
              {boiler?.dhw_gas_monthly_kwh != null ? `${(boiler.dhw_gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
            </div>
            <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
              {boiler?.dhw_gas_monthly_kwh != null ? `${boiler.dhw_gas_monthly_kwh.toFixed(1)} kWh` : '--'}
            </div>
          </div>

          <div className="glass-surface rounded-[24px] p-3.5 sm:p-4">
            <div className="text-xs text-[#D8C2AA]/72">本年累计总耗气（采暖+热水）</div>
            <div className="mt-1.5 text-xl font-bold tracking-[-0.02em] tabular-nums text-[#FFE1B3] sm:text-2xl">
              {boiler?.gas_yearly_kwh != null || boiler?.dhw_gas_yearly_kwh != null
                ? `${(((boiler?.gas_yearly_kwh ?? 0) + (boiler?.dhw_gas_yearly_kwh ?? 0)) / 10).toFixed(1)} m³`
                : '--'}
            </div>
            <div className="mt-0.5 text-[11px] tabular-nums text-[#D8C2AA]/62">
              {boiler?.gas_yearly_kwh != null || boiler?.dhw_gas_yearly_kwh != null
                ? `采暖 ${((boiler?.gas_yearly_kwh ?? 0) / 10).toFixed(0)} m³ · 热水 ${((boiler?.dhw_gas_yearly_kwh ?? 0) / 10).toFixed(1)} m³（${((boiler?.gas_yearly_kwh ?? 0) + (boiler?.dhw_gas_yearly_kwh ?? 0)).toFixed(0)} kWh）`
                : '--'}
            </div>
          </div>
        </div>
      )}

      {/* Tiered Gas Billing (RMB) + Manual Meter Correction + ±Savings Simulator */}
      <div className="glass-surface rounded-[28px] p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/15 text-amber-400">
              <Coins className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">阶梯气价账单（¥）与调温省钱模拟器</h2>
              <p className="text-xs text-[#D8C2AA]/72">
                支持自定义三档阶梯气价及人工填报真实燃气表/账单修正值，并与调温幅度联动试算省气金额。
              </p>
            </div>
          </div>
          {onSaveGasBilling && (
            <button
              type="button"
              onClick={() => setShowBillingEdit((v) => !v)}
              className="glass-button inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium text-[#F5E8D8]"
            >
              <Sliders className="h-3.5 w-3.5" />
              {showBillingEdit ? '收起气价与修正设置' : '气价设置与实测数据修正'}
            </button>
          )}
        </div>

        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-2xl glass-well p-3">
            <div className="text-[11px] text-[#D8C2AA]/72">今日总花费（采暖+热水）</div>
            <div className="mt-1 text-lg font-bold tracking-[-0.02em] tabular-nums text-[#FFD5A0] sm:text-xl">
              {billingSummary?.today_total_cost_yuan != null
                ? `¥${billingSummary.today_total_cost_yuan.toFixed(2)}`
                : '--'}
            </div>
            <div className="mt-0.5 text-[10px] tabular-nums text-[#D8C2AA]/62">
              {billingSummary?.today_total_m3 != null
                ? `合计 ${billingSummary.today_total_m3.toFixed(2)} m³`
                : '等待统计同步'}
            </div>
          </div>

          <div className="rounded-2xl glass-well p-3">
            <div className="text-[11px] text-[#D8C2AA]/72">昨日总花费</div>
            <div className="mt-1 text-lg font-bold tracking-[-0.02em] tabular-nums text-[#FFF9F0] sm:text-xl">
              {billingSummary?.yesterday_total_cost_yuan != null
                ? `¥${billingSummary.yesterday_total_cost_yuan.toFixed(2)}`
                : '--'}
            </div>
            <div className="mt-0.5 text-[10px] tabular-nums text-[#D8C2AA]/62">
              {billingSummary?.yesterday_ch_cost_yuan != null
                ? `其中采暖约 ¥${billingSummary.yesterday_ch_cost_yuan.toFixed(2)}`
                : '--'}
            </div>
          </div>

          <div className="rounded-2xl glass-well p-3">
            <div className="flex items-center justify-between text-[11px] text-[#D8C2AA]/72">
              <span>本月累计账单</span>
              {billingSummary?.manual_calibrated && (
                <span className="rounded bg-emerald-400/15 px-1.5 py-0.5 text-[9px] text-[#A8E8CA]">
                  已修正校准
                </span>
              )}
            </div>
            <div className="mt-1 text-lg font-bold tracking-[-0.02em] tabular-nums text-[#F5E8D8] sm:text-xl">
              {billingSummary?.month_total_cost_yuan != null
                ? `¥${billingSummary.month_total_cost_yuan.toFixed(1)}`
                : '--'}
            </div>
            <div className="mt-0.5 text-[10px] tabular-nums text-[#D8C2AA]/62">
              {billingSummary?.month_total_m3 != null
                ? `本月合计 ${billingSummary.month_total_m3.toFixed(1)} m³`
                : '--'}
            </div>
          </div>

          <div className="rounded-2xl glass-well p-3">
            <div className="text-[11px] text-[#D8C2AA]/72">当前阶梯档位</div>
            <div className="mt-1 text-lg font-bold tracking-[-0.02em] tabular-nums text-[#BEE4F5] sm:text-xl">
              第 {billingSummary?.active_tier ?? 1} 档 · ¥{(billingSummary?.active_price_per_m3 ?? billCfg.tier1_price).toFixed(2)}
            </div>
            <div className="mt-0.5 text-[10px] tabular-nums text-[#D8C2AA]/62">
              本周期 {billingSummary?.cycle_used_m3?.toFixed(1) ?? '0.0'} m³
              {billingSummary?.next_tier_remaining_m3 != null
                ? ` · 距下档剩 ${billingSummary.next_tier_remaining_m3.toFixed(0)} m³`
                : ' · 已处最高档'}
            </div>
          </div>
        </div>

        {showBillingEdit && onSaveGasBilling && (
          <div className="mt-4 rounded-2xl glass-well p-4 text-xs">
            <div className="mb-3 font-medium text-[#F5E8D8]">当地阶梯气价标准设置</div>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">一档单价 (¥/m³)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.1"
                  value={billCfg.tier1_price}
                  onChange={(e) => setBillCfg({ ...billCfg, tier1_price: Number(e.target.value) })}
                  className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">一档年上限 (m³)</label>
                <input
                  type="number"
                  step="10"
                  min="10"
                  value={billCfg.tier1_limit_m3}
                  onChange={(e) => setBillCfg({ ...billCfg, tier1_limit_m3: Number(e.target.value) })}
                  className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">二档单价 (¥/m³)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.1"
                  value={billCfg.tier2_price}
                  onChange={(e) => setBillCfg({ ...billCfg, tier2_price: Number(e.target.value) })}
                  className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">二档年上限 (m³)</label>
                <input
                  type="number"
                  step="10"
                  min="20"
                  value={billCfg.tier2_limit_m3}
                  onChange={(e) => setBillCfg({ ...billCfg, tier2_limit_m3: Number(e.target.value) })}
                  className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">三档单价 (¥/m³)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.1"
                  value={billCfg.tier3_price}
                  onChange={(e) => setBillCfg({ ...billCfg, tier3_price: Number(e.target.value) })}
                  className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
                />
              </div>
            </div>

            <div className="mt-4 border-t border-[#ffe8cc]/[0.10] pt-3">
              <div className="mb-1 font-medium text-[#F5E8D8]">
                实测数据手动修正（对接燃气表 / 燃气公司账单，可选）
              </div>
              <p className="mb-3 text-[11px] text-[#D8C2AA]/72">
                若锅炉累计读数与你燃气表或账单存在差额（包含灶具等其他用气），在此填入当前真实读数作为锚点，系统会在该修正值基础上自动累加后续新增用气；留空则恢复纯锅炉自动统计。
              </p>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">本阶梯周期累计用气修正 (m³)</label>
                  <input
                    type="number"
                    step="0.1"
                    min="0"
                    value={billCfg.cycle_used_manual_m3 ?? ''}
                    onChange={(e) =>
                      setBillCfg({
                        ...billCfg,
                        cycle_used_manual_m3: e.target.value === '' ? null : Number(e.target.value),
                      })
                    }
                    placeholder="例如 385.5（留空自动）"
                    className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums !text-[#FFD5A0]"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">本月总用气修正 (m³)</label>
                  <input
                    type="number"
                    step="0.1"
                    min="0"
                    value={billCfg.month_total_manual_m3 ?? ''}
                    onChange={(e) =>
                      setBillCfg({
                        ...billCfg,
                        month_total_manual_m3: e.target.value === '' ? null : Number(e.target.value),
                      })
                    }
                    placeholder="例如 42.0（留空自动）"
                    className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums !text-[#FFD5A0]"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">本月账单金额直接修正 (¥)</label>
                  <input
                    type="number"
                    step="0.1"
                    min="0"
                    value={billCfg.month_bill_manual_yuan ?? ''}
                    onChange={(e) =>
                      setBillCfg({
                        ...billCfg,
                        month_bill_manual_yuan: e.target.value === '' ? null : Number(e.target.value),
                      })
                    }
                    placeholder="例如 138.6（留空按单价算）"
                    className="w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums !text-[#FFD5A0]"
                  />
                </div>
              </div>
              <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() =>
                    setBillCfg({
                      ...billCfg,
                      cycle_used_manual_m3: null,
                      month_total_manual_m3: null,
                      month_bill_manual_yuan: null,
                    })
                  }
                  className="glass-button rounded-xl px-3 py-1.5 text-[#E6D2BA] hover:text-[#FFF9F0]"
                >
                  清空手动修正
                </button>
                <button
                  type="button"
                  disabled={savingBill}
                  onClick={handleSaveBilling}
                  className="glass-button-primary rounded-xl px-4 py-1.5 font-semibold disabled:opacity-50"
                >
                  {savingBill ? '保存中...' : '保存气价与修正'}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Temperature Delta Savings Simulator */}
        <div className="mt-4 flex flex-col gap-3 rounded-2xl glass-well p-3.5 text-xs sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-[#F5E8D8]">
                调温省钱模拟器（若全天排程微调{' '}
                <strong className={`inline-block min-w-[3.2rem] tabular-nums ${simDeltaC <= 0 ? 'text-[#A8E8CA]' : 'text-[#FFD5A0]'}`}>
                  {simDeltaC > 0 ? `+${simDeltaC.toFixed(1)}` : simDeltaC.toFixed(1)}°C
                </strong>
                ）
              </span>
              <button
                type="button"
                onClick={() => setSimDeltaC(-0.5)}
                className="text-[11px] text-[#D8C2AA]/72 hover:text-[#F5E8D8]"
              >
                重置 -0.5°C
              </button>
            </div>
            <input
              type="range"
              min="-1.5"
              max="1.0"
              step="0.1"
              value={simDeltaC}
              onChange={(e) => setSimDeltaC(Number(e.target.value))}
              className="h-5 w-full cursor-pointer accent-amber-500"
            />
          </div>

          <div className="shrink-0 rounded-xl border border-[#ffe8cc]/[0.10] bg-[#fff4e6]/[0.05] px-3.5 py-2 text-right tabular-nums sm:min-w-[15rem]">
            {simSavings ? (
              <>
                <div className="text-xs font-semibold text-[#FFF9F0]">
                  未来 7 天预计{' '}
                  <span className={simSavings.weekDeltaM3 <= 0 ? 'text-[#A8E8CA]' : 'text-[#FFD5A0]'}>
                    {simSavings.weekDeltaM3 <= 0
                      ? `少烧 ${Math.abs(simSavings.weekDeltaM3).toFixed(2)} m³ · 省 ¥${Math.abs(simSavings.weekDeltaYuan).toFixed(1)}`
                      : `多烧 +${simSavings.weekDeltaM3.toFixed(2)} m³ · 多花 ¥${simSavings.weekDeltaYuan.toFixed(1)}`}
                  </span>
                </div>
                <div className="mt-0.5 text-[11px] text-[#D8C2AA]/72">
                  按整月推算：{simSavings.monthDeltaM3 <= 0 ? '约省' : '约多'} {Math.abs(simSavings.monthDeltaM3).toFixed(1)} m³（
                  {simSavings.monthDeltaYuan <= 0 ? '省' : '加'} ¥{Math.abs(simSavings.monthDeltaYuan)}）
                </div>
              </>
            ) : (
              <div className="text-[11px] text-[#D8C2AA]/72">等待完整天气与实测系数后自动计算</div>
            )}
          </div>
        </div>
      </div>

      {/* Hydronic Balance Advisor */}
      {hydronic && (
        <div className="glass-surface rounded-[28px] p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-400/15 text-[#BEE4F5]">
                <Wrench className="h-5 w-5" />
              </div>
              <div>
                <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">暖气片水力平衡顾问（近 72h 诊断）</h2>
                <p className="text-xs text-[#D8C2AA]/72">{hydronic.headline}</p>
              </div>
            </div>
            <span
              className={`rounded-full border px-2.5 py-1 text-[11px] font-medium tabular-nums ${
                hydronic.status === 'balanced'
                  ? 'border-emerald-300/30 bg-emerald-400/15 text-[#A8E8CA]'
                  : hydronic.status === 'tune_recommended'
                  ? 'border-amber-300/35 bg-amber-400/15 text-[#FFD5A0]'
                  : 'border-[#ffe8cc]/[0.13] bg-[#fff0dc]/[0.07] text-[#E6D2BA]'
              }`}
            >
              {hydronic.status === 'balanced'
                ? '平衡良好'
                : hydronic.status === 'tune_recommended'
                ? '建议微调阀门'
                : `待积累升温段 (${hydronic.firing_episodes}次)`}
            </span>
          </div>

          <p className="mt-3 rounded-xl glass-well px-3.5 py-2.5 text-xs leading-relaxed text-[#E6D2BA]">
            {hydronic.advice}
          </p>

          {hydronic.rooms.length > 0 && (
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {hydronic.rooms.map((rm) => (
                <div
                  key={rm.room_id}
                  className="rounded-2xl glass-well p-3 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-[#FFF9F0]">{rm.name}</span>
                    <span className="text-[11px] tabular-nums text-[#D8C2AA]/72">
                      均温 {rm.mean_temp != null ? `${rm.mean_temp.toFixed(1)}°C` : '--'}
                      {rm.spread_from_avg_c != null
                        ? ` (${rm.spread_from_avg_c >= 0 ? '+' : ''}${rm.spread_from_avg_c.toFixed(2)}°C)`
                        : ''}
                    </span>
                  </div>
                  <div className="mt-2 flex items-center justify-between text-[11px]">
                    <span className="text-[#D8C2AA]/72">燃烧升温速率</span>
                    <span className="font-mono tabular-nums text-[#FFD5A0]">
                      {rm.heating_rate_c_per_h != null
                        ? `${rm.heating_rate_c_per_h.toFixed(2)} °C/h (${rm.rate_ratio_pct ?? 100}%)`
                        : '数据不足'}
                    </span>
                  </div>
                  <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-[#fff4e6]/[0.09]">
                    <div
                      className={`bar-scale h-full w-full rounded-full ${
                        (rm.rate_ratio_pct ?? 100) < 75 ? 'bg-amber-500' : 'bg-sky-400'
                      }`}
                      style={{ transform: `scaleX(${(Math.min(100, Math.max(8, rm.rate_ratio_pct ?? 100)) / 100).toFixed(3)})` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <TelemetryEventChart
        telemetry={telemetry}
        range={range}
        onChangeRange={setRange}
        onClearTelemetry={handleClearTelemetry}
      />

      {profile && (
        <ReplaySandboxCard
          profile={profile}
          onApplyProfile={async (nextProfile) => {
            await api.saveProfile(nextProfile);
            showToast('已从回放沙盒应用候选画像配置并生效。', true);
            if (onRefresh) await onRefresh();
          }}
        />
      )}

      <LearningReviewPanel
        learning={learning}
        autoApplyLearning={autoApplyLearning}
        runningLearn={runningLearn}
        showAllLearning={showAllLearning}
        onToggleShowAll={() => setShowAllLearning((v) => !v)}
        onRunLearning={handleRunLearning}
        onApplyLearning={handleApplyLearning}
        onDismissLearning={handleDismissLearning}
        onRollback={handleRollback}
      />

      {/* Action Audit Log */}
      <div className="glass-surface rounded-[28px] p-4 sm:p-5">
        <div className="mb-3 flex items-center gap-2">
          <History className="h-4 w-4 text-amber-400" />
          <h3 className="text-sm font-semibold text-[#FFF9F0]">指令决策审计日志</h3>
        </div>
        <div className="max-h-64 space-y-2 overflow-y-auto pr-1 text-xs">
          {actions.length === 0 ? (
            <div className="py-6 text-center text-[#D8C2AA]/62">暂无控制指令记录（等待下一次调节窗口）</div>
          ) : (
            actions.map((a) => (
              <div
                key={a.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#ffe8cc]/[0.09] bg-[#140d09]/40 px-3 py-2"
              >
                <div className="min-w-0 break-all">
                  <span
                    className={`mr-2 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      a.applied ? 'bg-amber-400/18 text-[#FFD5A0]' : 'bg-[#fff0dc]/[0.07] text-[#D8C2AA]/72'
                    }`}
                  >
                    {a.applied ? '已下发 HA' : '观察模拟'}
                  </span>
                  <span className="font-mono text-[#F5E8D8]">
                    {a.service} → {a.entity_id}
                  </span>
                  <span className="ml-2 break-all text-[#D8C2AA]/72">{JSON.stringify(a.payload)}</span>
                </div>
                <div className="tabular-nums text-[#D8C2AA]/62">{formatBeijingTime(a.ts)}</div>
              </div>
            ))
          )}
        </div>
      </div>

      <GlassConfirmModal
        open={confirmAction !== null}
        title={confirmAction?.title ?? ''}
        description={confirmAction?.description}
        confirmLabel={confirmAction?.confirmLabel ?? '确认'}
        tone="danger"
        onConfirm={() => confirmAction?.onConfirm()}
        onCancel={() => setConfirmAction(null)}
      />
    </div>
  );
};
