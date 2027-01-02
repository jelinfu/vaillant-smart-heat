import React, { useEffect, useState } from 'react';
import { CheckCircle2, FlaskConical, Play } from 'lucide-react';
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
import { api } from '../../api';
import type { BoilerType, ComfortPreset, HeatingSystemProfile, ReplayReport } from '../../types';
import { formatBeijingHM } from '../../utils/time';

interface ReplaySandboxCardProps {
  profile: HeatingSystemProfile;
  onApplyProfile?: (next: HeatingSystemProfile) => Promise<void>;
}

const CURVE_INTERCEPT_MIN = 15;
const CURVE_INTERCEPT_MAX = 48;

function formatTsShort(iso: string): string {
  return formatBeijingHM(iso) ?? iso.slice(11, 16);
}

export const ReplaySandboxCard: React.FC<ReplaySandboxCardProps> = ({
  profile,
  onApplyProfile,
}) => {
  const [hours, setHours] = useState<24 | 48 | 72>(24);
  const [boilerType, setBoilerType] = useState<BoilerType>(profile.boiler_type);
  const [preset, setPreset] = useState<ComfortPreset>(profile.comfort_preset);
  const [interceptDelta, setInterceptDelta] = useState<number>(0);
  const [running, setRunning] = useState(false);
  const [applying, setApplying] = useState(false);
  const [report, setReport] = useState<ReplayReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [appliedMsg, setAppliedMsg] = useState<string | null>(null);

  useEffect(() => {
    setBoilerType(profile.boiler_type);
    setPreset(profile.comfort_preset);
    setInterceptDelta(0);
  }, [profile.boiler_type, profile.comfort_preset, profile.curve_intercept]);

  const effectiveIntercept = Number(
    Math.max(CURVE_INTERCEPT_MIN, Math.min(CURVE_INTERCEPT_MAX, profile.curve_intercept + interceptDelta)).toFixed(1)
  );

  const buildCandidate = (): HeatingSystemProfile => ({
    ...profile,
    boiler_type: boilerType,
    comfort_preset: preset,
    curve_intercept: effectiveIntercept,
  });

  const handleRun = async () => {
    setRunning(true);
    setError(null);
    setAppliedMsg(null);
    try {
      const res = await api.runReplay(hours, buildCandidate());
      setReport(res);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '回放推演失败');
    } finally {
      setRunning(false);
    }
  };

  const handleApply = async () => {
    if (!onApplyProfile) return;
    setApplying(true);
    setError(null);
    try {
      await onApplyProfile(buildCandidate());
      setAppliedMsg('已将该候选画像配置写入线上引擎。');
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '应用配置失败');
    } finally {
      setApplying(false);
    }
  };

  const chartData = (report?.series ?? []).map((pt) => ({
    time: formatTsShort(pt.ts),
    target_temp: pt.target_temp,
    baseline_indoor_temp: pt.baseline_indoor_temp,
    candidate_indoor_temp: pt.candidate_indoor_temp,
  }));

  return (
    <div className="glass-surface rounded-[28px] p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-400/15 text-indigo-300">
            <FlaskConical className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">历史闭环回放沙盒（What-If 策略推演）</h2>
            <p className="text-xs text-[#D8C2AA]/72">
              基于真实历史遥测辨识房屋热力学参数，在虚拟时钟中对比不同锅炉策略与舒适预设的启停、待机与耗气表现。
            </p>
          </div>
        </div>
        <button
          type="button"
          disabled={running}
          onClick={handleRun}
          className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-4 py-2 text-xs font-semibold disabled:opacity-50"
        >
          <Play className="h-3.5 w-3.5" />
          {running ? '闭环推演中...' : '运行历史回放对比'}
        </button>
      </div>

      {/* Controls */}
      <div className="mt-4 grid grid-cols-1 gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl glass-well p-3">
          <label className="mb-1.5 block text-[11px] text-[#D8C2AA]/72">回放历史窗口</label>
          <div className="flex gap-1.5">
            {([24, 48, 72] as const).map((h) => (
              <button
                key={h}
                type="button"
                onClick={() => setHours(h)}
                className={`glass-press flex-1 rounded-lg border px-2 py-1 font-medium tabular-nums ${
                  hours === h
                    ? 'border-[#ffce8c]/45 bg-amber-400/18 text-[#FFD5A0]'
                    : 'border-[#ffe8cc]/[0.10] bg-[#fff0dc]/[0.04] text-[#E6D2BA]'
                }`}
              >
                {h}h
              </button>
            ))}
          </div>
        </div>

        <div className="rounded-xl glass-well p-3">
          <label className="mb-1.5 block text-[11px] text-[#D8C2AA]/72">候选锅炉物理策略</label>
          <select
            value={boilerType}
            onChange={(e) => setBoilerType(e.target.value as BoilerType)}
            className="w-full rounded-lg glass-input px-2.5 py-1.5 text-xs text-[#FFF9F0]"
          >
            <option value="standard_radiator">常规炉 + 暖气片 (≥64°C)</option>
            <option value="condensing_modulating">冷凝炉 + 宽幅调制 (38–58°C)</option>
          </select>
        </div>

        <div className="rounded-xl glass-well p-3">
          <label className="mb-1.5 block text-[11px] text-[#D8C2AA]/72">候选舒适偏好预设</label>
          <select
            value={preset}
            onChange={(e) => setPreset(e.target.value as ComfortPreset)}
            className="w-full rounded-lg glass-input px-2.5 py-1.5 text-xs text-[#FFF9F0]"
          >
            <option value="eco_gentle">柔和省气</option>
            <option value="balanced">均衡舒适</option>
            <option value="fast_penetrate">强劲穿透</option>
          </select>
        </div>

        <div className="rounded-xl glass-well p-3">
          <div className="mb-1.5 flex items-center justify-between text-[11px] text-[#D8C2AA]/72">
            <label htmlFor="replay-intercept-delta">曲线截距微调 (Δ°C)</label>
            <span className="font-mono tabular-nums text-[#FFD5A0]">
              {interceptDelta > 0 ? `+${interceptDelta.toFixed(1)}` : interceptDelta.toFixed(1)}°C（→ {effectiveIntercept.toFixed(1)}°C）
            </span>
          </div>
          <input
            id="replay-intercept-delta"
            type="range"
            min={Math.max(-4, CURVE_INTERCEPT_MIN - profile.curve_intercept)}
            max={Math.min(4, CURVE_INTERCEPT_MAX - profile.curve_intercept)}
            step="0.5"
            value={Math.max(
              Math.max(-4, CURVE_INTERCEPT_MIN - profile.curve_intercept),
              Math.min(Math.min(4, CURVE_INTERCEPT_MAX - profile.curve_intercept), interceptDelta)
            )}
            onChange={(e) => setInterceptDelta(Number(e.target.value))}
            className="h-5 w-full cursor-pointer accent-amber-500"
          />
          <div className="mt-0.5 text-[10px] text-[#D8C2AA]/55 tabular-nums">
            允许范围 {CURVE_INTERCEPT_MIN}–{CURVE_INTERCEPT_MAX}°C
          </div>
        </div>
      </div>

      {error && (
        <div className="mt-3 rounded-xl border border-rose-400/35 bg-rose-500/12 px-3.5 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}
      {appliedMsg && (
        <div className="mt-3 flex items-center gap-1.5 rounded-xl border border-emerald-300/35 bg-emerald-400/12 px-3.5 py-2 text-xs text-emerald-200">
          <CheckCircle2 className="h-4 w-4" />
          {appliedMsg}
        </div>
      )}

      {report && (
        <div className="mt-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl glass-well px-3.5 py-2.5 text-xs">
            <span className="text-[#F5E8D8]">{report.summary}</span>
            <span className="text-[11px] tabular-nums text-[#D8C2AA]/72">
              辨识样本 {report.sample_count} 条 · gain {report.identified_heat_gain.toFixed(4)} · lossU{' '}
              {report.identified_loss_u.toFixed(4)}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-2.5 text-xs sm:grid-cols-5">
            <div className="rounded-xl glass-well p-3">
              <div className="text-[10px] text-[#D8C2AA]/72">30°C 零耗气待机率</div>
              <div className="mt-1 font-mono text-sm font-bold text-[#A8E8CA] tabular-nums">
                {report.baseline.standby_ratio_pct.toFixed(1)}% → {report.candidate.standby_ratio_pct.toFixed(1)}%
              </div>
            </div>
            <div className="rounded-xl glass-well p-3">
              <div className="text-[10px] text-[#D8C2AA]/72">每小时点火次数</div>
              <div className="mt-1 font-mono text-sm font-bold text-[#BEE4F5] tabular-nums">
                {report.baseline.cycles_per_hour.toFixed(2)} → {report.candidate.cycles_per_hour.toFixed(2)}
              </div>
            </div>
            <div className="rounded-xl glass-well p-3">
              <div className="text-[10px] text-[#D8C2AA]/72">&lt;64°C 短循环分钟</div>
              <div
                className={`mt-1 font-mono text-sm font-bold tabular-nums ${
                  report.candidate.sub_64c_burn_minutes === 0 ? 'text-[#A8E8CA]' : 'text-[#FFD5A0]'
                }`}
              >
                {report.baseline.sub_64c_burn_minutes.toFixed(0)} → {report.candidate.sub_64c_burn_minutes.toFixed(0)}m
              </div>
            </div>
            <div className="rounded-xl glass-well p-3">
              <div className="text-[10px] text-[#D8C2AA]/72">室温达标率</div>
              <div className="mt-1 font-mono text-sm font-bold text-[#FFD5A0] tabular-nums">
                {report.baseline.in_band_pct.toFixed(1)}% → {report.candidate.in_band_pct.toFixed(1)}%
              </div>
            </div>
            <div className="rounded-xl glass-well p-3">
              <div className="text-[10px] text-[#D8C2AA]/72">预计耗气变化</div>
              <div
                className={`mt-1 font-mono text-sm font-bold tabular-nums ${
                  report.gas_delta_pct <= 0 ? 'text-[#A8E8CA]' : 'text-[#FFD5A0]'
                }`}
              >
                {report.gas_delta_pct > 0 ? '+' : ''}
                {report.gas_delta_pct.toFixed(1)}%
              </div>
            </div>
          </div>

          {chartData.length > 0 && (
            <div className="smartheat-chart h-56 w-full sm:h-64">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,236,210,0.08)" />
                  <XAxis dataKey="time" stroke="rgba(232,212,190,0.56)" fontSize={11} minTickGap={28} />
                  <YAxis width={40} domain={['auto', 'auto']} stroke="rgba(238,220,200,0.68)" fontSize={11} unit="°C" />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: '11px' }} />
                  <Line
                    type="stepAfter"
                    dataKey="target_temp"
                    name="目标室温"
                    stroke="#34d399"
                    strokeDasharray="4 4"
                    strokeWidth={1.6}
                    dot={false}
                  />
                  <Line
                    type="monotone"
                    dataKey="baseline_indoor_temp"
                    name="基线策略室温"
                    stroke="#B8A38E"
                    strokeWidth={1.8}
                    dot={false}
                  />
                  <Line
                    type="monotone"
                    dataKey="candidate_indoor_temp"
                    name="候选策略室温"
                    stroke="#fbbf24"
                    strokeWidth={2.4}
                    dot={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}

          {onApplyProfile && (
            <div className="flex justify-end">
              <button
                type="button"
                disabled={applying}
                onClick={handleApply}
                className="glass-press inline-flex items-center gap-1.5 rounded-xl border border-amber-300/40 bg-amber-400/16 px-4 py-2 text-xs font-semibold text-[#FFD5A0] transition-colors duration-150 hover:bg-amber-400/26 disabled:opacity-50"
              >
                <CheckCircle2 className="h-4 w-4" />
                {applying ? '正在应用...' : '应用此画像配置'}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
