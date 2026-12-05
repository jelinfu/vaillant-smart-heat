import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  BrainCircuit,
  Check,
  Coins,
  Flame,
  History,
  LineChart as LineChartIcon,
  Play,
  RotateCcw,
  Sliders,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api } from '../api';
import type {
  ControlActionLog,
  ControlSnapshot,
  GasBillingConfig,
  HydronicBalanceReport,
  LearningSnapshot,
  TelemetryPoint,
  WeatherForecastResponse,
} from '../types';

interface AnalyticsProps {
  snapshot?: ControlSnapshot | null;
  autoApplyLearning?: boolean;
  gasBilling?: GasBillingConfig;
  onSaveGasBilling?: (gb: GasBillingConfig) => Promise<void>;
  onRefresh?: () => Promise<void>;
}

const LEARN_PARAM_LABELS: {
  key: string;
  label: string;
  unit: string;
  upHint: string;
  downHint: string;
}[] = [
  {
    key: 'curve_intercept',
    label: '基础出水起步温度',
    unit: '°C',
    upHint: '起步水温更暖，升温更有劲',
    downHint: '起步水温更低，更省气',
  },
  {
    key: 'curve_slope',
    label: '天冷补温力度',
    unit: '',
    upHint: '天冷时多抬一点水温',
    downHint: '曲线更温和省气',
  },
  {
    key: 'kd',
    label: '提前收火刹车力度',
    unit: '',
    upHint: '更早收火，防止余热冲高',
    downHint: '减少刹车，升温更干脆',
  },
  {
    key: 'kp',
    label: '控温响应灵敏度',
    unit: '',
    upHint: '纠偏更快',
    downHint: '调节更柔和，减少反复启停',
  },
  {
    key: 'hysteresis_c',
    label: '保温静默死区',
    unit: '°C',
    upHint: '放宽死区，减少锅炉启停',
    downHint: '控温更紧贴目标',
  },
  {
    key: 'estimated_warmup_rate_c_per_h',
    label: '晨间预热速度估算',
    unit: '°C/h',
    upHint: '早上更晚启动预热',
    downHint: '早上更早启动预热',
  },
];

