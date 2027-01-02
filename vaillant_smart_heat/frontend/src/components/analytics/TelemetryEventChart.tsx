import React, { useMemo, useState } from 'react';
import { LineChart as LineChartIcon, Trash2 } from 'lucide-react';
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { TelemetryPoint } from '../../types';
import { formatBeijingHM, formatBeijingMMDDHM } from '../../utils/time';

interface TelemetryEventChartProps {
  telemetry: TelemetryPoint[];
  range: 'today' | 6 | 24 | 72;
  onChangeRange: (r: 'today' | 6 | 24 | 72) => void;
  onClearTelemetry: () => void;
}

interface ChartPoint {
  keyTs: string;
  label: string;
  weighted_temp: number | null;
  target_temp: number | null;
  outdoor_temp: number | null;
  flow_temp: number | null;
  dhw_active: boolean;
  eco_active: boolean;
  boiler_burning: boolean;
}

function buildContiguousRanges(
  points: ChartPoint[],
  predicate: (pt: ChartPoint) => boolean
): { x1: string; x2: string }[] {
  const ranges: { x1: string; x2: string }[] = [];
  let startIdx: number | null = null;
  for (let i = 0; i < points.length; i += 1) {
    const active = predicate(points[i]);
    if (active && startIdx === null) {
      startIdx = i;
    } else if (!active && startIdx !== null) {
      ranges.push({
        x1: points[startIdx].keyTs,
        x2: points[Math.min(points.length - 1, i)].keyTs,
      });
      startIdx = null;
    }
  }
  if (startIdx !== null && points.length > 0) {
    ranges.push({
      x1: points[startIdx].keyTs,
      x2: points[points.length - 1].keyTs,
    });
  }
  return ranges;
}

