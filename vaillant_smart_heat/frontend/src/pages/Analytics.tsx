import React, { useEffect, useState } from 'react';
import {
  BrainCircuit,
  Check,
  Flame,
  History,
  LineChart as LineChartIcon,
  Play,
  RotateCcw,
  Trash2,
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
import type { ControlActionLog, ControlSnapshot, LearningSnapshot, TelemetryPoint } from '../types';

interface AnalyticsProps {
  snapshot?: ControlSnapshot | null;
  autoApplyLearning?: boolean;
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

export const Analytics: React.FC<AnalyticsProps> = ({
  snapshot,
  autoApplyLearning = false,
  onRefresh,
}) => {
  const [range, setRange] = useState<'today' | 6 | 24 | 72>('today');
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [learning, setLearning] = useState<LearningSnapshot[]>([]);
  const [actions, setActions] = useState<ControlActionLog[]>([]);
  const [runningLearn, setRunningLearn] = useState(false);
  const [showAllLearning, setShowAllLearning] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);
  const RECENT_LIMIT = 5;

  const showToast = (text: string, ok = true) => setToast({ ok, text });

  const loadAll = async (r = range) => {
    const [telResp, learnList, actResp] = await Promise.all([
      r === 'today' ? api.getTelemetry(24, 'today') : api.getTelemetry(r, 'rolling'),
      api.getLearningHistory(),
      api.getActions(30),
    ]);
    setTelemetry(telResp.items);
    setLearning(learnList);
    setActions(actResp.items);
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
  const burningCount = telemetry.filter((p) => p.boiler_burning).length;
  const burnPct = telemetry.length > 0 ? Math.round((burningCount / telemetry.length) * 100) : null;
  const dayDeltaPct =
    boiler?.gas_today_kwh != null && boiler?.gas_yesterday_kwh != null && boiler.gas_yesterday_kwh > 0
      ? Math.round(((boiler.gas_today_kwh - boiler.gas_yesterday_kwh) / boiler.gas_yesterday_kwh) * 100)
      : null;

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