const LEARN_STATUS_META: Record<string, { label: string; cls: string }> = {
  pending: { label: '待你确认', cls: 'bg-amber-500/20 text-amber-300 border border-amber-500/40' },
  applied: { label: '已生效', cls: 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30' },
  no_change: { label: '无需调整', cls: 'bg-slate-800 text-slate-300 border border-slate-700' },
  dismissed: { label: '已忽略', cls: 'bg-slate-800/70 text-slate-500 border border-slate-700/70' },
  rolled_back: { label: '已回滚', cls: 'bg-sky-500/15 text-sky-300 border border-sky-500/30' },
};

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
  const RECENT_LIMIT = 5;

  const showToast = (text: string, ok = true) => setToast({ ok, text });

  useEffect(() => {
    if (!gasBilling) return;
    const incoming = JSON.stringify(gasBilling);
    if (incoming !== lastServerBillRef.current) {
      lastServerBillRef.current = incoming;
      setBillCfg(gasBilling);
    }
  }, [gasBilling]);

  const loadAll = async (r = range) => {
    const [telResp, learnList, actResp, hydResp, fcResp] = await Promise.all([
      r === 'today' ? api.getTelemetry(24, 'today') : api.getTelemetry(r, 'rolling'),
      api.getLearningHistory(),
      api.getActions(30),
      api.getHydronicBalance(72).catch(() => null),
      api.getWeatherForecast().catch(() => null),
    ]);
    setTelemetry(telResp.items);
    setLearning(learnList);
    setActions(actResp.items);
    if (hydResp) setHydronic(hydResp);
    if (fcResp) setForecast(fcResp);
  };

  useEffect(() => {
    loadAll(range).catch(() => {});
  }, [range]);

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

  const handleRollback = async (id: number) => {
    if (!window.confirm(`确定将算法参数回滚至快照 #${id} 修改前的版本吗？`)) {
      return;
    }
    try {
      await api.rollbackLearning(id);
      showToast(`已将控制器参数回滚至快照 #${id} 修改前的版本。`, true);
      await loadAll(range);
      if (onRefresh) await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '回滚失败', false);
    }
  };

  const handleClearTelemetry = async () => {
    if (!window.confirm('确定要清空历史采样、指令日志与学习记录并从当前时刻重新采集真实数据吗？')) {
      return;
    }
    try {
      const res = await api.clearTelemetry();
      showToast(res.message, true);
      await loadAll(range);
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '清空失败', false);
    }
  };

  const chartData = telemetry.map((p) => {
    const d = new Date(p.ts);
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const label =
      range === 72
        ? `${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')} ${hh}:${mm}`
        : `${hh}:${mm}`;
    return {
      time: label,
      weighted_temp: p.weighted_temp,
      target_temp: p.target_temp,
      outdoor_temp: p.outdoor_temp,
      flow_temp: p.flow_temp,
      recommended_output: p.recommended_output,
    };
  });

  const latestLearn = learning[0];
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
      {toast && (
        <div
          className={`rounded-xl border px-4 py-3 text-xs ${
            toast.ok
              ? 'border-amber-500/30 bg-amber-500/10 text-amber-200'
              : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
          }`}
        >
          {toast.text}
        </div>
      )}

      {/* Gas Energy & Burn Efficiency Summary */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <Flame className="h-3.5 w-3.5 text-amber-400" />
            今日采暖耗气（0点重置）
          </div>
          <div className="mt-1.5 text-xl font-bold text-amber-300 sm:text-2xl">
            {boiler?.gas_today_kwh != null ? `${(boiler.gas_today_kwh / 10).toFixed(2)} m³` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] text-slate-500">
            {boiler?.gas_today_kwh != null
              ? `${boiler.gas_today_kwh.toFixed(1)} kWh${
                  (boiler.gas_calibration_factor ?? 1) !== 1
                    ? ` · 校准 ×${boiler.gas_calibration_factor}`
                    : ' · 可在向导页校准'
                }`
              : '等待威能统计同步'}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
          <div className="text-xs text-slate-400">昨日采暖耗气</div>
          <div className="mt-1.5 text-xl font-bold text-white sm:text-2xl">
            {boiler?.gas_yesterday_kwh != null ? `${(boiler.gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] text-slate-500">
            {boiler?.gas_yesterday_kwh != null
              ? `${boiler.gas_yesterday_kwh.toFixed(1)} kWh${dayDeltaPct !== null ? ` · 今日同比 ${dayDeltaPct >= 0 ? `+${dayDeltaPct}` : dayDeltaPct}%` : ''}`
              : '--'}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
          <div className="text-xs text-slate-400">本月累计耗气</div>
          <div className="mt-1.5 text-xl font-bold text-slate-100 sm:text-2xl">
            {boiler?.gas_monthly_kwh != null ? `${(boiler.gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] text-slate-500">
            {boiler?.gas_monthly_kwh != null ? `${boiler.gas_monthly_kwh.toFixed(0)} kWh` : '--'}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
          <div className="text-xs text-slate-400">
            {range === 'today' ? '今日采暖燃烧占比（0点起）' : `近 ${range}h 锅炉燃烧占比`}
          </div>
          <div className="mt-1.5 text-xl font-bold text-sky-300 sm:text-2xl">
            {burnPct !== null ? `${burnPct}%` : '--'}
          </div>
          <div className="mt-0.5 text-[11px] text-slate-500">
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
          <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
            <div className="text-xs text-slate-400">今日生活热水耗气</div>
            <div className="mt-1.5 text-xl font-bold text-sky-300 sm:text-2xl">
              {boiler?.dhw_gas_today_kwh != null ? `${(boiler.dhw_gas_today_kwh / 10).toFixed(2)} m³` : '--'}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              {boiler?.dhw_gas_today_kwh != null
                ? `${boiler.dhw_gas_today_kwh.toFixed(2)} kWh · ×${boiler.dhw_gas_calibration_factor ?? 1}`
                : '--'}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
            <div className="text-xs text-slate-400">昨日生活热水耗气</div>
            <div className="mt-1.5 text-xl font-bold text-white sm:text-2xl">
              {boiler?.dhw_gas_yesterday_kwh != null ? `${(boiler.dhw_gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              {boiler?.dhw_gas_yesterday_kwh != null ? `${boiler.dhw_gas_yesterday_kwh.toFixed(1)} kWh` : '--'}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
            <div className="text-xs text-slate-400">本月生活热水累计</div>
            <div className="mt-1.5 text-xl font-bold text-slate-100 sm:text-2xl">
              {boiler?.dhw_gas_monthly_kwh != null ? `${(boiler.dhw_gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              {boiler?.dhw_gas_monthly_kwh != null ? `${boiler.dhw_gas_monthly_kwh.toFixed(1)} kWh` : '--'}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-3.5 sm:p-4">
            <div className="text-xs text-slate-400">本年累计总耗气（采暖+热水）</div>
            <div className="mt-1.5 text-xl font-bold text-amber-200 sm:text-2xl">
              {boiler?.gas_yearly_kwh != null || boiler?.dhw_gas_yearly_kwh != null
                ? `${(((boiler?.gas_yearly_kwh ?? 0) + (boiler?.dhw_gas_yearly_kwh ?? 0)) / 10).toFixed(1)} m³`
                : '--'}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              {boiler?.gas_yearly_kwh != null || boiler?.dhw_gas_yearly_kwh != null
                ? `采暖 ${((boiler?.gas_yearly_kwh ?? 0) / 10).toFixed(0)} m³ · 热水 ${((boiler?.dhw_gas_yearly_kwh ?? 0) / 10).toFixed(1)} m³（${((boiler?.gas_yearly_kwh ?? 0) + (boiler?.dhw_gas_yearly_kwh ?? 0)).toFixed(0)} kWh）`
                : '--'}
            </div>
          </div>
        </div>
      )}

      {/* Tiered Gas Billing (RMB) + Manual Meter Correction + ±Savings Simulator */}
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
              <Coins className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-white">阶梯气价账单（¥）与调温省钱模拟器</h2>
              <p className="text-xs text-slate-400">
                支持自定义三档阶梯气价及人工填报真实燃气表/账单修正值，并与调温幅度联动试算省气金额。
              </p>
            </div>
          </div>
          {onSaveGasBilling && (
            <button
              type="button"
              onClick={() => setShowBillingEdit((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700"
            >
              <Sliders className="h-3.5 w-3.5" />
              {showBillingEdit ? '收起气价与修正设置' : '气价设置与实测数据修正'}
            </button>
          )}
        </div>

        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-2xl border border-slate-800 bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-400">今日总花费（采暖+热水）</div>
            <div className="mt-1 text-lg font-bold text-amber-300 sm:text-xl">
              {billingSummary?.today_total_cost_yuan != null
                ? `¥${billingSummary.today_total_cost_yuan.toFixed(2)}`
                : '--'}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-500">
              {billingSummary?.today_total_m3 != null
                ? `合计 ${billingSummary.today_total_m3.toFixed(2)} m³`
                : '等待统计同步'}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-400">昨日总花费</div>
            <div className="mt-1 text-lg font-bold text-white sm:text-xl">
              {billingSummary?.yesterday_total_cost_yuan != null
                ? `¥${billingSummary.yesterday_total_cost_yuan.toFixed(2)}`
                : '--'}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-500">
              {billingSummary?.yesterday_ch_cost_yuan != null
                ? `其中采暖约 ¥${billingSummary.yesterday_ch_cost_yuan.toFixed(2)}`
                : '--'}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-950/60 p-3">
            <div className="flex items-center justify-between text-[11px] text-slate-400">
              <span>本月累计账单</span>
              {billingSummary?.manual_calibrated && (
                <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[9px] text-emerald-300">
                  已修正校准
                </span>
              )}
            </div>
            <div className="mt-1 text-lg font-bold text-slate-100 sm:text-xl">
              {billingSummary?.month_total_cost_yuan != null
                ? `¥${billingSummary.month_total_cost_yuan.toFixed(1)}`
                : '--'}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-500">
              {billingSummary?.month_total_m3 != null
                ? `本月合计 ${billingSummary.month_total_m3.toFixed(1)} m³`
                : '--'}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-400">当前阶梯档位</div>
            <div className="mt-1 text-lg font-bold text-sky-300 sm:text-xl">
              第 {billingSummary?.active_tier ?? 1} 档 · ¥{(billingSummary?.active_price_per_m3 ?? billCfg.tier1_price).toFixed(2)}
            </div>
            <div className="mt-0.5 text-[10px] text-slate-500">
              本周期 {billingSummary?.cycle_used_m3?.toFixed(1) ?? '0.0'} m³
              {billingSummary?.next_tier_remaining_m3 != null
                ? ` · 距下档剩 ${billingSummary.next_tier_remaining_m3.toFixed(0)} m³`
                : ' · 已处最高档'}
            </div>
          </div>
        </div>

        {showBillingEdit && onSaveGasBilling && (
          <div className="mt-4 rounded-2xl border border-slate-800 bg-slate-950/70 p-4 text-xs">
            <div className="mb-3 font-medium text-slate-200">当地阶梯气价标准设置</div>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">一档单价 (¥/m³)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.1"
                  value={billCfg.tier1_price}
                  onChange={(e) => setBillCfg({ ...billCfg, tier1_price: Number(e.target.value) })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">一档年上限 (m³)</label>
                <input
                  type="number"
                  step="10"
                  min="10"
                  value={billCfg.tier1_limit_m3}
                  onChange={(e) => setBillCfg({ ...billCfg, tier1_limit_m3: Number(e.target.value) })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">二档单价 (¥/m³)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.1"
                  value={billCfg.tier2_price}
                  onChange={(e) => setBillCfg({ ...billCfg, tier2_price: Number(e.target.value) })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">二档年上限 (m³)</label>
                <input
                  type="number"
                  step="10"
                  min="20"
                  value={billCfg.tier2_limit_m3}
                  onChange={(e) => setBillCfg({ ...billCfg, tier2_limit_m3: Number(e.target.value) })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">三档单价 (¥/m³)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.1"
                  value={billCfg.tier3_price}
                  onChange={(e) => setBillCfg({ ...billCfg, tier3_price: Number(e.target.value) })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
                />
              </div>
            </div>

            <div className="mt-4 border-t border-slate-800 pt-3">
              <div className="mb-1 font-medium text-slate-200">
                实测数据手动修正（对接燃气表 / 燃气公司账单，可选）
              </div>
              <p className="mb-3 text-[11px] text-slate-400">
                若锅炉累计读数与你燃气表或账单存在差额（包含灶具等其他用气），在此填入当前真实读数作为锚点，系统会在该修正值基础上自动累加后续新增用气；留空则恢复纯锅炉自动统计。
              </p>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">本阶梯周期累计用气修正 (m³)</label>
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
                    className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-amber-300"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">本月总用气修正 (m³)</label>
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
                    className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-amber-300"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">本月账单金额直接修正 (¥)</label>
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
                    className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-amber-300"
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
                  className="rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-slate-300 hover:text-white"
                >
                  清空手动修正
                </button>
                <button
                  type="button"
                  disabled={savingBill}
                  onClick={handleSaveBilling}
                  className="rounded-xl bg-amber-500 px-4 py-1.5 font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-50"
                >
                  {savingBill ? '保存中...' : '保存气价与修正'}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Temperature Delta Savings Simulator */}
        <div className="mt-4 flex flex-col gap-3 rounded-2xl border border-slate-800/80 bg-slate-950/60 p-3.5 text-xs sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-slate-200">
                调温省钱模拟器（若全天排程微调{' '}
                <strong className={simDeltaC <= 0 ? 'text-emerald-300' : 'text-amber-300'}>
                  {simDeltaC > 0 ? `+${simDeltaC.toFixed(1)}` : simDeltaC.toFixed(1)}°C
                </strong>
                ）
              </span>
              <button
                type="button"
                onClick={() => setSimDeltaC(-0.5)}
                className="text-[11px] text-slate-400 hover:text-slate-200"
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

          <div className="shrink-0 rounded-xl border border-slate-800 bg-slate-900/90 px-3.5 py-2 text-right">
            {simSavings ? (
              <>
                <div className="text-xs font-semibold text-white">
                  未来 7 天预计{' '}
                  <span className={simSavings.weekDeltaM3 <= 0 ? 'text-emerald-400' : 'text-amber-400'}>
                    {simSavings.weekDeltaM3 <= 0
                      ? `少烧 ${Math.abs(simSavings.weekDeltaM3)} m³ · 省 ¥${Math.abs(simSavings.weekDeltaYuan)}`
                      : `多烧 +${simSavings.weekDeltaM3} m³ · 多花 ¥${simSavings.weekDeltaYuan}`}
                  </span>
                </div>
                <div className="mt-0.5 text-[11px] text-slate-400">
                  按整月推算：{simSavings.monthDeltaM3 <= 0 ? '约省' : '约多'} {Math.abs(simSavings.monthDeltaM3)} m³（
                  {simSavings.monthDeltaYuan <= 0 ? '省' : '加'} ¥{Math.abs(simSavings.monthDeltaYuan)}）
                </div>
              </>
            ) : (
              <div className="text-[11px] text-slate-400">等待完整天气与实测系数后自动计算</div>
            )}
          </div>
        </div>
      </div>

      {/* Hydronic Balance Advisor */}
      {hydronic && (
        <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-500/15 text-sky-400">
                <Wrench className="h-5 w-5" />
              </div>
              <div>
                <h2 className="text-base font-semibold text-white">暖气片水力平衡顾问（近 72h 诊断）</h2>
                <p className="text-xs text-slate-400">{hydronic.headline}</p>
              </div>
            </div>
            <span
              className={`rounded-full border px-2.5 py-1 text-[11px] font-medium ${
                hydronic.status === 'balanced'
                  ? 'border-emerald-500/30 bg-emerald-500/15 text-emerald-300'
                  : hydronic.status === 'tune_recommended'
                  ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                  : 'border-slate-700 bg-slate-800 text-slate-300'
              }`}
            >
              {hydronic.status === 'balanced'
                ? '平衡良好'
                : hydronic.status === 'tune_recommended'
                ? '建议微调阀门'
                : `待积累升温段 (${hydronic.firing_episodes}次)`}
            </span>
          </div>

          <p className="mt-3 rounded-xl border border-slate-800/80 bg-slate-950/60 px-3.5 py-2.5 text-xs leading-relaxed text-slate-300">
            {hydronic.advice}
          </p>

          {hydronic.rooms.length > 0 && (
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {hydronic.rooms.map((rm) => (
                <div
                  key={rm.room_id}
                  className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-3 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-white">{rm.name}</span>
                    <span className="text-[11px] text-slate-400">
                      均温 {rm.mean_temp != null ? `${rm.mean_temp.toFixed(1)}°C` : '--'}
                      {rm.spread_from_avg_c != null
                        ? ` (${rm.spread_from_avg_c >= 0 ? '+' : ''}${rm.spread_from_avg_c.toFixed(2)}°C)`
                        : ''}
                    </span>
                  </div>
                  <div className="mt-2 flex items-center justify-between text-[11px]">
                    <span className="text-slate-400">燃烧升温速率</span>
                    <span className="font-mono text-amber-300">
                      {rm.heating_rate_c_per_h != null
                        ? `${rm.heating_rate_c_per_h.toFixed(2)} °C/h (${rm.rate_ratio_pct ?? 100}%)`
                        : '数据不足'}
                    </span>
                  </div>
                  <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                    <div
                      className={`h-full rounded-full ${
                        (rm.rate_ratio_pct ?? 100) < 75 ? 'bg-amber-500' : 'bg-sky-400'
                      }`}
                      style={{ width: `${Math.min(100, Math.max(8, rm.rate_ratio_pct ?? 100))}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Telemetry Chart */}
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <LineChartIcon className="h-5 w-5 text-amber-400" />
            <h2 className="text-base font-semibold text-white">室内外温度、目标曲线与出水温度追踪</h2>
          </div>
          <div className="flex max-w-full flex-wrap items-center gap-2">
            <div className="flex max-w-full overflow-x-auto rounded-xl border border-slate-800 bg-slate-950 p-1 text-xs">
              {(
                [
                  { key: 'today', label: '今日 (0点起)' },
                  { key: 6, label: '近 6 小时' },
                  { key: 24, label: '近 24 小时' },
                  { key: 72, label: '近 72 小时' },
                ] as const
              ).map((opt) => (
                <button
                  key={String(opt.key)}
                  onClick={() => setRange(opt.key)}
                  className={`whitespace-nowrap rounded-lg px-2.5 py-1.5 transition sm:px-3 ${
                    range === opt.key ? 'bg-amber-500 text-slate-950 font-semibold' : 'text-slate-400 hover:text-white'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <button
              onClick={handleClearTelemetry}
              className="inline-flex items-center gap-1 rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-300 transition hover:border-rose-500/40 hover:text-rose-300"
              title="清空历史记录并从当前真实状态重新采集"
            >
              <Trash2 className="h-3.5 w-3.5" /> 清空历史重新记录
            </button>
          </div>
        </div>

        <div className="h-56 w-full sm:h-72">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData}>
              <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
              <XAxis dataKey="time" stroke="#64748b" fontSize={11} minTickGap={30} />
              <YAxis yAxisId="room" width={40} domain={['auto', 'auto']} stroke="#94a3b8" fontSize={11} unit="°C" />
              <YAxis yAxisId="flow" width={40} orientation="right" domain={[0, 75]} stroke="#f97316" fontSize={11} unit="°C" />
              <Tooltip
                contentStyle={{
                  backgroundColor: '#0f172a',
                  borderColor: '#334155',
                  borderRadius: '12px',
                  fontSize: '12px',
                }}
              />
              <Legend wrapperStyle={{ fontSize: '12px' }} />
              <Line
                yAxisId="room"
                type="monotone"
                dataKey="weighted_temp"
                name="加权室温"
                stroke="#fbbf24"
                strokeWidth={2.5}
                dot={false}
              />
              <Line
                yAxisId="room"
                type="stepAfter"
                dataKey="target_temp"
                name="目标室温"
                stroke="#34d399"
                strokeDasharray="4 4"
                strokeWidth={1.8}
                dot={false}
              />
              <Line
                yAxisId="room"
                type="monotone"
                dataKey="outdoor_temp"
                name="室外温度"
                stroke="#38bdf8"
                strokeWidth={1.6}
                dot={false}
              />
              <Line
                yAxisId="flow"
                type="monotone"
                dataKey="flow_temp"
                name="锅炉出水温度"
                stroke="#f97316"
                strokeWidth={1.6}
                dot={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Self-Learning Section */}
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
              <BrainCircuit className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-white">历史热力学辨识 & 自学习迭代调优</h2>
              <p className="text-xs text-slate-400">
                {autoApplyLearning
                  ? '当前为自动应用模式：每日自动拟合微调曲线，每次变更均可一键回滚。'
                  : '当前为人工确认模式：每日自动分析并生成参数建议，需你确认采纳后才会生效。'}
              </p>
            </div>
          </div>
          <button
            disabled={runningLearn}
            onClick={handleRunLearning}
            className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-400 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {runningLearn ? '分析拟合中...' : autoApplyLearning ? '立即执行学习复盘' : '立即生成学习建议'}
          </button>
        </div>

        {latestLearn && (
          <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div className="rounded-2xl bg-slate-950/70 p-3.5">
              <div className="text-xs text-slate-400">平均控温误差</div>
              <div className="mt-1 text-xl font-bold text-white">{latestLearn.rmse.toFixed(2)}°C</div>
              <div className="mt-0.5 text-[10px] text-slate-500">≤0.2°C 非常稳</div>
            </div>
            <div className="rounded-2xl bg-slate-950/70 p-3.5">
              <div className="text-xs text-slate-400">最高冲过头</div>
              <div className="mt-1 text-xl font-bold text-amber-300">+{latestLearn.max_overshoot.toFixed(2)}°C</div>
              <div className="mt-0.5 text-[10px] text-slate-500">暖气余热冲高值</div>
            </div>
            <div className="rounded-2xl bg-slate-950/70 p-3.5">
              <div className="text-xs text-slate-400">平均每小时点火</div>
              <div className="mt-1 text-xl font-bold text-sky-300">{latestLearn.cycles_per_hour.toFixed(2)} 次/h</div>
              <div className="mt-0.5 text-[10px] text-slate-500">&lt;2 次更护锅炉</div>
            </div>
            <div className="rounded-2xl bg-slate-950/70 p-3.5">
              <div className="text-xs text-slate-400">舒适度打分</div>
              <div className="mt-1 text-xl font-bold text-emerald-400">{latestLearn.comfort_score.toFixed(1)}</div>
              <div className="mt-0.5 text-[10px] text-slate-500">满分 100 分</div>
            </div>
            <div className="rounded-2xl bg-slate-950/70 p-3.5">
              <div className="text-xs text-slate-400">房屋散热快慢</div>
              <div className="mt-1 text-xl font-bold text-slate-200">{latestLearn.estimated_loss_u.toFixed(4)}</div>
              <div className="mt-0.5 text-[10px] text-slate-500">越小越保温</div>
            </div>
          </div>
        )}

        <div className="mt-4 space-y-2.5">
          {(showAllLearning ? learning : learning.slice(0, RECENT_LIMIT)).map((snap) => {
            const effectiveStatus = snap.status ?? (snap.applied ? 'applied' : 'pending');
            const badge = LEARN_STATUS_META[effectiveStatus] ?? LEARN_STATUS_META.pending;
            const changedItems = LEARN_PARAM_LABELS.filter(
              (item) =>
                snap.old_params[item.key] !== undefined &&
                snap.new_params[item.key] !== undefined &&
                snap.old_params[item.key] !== snap.new_params[item.key]
            );
            return (
              <div
                key={snap.id}
                className={`flex flex-wrap items-center justify-between gap-3 rounded-2xl border p-3.5 text-xs ${
                  effectiveStatus === 'pending'
                    ? 'border-amber-500/40 bg-amber-500/5'
                    : 'border-slate-800 bg-slate-950/60'
                }`}
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                      #{snap.id}
                    </span>
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${badge.cls}`}>
                      {badge.label}
                    </span>
                    <span className="text-slate-400">{new Date(snap.ts).toLocaleString()}</span>
                    <span className="text-emerald-400">舒适 {snap.comfort_score} · 节能 {snap.efficiency_score}</span>
                  </div>
                  <p className="text-slate-200">{snap.summary}</p>
                  {changedItems.length > 0 ? (
                    <div className="space-y-1 pt-0.5 text-[11px]">
                      {changedItems.map((item) => {
                        const oldV = snap.old_params[item.key];
                        const newV = snap.new_params[item.key];
                        const hint = newV > oldV ? item.upHint : item.downHint;
                        return (
                          <div key={item.key} className="flex flex-wrap items-center gap-x-2 text-amber-300">
                            <span className="font-medium">{item.label}：</span>
                            <span className="font-mono">
                              {oldV}
                              {item.unit} → {newV}
                              {item.unit}
                            </span>
                            <span className="text-slate-400">（{hint}）</span>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="text-[11px] text-slate-400">所有参数保持原样，无需调整</div>
                  )}
                </div>
                {effectiveStatus === 'pending' && (
                  <div className="flex shrink-0 items-center gap-2">
                    <button
                      onClick={() => handleApplyLearning(snap.id)}
                      className="inline-flex items-center gap-1 rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-amber-400"
                    >
                      <Check className="h-3.5 w-3.5" /> 采纳并生效
                    </button>
                    <button
                      onClick={() => handleDismissLearning(snap.id)}
                      className="inline-flex items-center gap-1 rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-300 transition hover:border-slate-500 hover:text-white"
                    >
                      <X className="h-3.5 w-3.5" /> 忽略
                    </button>
                  </div>
                )}
                {effectiveStatus === 'applied' && (
                  <button
                    onClick={() => handleRollback(snap.id)}
                    className="inline-flex shrink-0 items-center gap-1 rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-200 transition hover:border-amber-500/40 hover:text-amber-300"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> 回滚此版本
                  </button>
                )}
              </div>
            );
          })}
          {learning.length > RECENT_LIMIT && (
            <button
              type="button"
              onClick={() => setShowAllLearning((v) => !v)}
              className="w-full rounded-xl border border-slate-800 bg-slate-950/60 py-2 text-center text-xs text-slate-400 transition hover:border-slate-700 hover:text-slate-200"
            >
              {showAllLearning
                ? `收起（仅显示最近 ${RECENT_LIMIT} 条）`
                : `查看更早的 ${learning.length - RECENT_LIMIT} 条历史记录`}
            </button>
          )}
        </div>
      </div>

      {/* Action Audit Log */}
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="mb-3 flex items-center gap-2">
          <History className="h-4 w-4 text-amber-400" />
          <h3 className="text-sm font-semibold text-white">指令决策审计日志</h3>
        </div>
        <div className="max-h-64 space-y-2 overflow-y-auto pr-1 text-xs">
          {actions.length === 0 ? (
            <div className="py-6 text-center text-slate-500">暂无控制指令记录（等待下一次调节窗口）</div>
          ) : (
            actions.map((a) => (
              <div
                key={a.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/80 bg-slate-950/50 px-3 py-2"
              >
                <div className="min-w-0 break-all">
                  <span
                    className={`mr-2 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      a.applied ? 'bg-amber-500/20 text-amber-300' : 'bg-slate-800 text-slate-400'
                    }`}
                  >
                    {a.applied ? '已下发 HA' : '观察模拟'}
                  </span>
                  <span className="font-mono text-slate-200">
                    {a.service} → {a.entity_id}
                  </span>
                  <span className="ml-2 break-all text-slate-400">{JSON.stringify(a.payload)}</span>
                </div>
                <div className="text-slate-500">{new Date(a.ts).toLocaleTimeString()}</div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