export const TelemetryEventChart: React.FC<TelemetryEventChartProps> = ({
  telemetry,
  range,
  onChangeRange,
  onClearTelemetry,
}) => {
  const [showDhwLayer, setShowDhwLayer] = useState(true);
  const [showEcoLayer, setShowEcoLayer] = useState(true);
  const [showBurnLayer, setShowBurnLayer] = useState(true);

  const chartData = useMemo<ChartPoint[]>(
    () =>
      telemetry.map((p, idx) => {
        const label =
          range === 72
            ? formatBeijingMMDDHM(p.ts)
            : formatBeijingHM(p.ts) ?? p.ts.slice(11, 16);
        return {
          keyTs: `${p.ts}#${p.id ?? idx}`,
          label,
          weighted_temp: p.weighted_temp,
          target_temp: p.target_temp,
          outdoor_temp: p.outdoor_temp,
          flow_temp: p.flow_temp,
          dhw_active: Boolean(p.dhw_active),
          eco_active: p.occupancy_mode === 'away_eco' || p.commute_state === 'eco_active',
          boiler_burning: Boolean(p.boiler_burning),
        };
      }),
    [telemetry, range]
  );

  const labelByKey = useMemo(() => {
    const map = new Map<string, string>();
    for (const pt of chartData) {
      map.set(pt.keyTs, pt.label);
    }
    return map;
  }, [chartData]);

  const dhwRanges = useMemo(
    () => (showDhwLayer ? buildContiguousRanges(chartData, (pt) => pt.dhw_active) : []),
    [chartData, showDhwLayer]
  );
  const ecoRanges = useMemo(
    () => (showEcoLayer ? buildContiguousRanges(chartData, (pt) => pt.eco_active) : []),
    [chartData, showEcoLayer]
  );
  const burnRanges = useMemo(
    () => (showBurnLayer ? buildContiguousRanges(chartData, (pt) => pt.boiler_burning) : []),
    [chartData, showBurnLayer]
  );

  const formatTick = (key: string) => labelByKey.get(key) ?? key.split('#')[0].slice(11, 16);

  return (
    <div className="glass-surface rounded-[28px] p-4 sm:p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <LineChartIcon className="h-5 w-5 text-amber-400" />
          <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">室内外温度、目标曲线与出水温度追踪</h2>
        </div>
        <div className="flex max-w-full flex-wrap items-center gap-2">
          <div className="flex max-w-full overflow-x-auto rounded-xl glass-well p-1 text-xs">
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
                type="button"
                aria-pressed={range === opt.key}
                onClick={() => onChangeRange(opt.key)}
                className={`glass-press whitespace-nowrap rounded-lg px-2.5 py-1.5 sm:px-3 ${
                  range === opt.key ? 'glass-button-primary font-semibold' : 'text-[#E6D2BA]/75 hover:bg-white/[0.06] hover:text-[#FFF9F0]'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={onClearTelemetry}
            className="glass-button inline-flex items-center gap-1 rounded-xl px-3 py-1.5 text-xs text-[#E6D2BA] hover:border-rose-400/35 hover:text-rose-300"
            title="清空历史记录并从当前真实状态重新采集"
          >
            <Trash2 className="h-3.5 w-3.5" /> 清空历史重新记录
          </button>
        </div>
      </div>

      {/* Event Overlay Layer Toggles (instant switch) */}
      <div className="mb-3 flex flex-wrap items-center gap-2 text-[11px]">
        <span className="text-[#D8C2AA]/72">事件底色图层：</span>
        <button
          type="button"
          aria-pressed={showBurnLayer}
          onClick={() => setShowBurnLayer((v) => !v)}
          className={`glass-press inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 ${
            showBurnLayer
              ? 'border-amber-300/35 bg-amber-400/15 text-[#FFE1B3]'
              : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/45 text-[#D8C2AA]/65'
          }`}
        >
          <span className="h-2 w-2 rounded-sm bg-amber-400/70" /> 采暖燃烧
        </button>
        <button
          type="button"
          aria-pressed={showDhwLayer}
          onClick={() => setShowDhwLayer((v) => !v)}
          className={`glass-press inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 ${
            showDhwLayer
              ? 'border-sky-200/35 bg-sky-400/15 text-[#BEE4F5]'
              : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/45 text-[#D8C2AA]/65'
          }`}
        >
          <span className="h-2 w-2 rounded-sm bg-sky-400/75" /> 生活热水洗浴
        </button>
        <button
          type="button"
          aria-pressed={showEcoLayer}
          onClick={() => setShowEcoLayer((v) => !v)}
          className={`glass-press inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 ${
            showEcoLayer
              ? 'border-[#91e0bc]/35 bg-emerald-400/15 text-[#A8E8CA]'
              : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/45 text-[#D8C2AA]/65'
          }`}
        >
          <span className="h-2 w-2 rounded-sm bg-emerald-400/75" /> 离家温和节能
        </button>
      </div>

      <div className="smartheat-chart h-56 w-full sm:h-72">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={chartData}>
            <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,236,210,0.08)" />
            <XAxis
              dataKey="keyTs"
              tickFormatter={formatTick}
              stroke="rgba(232,212,190,0.56)"
              fontSize={11}
              minTickGap={30}
            />
            <YAxis yAxisId="room" width={40} domain={['auto', 'auto']} stroke="rgba(238,220,200,0.68)" fontSize={11} unit="°C" />
            <YAxis yAxisId="flow" width={40} orientation="right" domain={[0, 75]} stroke="#EE943E" fontSize={11} unit="°C" />
            {ecoRanges.map((r) => (
              <ReferenceArea
                key={`eco-${r.x1}-${r.x2}`}
                yAxisId="room"
                x1={r.x1}
                x2={r.x2}
                fill="#10b981"
                fillOpacity={0.11}
                ifOverflow="extendDomain"
              />
            ))}
            {burnRanges.map((r) => (
              <ReferenceArea
                key={`burn-${r.x1}-${r.x2}`}
                yAxisId="room"
                x1={r.x1}
                x2={r.x2}
                fill="#f59e0b"
                fillOpacity={0.10}
                ifOverflow="extendDomain"
              />
            ))}
            {dhwRanges.map((r) => (
              <ReferenceArea
                key={`dhw-${r.x1}-${r.x2}`}
                yAxisId="room"
                x1={r.x1}
                x2={r.x2}
                fill="#38bdf8"
                fillOpacity={0.15}
                ifOverflow="extendDomain"
              />
            ))}
            <Tooltip labelFormatter={(val) => formatTick(String(val))} />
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
  );
};
