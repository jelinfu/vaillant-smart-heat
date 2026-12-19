import React from 'react';
import { BrainCircuit, Check, Play, RotateCcw, X } from 'lucide-react';
import type { LearningSnapshot } from '../../types';

interface LearningReviewPanelProps {
  learning: LearningSnapshot[];
  autoApplyLearning: boolean;
  runningLearn: boolean;
  showAllLearning: boolean;
  onToggleShowAll: () => void;
  onRunLearning: () => Promise<void>;
  onApplyLearning: (id: number) => Promise<void>;
  onDismissLearning: (id: number) => Promise<void>;
  onRollback: (id: number) => Promise<void>;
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
  pending: { label: '待你确认', cls: 'bg-amber-400/18 text-amber-300 border border-amber-300/35' },
  applied: { label: '已生效', cls: 'bg-emerald-400/15 text-emerald-300 border border-emerald-300/30' },
  no_change: { label: '无需调整', cls: 'bg-white/[0.09] text-slate-300 border border-white/[0.13]' },
  dismissed: { label: '已忽略', cls: 'bg-white/[0.08] text-slate-500 border border-white/[0.12]' },
  rolled_back: { label: '已回滚', cls: 'bg-sky-400/15 text-sky-300 border border-sky-300/30' },
};

const RECENT_LIMIT = 5;

export const LearningReviewPanel: React.FC<LearningReviewPanelProps> = ({
  learning,
  autoApplyLearning,
  runningLearn,
  showAllLearning,
  onToggleShowAll,
  onRunLearning,
  onApplyLearning,
  onDismissLearning,
  onRollback,
}) => {
  const latestLearn = learning[0];

  return (
    <div className="glass-surface rounded-[28px] p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-400/15 text-amber-400">
            <BrainCircuit className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-white">历史热力学辨识 & 自学习迭代调优</h2>
            <p className="text-xs text-slate-400">
              {autoApplyLearning
                ? '当前为自动应用模式：每日自动拟合微调曲线，每次变更均可一键回滚。'
                : '当前为人工确认模式：每日自动分析并生成参数建议，需你确认采纳后才会生效（已解耦截距与跨温区斜率学习）。'}
            </p>
          </div>
        </div>
        <button
          disabled={runningLearn}
          onClick={onRunLearning}
          className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-4 py-2 text-xs font-semibold disabled:opacity-50"
        >
          <Play className="h-3.5 w-3.5" />
          {runningLearn ? '分析拟合中...' : autoApplyLearning ? '立即执行学习复盘' : '立即生成学习建议'}
        </button>
      </div>

      {latestLearn && (
        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
          <div className="glass-well rounded-2xl p-3.5">
            <div className="text-xs text-[#E6D2BA]/70">平均控温误差</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-[#FFF9F0]">{latestLearn.rmse.toFixed(2)}°C</div>
            <div className="mt-0.5 text-[10px] text-[#D8C2AA]/58">≤0.2°C 非常稳</div>
          </div>
          <div className="glass-well rounded-2xl p-3.5">
            <div className="text-xs text-[#E6D2BA]/70">最高冲过头</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-[#FFD5A0]">+{latestLearn.max_overshoot.toFixed(2)}°C</div>
            <div className="mt-0.5 text-[10px] text-[#D8C2AA]/58">暖气余热冲高值</div>
          </div>
          <div className="glass-well rounded-2xl p-3.5">
            <div className="text-xs text-[#E6D2BA]/70">平均每小时点火</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-[#BEE4F5]">{latestLearn.cycles_per_hour.toFixed(2)} 次/h</div>
            <div className="mt-0.5 text-[10px] text-[#D8C2AA]/58">&lt;2 次更护锅炉</div>
          </div>
          <div className="glass-well rounded-2xl p-3.5">
            <div className="text-xs text-[#E6D2BA]/70">舒适度打分</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-[#A8E8CA]">{latestLearn.comfort_score.toFixed(1)}</div>
            <div className="mt-0.5 text-[10px] text-[#D8C2AA]/58">满分 100 分</div>
          </div>
          <div className="glass-well rounded-2xl p-3.5">
            <div className="text-xs text-[#E6D2BA]/70">房屋散热快慢</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-[#F5E8D8]">{latestLearn.estimated_loss_u.toFixed(4)}</div>
            <div className="mt-0.5 text-[10px] text-[#D8C2AA]/58">越小越保温</div>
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
                  ? 'border-[#ffce8c]/35 bg-amber-400/[0.07]'
                  : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40'
              }`}
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded bg-white/[0.09] px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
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
                    onClick={() => onApplyLearning(snap.id)}
                    className="inline-flex items-center gap-1 rounded-xl glass-button-primary px-3 py-1.5 text-xs font-semibold"
                  >
                    <Check className="h-3.5 w-3.5" /> 采纳并生效
                  </button>
                  <button
                    onClick={() => onDismissLearning(snap.id)}
                    className="inline-flex items-center gap-1 rounded-xl border border-white/[0.13] bg-white/[0.09] px-3 py-1.5 text-xs text-slate-300 transition hover:border-white/[0.28] hover:text-white"
                  >
                    <X className="h-3.5 w-3.5" /> 忽略
                  </button>
                </div>
              )}
              {effectiveStatus === 'applied' && (
                <button
                  onClick={() => onRollback(snap.id)}
                  className="inline-flex shrink-0 items-center gap-1 rounded-xl border border-white/[0.13] bg-white/[0.09] px-3 py-1.5 text-xs text-slate-200 transition hover:border-amber-300/35 hover:text-amber-300"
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
            onClick={onToggleShowAll}
            className="w-full rounded-xl glass-well py-2 text-center text-xs text-slate-400 transition hover:border-white/[0.13] hover:text-slate-200"
          >
            {showAllLearning
              ? `收起（仅显示最近 ${RECENT_LIMIT} 条）`
              : `查看更早的 ${learning.length - RECENT_LIMIT} 条历史记录`}
          </button>
        )}
      </div>
    </div>
  );
};
