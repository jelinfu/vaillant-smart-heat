import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Calendar, CalendarClock, Flame, Home, Minus, Plus, RefreshCw, Save, Snowflake, Trash2 } from 'lucide-react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api } from '../api';
import type {
  CommuteEcoStatus,
  ControllerParams,
  EntityCandidate,
  GasBillingSummary,
  RoomSensorConfig,
  ScheduleBlock,
  WeatherForecastResponse,
  WorkCalendarConfig,
} from '../types';

interface ScheduleProps {
  schedules: ScheduleBlock[];
  rooms: RoomSensorConfig[];
  warmupRate?: number;
  outdoorTemp?: number | null;
  params?: ControllerParams;
  thermalModel?: { heat_gain: number; loss_u: number };
  gasBillingSummary?: GasBillingSummary;
  workCalendar?: WorkCalendarConfig;
  commuteStatus?: CommuteEcoStatus;
  onSave: (schedules: ScheduleBlock[]) => Promise<void>;
  onSaveWorkCalendar?: (wc: WorkCalendarConfig) => Promise<void>;
  onSyncWorkCalendar?: () => Promise<void>;
}

const DAY_NAMES = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function parseHHMM(hhmm: string): number {
  const [h, m] = hhmm.split(':').map(Number);
  return (h || 0) * 60 + (m || 0);
}

function blockMatches(blk: ScheduleBlock, nowMin: number): boolean {
  const s = parseHHMM(blk.start_time);
  const e = parseHHMM(blk.end_time);
  if (s <= e) return nowMin >= s && nowMin < e;
  return nowMin >= s || nowMin < e;
}

function build24hPreview(
  schedules: ScheduleBlock[],
  warmupRate: number,
  outdoorHigh: number,
  outdoorLow: number,
  heatGain: number,
  lossU: number,
  params?: ControllerParams
) {
  if (!schedules.length) return [];
  const baseRows: { time: string; target: number; phase: string; outT: number }[] = [];
  const outMid = (outdoorHigh + outdoorLow) / 2;
  const outAmp = Math.max(0, (outdoorHigh - outdoorLow) / 2);
  const outdoor = outMid;
  const coldFactor = Math.max(0.85, Math.min(1.45, 1.0 + Math.max(0, (10.0 - outdoor) * 0.025)));
  const effRate = Math.max(0.35, warmupRate / coldFactor);

  for (let m = 0; m < 1440; m += 15) {
    const active = schedules.find((b) => blockMatches(b, m)) ?? schedules[0];
    let target = active.target_temp;
    let phase = '恒温';

    // Find next distinct block within 24h
    let nextBlk: ScheduleBlock | null = null;
    let minsToNext = 9999;
    for (const blk of schedules) {
      if (blk.id === active.id) continue;
      const sm = parseHHMM(blk.start_time);
      let diff = sm - m;
      if (diff <= 0) diff += 1440;
      if (diff < minsToNext) {
        minsToNext = diff;
        nextBlk = blk;
      }
    }

    let handled = false;
    if (nextBlk) {
      const maxPre = nextBlk.max_preheat_minutes ?? 120;
      if (nextBlk.preheat_enabled && nextBlk.target_temp > active.target_temp && minsToNext <= maxPre) {
        const deficit = nextBlk.target_temp - active.target_temp;
        const reqMin = Math.min(maxPre, Math.max(15, Math.ceil((deficit / effRate) * 60) + 10));
        if (minsToNext <= reqMin) {
          const p = 1 - minsToNext / Math.max(1, reqMin);
          target = Number((active.target_temp + deficit * p).toFixed(2));
          phase = '智能预升温';
          handled = true;
        }
      }
      const coastMin = nextBlk.early_coast_minutes ?? 0;
      const nextRampDown = nextBlk.ramp_down_minutes ?? 0;
      if (!handled && nextBlk.target_temp < active.target_temp && coastMin > 0 && minsToNext <= coastMin) {
        const coastElapsed = coastMin - minsToNext;
        const drop =
          nextRampDown > 0
            ? (active.target_temp - nextBlk.target_temp) * (coastElapsed / Math.max(1, coastMin + nextRampDown))
            : Math.min(0.4, active.target_temp - nextBlk.target_temp) * (1 - minsToNext / Math.max(1, coastMin));
        target = Number((active.target_temp - drop).toFixed(2));
        phase = '余热滑行';
        handled = true;
      }
    }

    const rampDown = active.ramp_down_minutes ?? 0;
    if (!handled && rampDown > 0) {
      const prevBlk =
        schedules.find((b) => b.id !== active.id && b.end_time === active.start_time) ??
        schedules.find((b) => b.id !== active.id);
      if (prevBlk && prevBlk.target_temp > active.target_temp) {
        const startM = parseHHMM(active.start_time);
        const elapsed = (m - startM + 1440) % 1440;
        if (elapsed >= 0 && elapsed < rampDown) {
          const coastOffset = active.early_coast_minutes ?? 0;
          const p = (coastOffset + elapsed) / Math.max(1, coastOffset + rampDown);
          target = Number((prevBlk.target_temp - (prevBlk.target_temp - active.target_temp) * p).toFixed(2));
          phase = '平滑降温';
        }
      }
    }

    const hh = String(Math.floor(m / 60)).padStart(2, '0');
    const mm = String(m % 60).padStart(2, '0');
    const hour = m / 60;
    const outT = outMid + outAmp * Math.sin(((hour - 9) * Math.PI) / 12);
    baseRows.push({ time: `${hh}:${mm}`, target, phase, outT: Number(outT.toFixed(1)) });
  }

  // 2-pass closed-loop RC digital twin simulation (dt = 0.25h per 15-min slot)
  const hyst = params?.hysteresis_c ?? 0.3;
  const kp = params?.kp ?? 3.2;
  const slope = params?.curve_slope ?? 1.15;
  const intercept = params?.curve_intercept ?? 24.0;
  const minFlow = params?.min_flow_temp ?? 36.0;
  const maxFlow = params?.max_flow_temp ?? 65.0;
  const g = Math.max(0.015, Math.min(0.12, heatGain || 0.042));
  const u = Math.max(0.008, Math.min(0.08, lossU || 0.028));

  let tSim = baseRows[0]?.target ?? 20.0;
  let hold = false;
  const simTemps: number[] = new Array(baseRows.length).fill(tSim);

  for (let pass = 0; pass < 2; pass += 1) {
    for (let i = 0; i < baseRows.length; i += 1) {
      const row = baseRows[i];
      if (tSim >= row.target + hyst) hold = true;
      else if (tSim <= row.target - Math.min(0.15, hyst)) hold = false;

      if (pass === 1) {
        simTemps[i] = Number(tSim.toFixed(2));
      }
      const err = row.target - tSim;
      const ff = intercept + slope * Math.max(0, row.target - row.outT) * 1.45;
      const flow = hold ? row.outT : Math.max(minFlow, Math.min(maxFlow, ff + kp * err));
      const dT = (hold ? 0 : g * Math.max(0, flow - tSim)) - u * Math.max(0, tSim - row.outT);
      tSim = tSim + dT * 0.25;
    }
  }

  return baseRows.map((row, i) => ({ ...row, simTemp: simTemps[i] }));
}

function computeRoomShares(blk: ScheduleBlock, activeRooms: RoomSensorConfig[]): Record<string, number> {
  const shares: Record<string, number> = {};
  if (!activeRooms.length) return shares;
  const raws = activeRooms.map((r) => Math.max(0, Number(blk.room_weights[r.id] ?? r.default_weight) || 0));
  const total = raws.reduce((a, b) => a + b, 0);
  if (total <= 0) {
    activeRooms.forEach((r) => {
      shares[r.id] = 0;
    });
    return shares;
  }
  const exacts = raws.map((v) => (v / total) * 100);
  const floors = exacts.map((v) => Math.floor(v));
  let rem = 100 - floors.reduce((a, b) => a + b, 0);
  const order = exacts
    .map((v, idx) => ({ idx, frac: v - floors[idx] }))
    .sort((a, b) => b.frac - a.frac);
  for (let i = 0; i < rem && i < order.length; i += 1) {
    floors[order[i].idx] += 1;
  }
  activeRooms.forEach((r, idx) => {
    shares[r.id] = floors[idx];
  });
  return shares;
}

const DEFAULT_WORK_CALENDAR: WorkCalendarConfig = {
  enabled: false,
  ics_url: '',
  work_keywords: '班,值班',
  leave_early_minutes: 60,
  commute_minutes: 35,
  eco_target_temp: 20.0,
  away_mode_scope: 'shift_only',
  home_occupancy_entity: null,
  arrival_boost_minutes: 20,
  arrival_boost_delta_c: 4.0,
};

export const Schedule: React.FC<ScheduleProps> = ({
  schedules,
  rooms,
  warmupRate = 1.2,
  outdoorTemp,
  params,
  thermalModel,
  gasBillingSummary,
  workCalendar,
  commuteStatus,
  onSave,
  onSaveWorkCalendar,
  onSyncWorkCalendar,
}) => {
  const activeRooms = rooms.filter((r) => r.enabled);
  const [items, setItems] = useState<ScheduleBlock[]>(() => structuredClone(schedules));
  const lastServerJsonRef = useRef<string>(JSON.stringify(schedules));
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const [forecast, setForecast] = useState<WeatherForecastResponse | null>(null);
  const [calCfg, setCalCfg] = useState<WorkCalendarConfig>(
    () => workCalendar ?? DEFAULT_WORK_CALENDAR
  );
  const lastServerCalRef = useRef<string>(JSON.stringify(workCalendar ?? DEFAULT_WORK_CALENDAR));
  const [occCandidates, setOccCandidates] = useState<EntityCandidate[]>([]);
  const [calSaving, setCalSaving] = useState(false);
  const [calSyncing, setCalSyncing] = useState(false);
  const [calMsg, setCalMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    const incoming = JSON.stringify(schedules);
    if (incoming !== lastServerJsonRef.current) {
      lastServerJsonRef.current = incoming;
      setItems(structuredClone(schedules));
    }
  }, [schedules]);

  useEffect(() => {
    if (!workCalendar) return;
    const incoming = JSON.stringify(workCalendar);
    if (incoming !== lastServerCalRef.current) {
      lastServerCalRef.current = incoming;
      setCalCfg(workCalendar);
    }
  }, [workCalendar]);

  useEffect(() => {
    api.getWeatherForecast().then(setForecast).catch(() => {});
    api.scanEntities().then((d) => setOccCandidates(d.occupancy_candidates ?? [])).catch(() => {});
  }, []);

  const tomorrowFc = forecast?.available ? forecast.days[1] ?? forecast.days[0] : undefined;
  const outHigh = tomorrowFc?.temp_high ?? (outdoorTemp != null ? outdoorTemp + 2.5 : 8.0);
  const outLow = tomorrowFc?.temp_low ?? (outdoorTemp != null ? outdoorTemp - 2.5 : 2.0);
  const outMean = tomorrowFc?.temp_mean ?? (outdoorTemp ?? (outHigh + outLow) / 2);

  const isDirty = useMemo(() => JSON.stringify(items) !== lastServerJsonRef.current, [items]);
  const calDirty = useMemo(() => JSON.stringify(calCfg) !== lastServerCalRef.current, [calCfg]);
  const previewData = useMemo(
    () =>
      build24hPreview(
        items,
        warmupRate,
        outHigh,
        outLow,
        thermalModel?.heat_gain ?? 0.042,
        thermalModel?.loss_u ?? 0.028,
        params
      ),
    [items, warmupRate, outHigh, outLow, thermalModel?.heat_gain, thermalModel?.loss_u, params]
  );

  const estTomorrowGas = useMemo(() => {
    if (!previewData.length || forecast?.gas_k_m3_per_cday == null) return null;
    const avgTarget = previewData.reduce((s, p) => s + p.target, 0) / previewData.length;
    const m3 = Math.max(0, forecast.gas_k_m3_per_cday * Math.max(0, avgTarget - outMean));
    const price = gasBillingSummary?.active_price_per_m3 ?? 3.3;
    return { m3: Number(m3.toFixed(2)), yuan: Number((m3 * price).toFixed(1)) };
  }, [previewData, forecast?.gas_k_m3_per_cday, outMean, gasBillingSummary?.active_price_per_m3]);

  const addBlock = () => {
    const weights: Record<string, number> = {};
    activeRooms.forEach((r) => {
      weights[r.id] = r.default_weight;
    });
    setItems((prev) => [
      ...prev,
      {
        id: `block_${Date.now()}`,
        name: '新增供暖时段',
        days: [0, 1, 2, 3, 4, 5, 6],
        start_time: '18:00',
        end_time: '22:30',
        target_temp: 21.0,
        room_weights: weights,
        preheat_enabled: false,
        max_preheat_minutes: 90,
        ramp_down_minutes: 0,
        early_coast_minutes: 20,
      },
    ]);
  };

  const removeBlock = (blk: ScheduleBlock) => {
    if (items.length <= 1) return;
    if (!window.confirm(`确定删除时段「${blk.name}」吗？`)) {
      return;
    }
    setItems((prev) => prev.filter((b) => b.id !== blk.id));
  };

  const updateBlock = (id: string, patch: Partial<ScheduleBlock>) => {
    setItems((prev) => prev.map((b) => (b.id === id ? { ...b, ...patch } : b)));
  };

  const updateLinkedRoomWeight = (blk: ScheduleBlock, changedId: string, targetPct: number) => {
    if (activeRooms.length === 0) return;
    if (activeRooms.length === 1) {
      updateBlock(blk.id, { room_weights: { ...blk.room_weights, [changedId]: 1 } });
      return;
    }

    const currentShares = computeRoomShares(blk, activeRooms);
    const newPct = Math.max(0, Math.min(100, Math.round(targetPct)));
    const remaining = 100 - newPct;
    const others = activeRooms.filter((r) => r.id !== changedId);

    // Prefer balancing across rooms that already participate (>0%) so 0% reference sensors stay 0%
    let pool = others.filter((r) => (currentShares[r.id] ?? 0) > 0);
    let basis = pool.map((r) => currentShares[r.id] ?? 0);
    if (pool.length === 0) {
      pool = others.filter((r) => r.default_weight > 0);
      basis = pool.map((r) => r.default_weight);
    }
    if (pool.length === 0) {
      pool = others;
      basis = others.map(() => 1);
    }

    const nextShares: Record<string, number> = { ...currentShares, [changedId]: newPct };
    others.forEach((r) => {
      nextShares[r.id] = 0;
    });

    const basisSum = basis.reduce((a, b) => a + b, 0);
    if (remaining > 0 && pool.length > 0 && basisSum > 0) {
      const exacts = basis.map((v) => (v / basisSum) * remaining);
      const floors = exacts.map((v) => Math.floor(v));
      let rem = remaining - floors.reduce((a, b) => a + b, 0);
      const order = exacts
        .map((v, idx) => ({ idx, frac: v - floors[idx] }))
        .sort((a, b) => b.frac - a.frac);
      for (let i = 0; i < rem && i < order.length; i += 1) {
        floors[order[i].idx] += 1;
      }
      pool.forEach((r, idx) => {
        nextShares[r.id] = floors[idx];
      });
    }

    const nextWeights: Record<string, number> = { ...blk.room_weights };
    activeRooms.forEach((r) => {
      nextWeights[r.id] = Number(((nextShares[r.id] ?? 0) / 100).toFixed(2));
    });
    updateBlock(blk.id, { room_weights: nextWeights });
  };

  const toggleDay = (block: ScheduleBlock, day: number) => {
    const exists = block.days.includes(day);
    const next = exists ? block.days.filter((d) => d !== day) : [...block.days, day].sort();
    updateBlock(block.id, { days: next });
  };

  const handleSave = async () => {
    setSaving(true);
    setMessage(null);
    try {
      await onSave(items);
      lastServerJsonRef.current = JSON.stringify(items);
      setMessage({ ok: true, text: '时段排程、预升温/降温斜坡与房间权重已保存并生效。' });
    } catch (e: unknown) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : '保存失败' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-900/90 p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
            <CalendarClock className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-white">多时段供暖排程 · 预升温与平滑降温</h2>
            <p className="text-xs text-slate-400">
              支持早间「准时达温预升温」（按室温差与室外气温自动算提前启动时间）及夜间「平滑降温 + 余热滑行」。
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={addBlock}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-700"
          >
            <Plus className="h-4 w-4" /> 添加时段
          </button>
          <button
            disabled={saving}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-400 disabled:opacity-50"
          >
            <Save className="h-4 w-4" /> {saving ? '保存中...' : isDirty ? '保存全部排程 (未保存)' : '保存全部排程'}
          </button>
        </div>
      </div>

      {message && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs ${
            message.ok
              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
              : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
          }`}
        >
          {message.text}
        </div>
      )}

      {/* 24h Digital Twin Target & Simulated Indoor Curve */}
      {previewData.length > 0 && (
        <div className="rounded-2xl border border-slate-800 bg-slate-900/80 p-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-slate-200">
              24小时数字孪生推演 · 目标曲线与预计真实室温（明日预报 {Math.round(outLow)}~{Math.round(outHigh)}°C）
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {estTomorrowGas && (
                <span className="rounded-full border border-amber-500/30 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-300">
                  按当前排程明日预计采暖 ≈ {estTomorrowGas.m3.toFixed(1)} m³（≈ ¥{estTomorrowGas.yuan}）
                </span>
              )}
              <span className="text-slate-400">修改下方时段实时重算模拟室温与用气</span>
            </div>
          </div>
          <div className="h-48 w-full sm:h-52">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={previewData}>
                <defs>
                  <linearGradient id="targetSlopeFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#f59e0b" stopOpacity={0.3} />
                    <stop offset="95%" stopColor="#f59e0b" stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="time" stroke="#64748b" fontSize={11} minTickGap={28} />
                <YAxis width={40} domain={['dataMin - 0.5', 'dataMax + 0.5']} stroke="#94a3b8" fontSize={11} unit="°C" />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#0f172a',
                    borderColor: '#334155',
                    borderRadius: '10px',
                    fontSize: '12px',
                  }}
                />
                <Legend wrapperStyle={{ fontSize: '11px' }} />
                <Area
                  type="monotone"
                  dataKey="target"
                  name="目标室温"
                  stroke="#fbbf24"
                  strokeWidth={2}
                  fill="url(#targetSlopeFill)"
                />
                <Line
                  type="monotone"
                  dataKey="simTemp"
                  name="预计真实室温"
                  stroke="#38bdf8"
                  strokeDasharray="5 4"
                  strokeWidth={2}
                  dot={false}
                />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

      <div className="space-y-4">
        {items.map((blk) => {
          const roomShares = computeRoomShares(blk, activeRooms);
          return (
            <div key={blk.id} className="rounded-2xl border border-slate-800 bg-slate-900/80 p-4 sm:p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <input
                  value={blk.name}
                  onChange={(e) => updateBlock(blk.id, { name: e.target.value })}
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm font-semibold text-white focus:border-amber-500 focus:outline-none sm:w-auto sm:min-w-[220px]"
                />

                <div className="flex flex-wrap items-center gap-3">
                  <div className="flex items-center gap-1.5 text-xs text-slate-300">
                    <span>开始</span>
                    <input
                      type="time"
                      value={blk.start_time}
                      onChange={(e) => updateBlock(blk.id, { start_time: e.target.value })}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                    />
                    <span>结束</span>
                    <input
                      type="time"
                      value={blk.end_time}
                      onChange={(e) => updateBlock(blk.id, { end_time: e.target.value })}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                    />
                  </div>

                  <div className="flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-950 px-2.5 py-1">
                    <span className="text-xs text-slate-400">目标室温</span>
                    <button
                      type="button"
                      disabled={blk.target_temp <= 12}
                      onClick={() =>
                        updateBlock(blk.id, {
                          target_temp: Math.max(12, Number((blk.target_temp - 0.1).toFixed(1))),
                        })
                      }
                      className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-700 bg-slate-800 text-slate-200 hover:border-amber-500/50 disabled:opacity-40"
                      title="降温 0.1°C"
                    >
                      <Minus className="h-3 w-3" />
                    </button>
                    <input
                      type="number"
                      step="0.1"
                      min="12"
                      max="28"
                      value={blk.target_temp}
                      onChange={(e) => {
                        const v = Number(e.target.value);
                        if (Number.isFinite(v)) {
                          updateBlock(blk.id, { target_temp: Math.min(28, Math.max(12, v)) });
                        }
                      }}
                      className="w-14 bg-transparent text-center text-sm font-bold text-amber-400 focus:outline-none"
                    />
                    <button
                      type="button"
                      disabled={blk.target_temp >= 28}
                      onClick={() =>
                        updateBlock(blk.id, {
                          target_temp: Math.min(28, Number((blk.target_temp + 0.1).toFixed(1))),
                        })
                      }
                      className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-700 bg-slate-800 text-slate-200 hover:border-amber-500/50 disabled:opacity-40"
                      title="升温 0.1°C"
                    >
                      <Plus className="h-3 w-3" />
                    </button>
                    <span className="text-xs text-slate-400">°C</span>
                  </div>

                  <button
                    type="button"
                    disabled={items.length <= 1}
                    onClick={() => removeBlock(blk)}
                    className="rounded-lg p-2 text-slate-400 transition hover:bg-rose-500/15 hover:text-rose-400 disabled:opacity-30"
                    title={items.length <= 1 ? '至少保留一个供暖时段' : '删除该时段'}
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>

              {/* Days selector */}
              <div className="mt-4 flex flex-wrap gap-1.5">
                {DAY_NAMES.map((dn, idx) => {
                  const active = blk.days.includes(idx);
                  return (
                    <button
                      key={dn}
                      onClick={() => toggleDay(blk, idx)}
                      className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                        active
                          ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40'
                          : 'bg-slate-950 text-slate-500 border border-slate-800 hover:text-slate-300'
                      }`}
                    >
                      {dn}
                    </button>
                  );
                })}
              </div>

              {/* Smart Pre-Heat & Smooth Ramp-Down Controls */}
              <div className="mt-4 grid grid-cols-1 gap-3 rounded-xl border border-slate-800/80 bg-slate-950/60 p-3 text-xs sm:grid-cols-3">
                <div className="flex items-center justify-between gap-2">
                  <label className="flex cursor-pointer items-center gap-2 text-slate-200">
                    <input
                      type="checkbox"
                      checked={Boolean(blk.preheat_enabled)}
                      onChange={(e) => updateBlock(blk.id, { preheat_enabled: e.target.checked })}
                      className="h-4 w-4 accent-amber-500"
                    />
                    <span className="flex items-center gap-1">
                      <Flame className="h-3.5 w-3.5 text-amber-400" />
                      准时达温预升温
                    </span>
                  </label>
                  <div className="flex items-center gap-1">
                    <span className="text-[11px] text-slate-400">最多提前</span>
                    <input
                      type="number"
                      min="0"
                      max="240"
                      step="15"
                      disabled={!blk.preheat_enabled}
                      value={blk.max_preheat_minutes ?? 120}
                      onChange={(e) => updateBlock(blk.id, { max_preheat_minutes: Number(e.target.value) })}
                      className="w-14 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-right text-amber-300 disabled:opacity-40"
                    />
                    <span className="text-[11px] text-slate-400">分</span>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1 text-slate-300">
                    <Snowflake className="h-3.5 w-3.5 text-sky-400" />
                    起始平滑降温时长
                  </span>
                  <div className="flex items-center gap-1">
                    <input
                      type="number"
                      min="0"
                      max="240"
                      step="15"
                      value={blk.ramp_down_minutes ?? 0}
                      onChange={(e) => updateBlock(blk.id, { ramp_down_minutes: Number(e.target.value) })}
                      className="w-14 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-right text-sky-300"
                    />
                    <span className="text-[11px] text-slate-400">分</span>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-300">降温前余热滑行</span>
                  <div className="flex items-center gap-1">
                    <input
                      type="number"
                      min="0"
                      max="90"
                      step="5"
                      value={blk.early_coast_minutes ?? 25}
                      onChange={(e) => updateBlock(blk.id, { early_coast_minutes: Number(e.target.value) })}
                      className="w-14 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-right text-emerald-300"
                    />
                    <span className="text-[11px] text-slate-400">分</span>
                  </div>
                </div>
              </div>

              {/* Room weights (100% linked) */}
              <div className="mt-4 border-t border-slate-800 pt-4">
                <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                  <span>各房间测温权重（联动调节 · 总和恒为 100%）</span>
                  <span>设为 0% 时仅作面板参考展示，不参与控温</span>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  {activeRooms.map((r) => {
                    const share = roomShares[r.id] ?? 0;
                    return (
                      <div
                        key={r.id}
                        className={`rounded-xl p-3 transition ${
                          share === 0 ? 'bg-slate-950/40 opacity-75' : 'bg-slate-950/70'
                        }`}
                      >
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-medium text-slate-200">{r.name}</span>
                          <span className={`font-mono ${share === 0 ? 'text-slate-400' : 'text-amber-400'}`}>
                            {share === 0 ? '仅参考 0%' : `${share}%`}
                          </span>
                        </div>
                        <input
                          type="range"
                          min="0"
                          max="100"
                          step="1"
                          value={share}
                          onChange={(e) => updateLinkedRoomWeight(blk, r.id, Number(e.target.value))}
                          className="mt-2 h-6 w-full cursor-pointer accent-amber-500"
                        />
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* Apple Calendar Shift Subscription & HomeKit 2-Person Commute Eco */}
      {onSaveWorkCalendar && (
        <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-500/15 text-sky-400">
                <Calendar className="h-5 w-5" />
              </div>
              <div>
                <h3 className="text-sm font-semibold text-white">
                  排班日历订阅 & 家庭在室离家节能
                </h3>
                <p className="text-xs text-slate-400">
                  支持各类 ICS 日历订阅与家庭在室状态联动，全员离家自动降为温和节能档；下班提前回暖，家人提前归来自动触发「速暖脉冲」。
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {onSyncWorkCalendar && (
                <button
                  type="button"
                  disabled={calSyncing}
                  onClick={async () => {
                    setCalSyncing(true);
                    setCalMsg(null);
                    try {
                      await onSyncWorkCalendar();
                      setCalMsg({ ok: true, text: '已重新拉取订阅日历排班并刷新状态。' });
                    } catch (e: unknown) {
                      setCalMsg({ ok: false, text: e instanceof Error ? e.message : '同步失败' });
                    } finally {
                      setCalSyncing(false);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${calSyncing ? 'animate-spin' : ''}`} />
                  同步并预览排班
                </button>
              )}
              <button
                type="button"
                disabled={calSaving}
                onClick={async () => {
                  setCalSaving(true);
                  setCalMsg(null);
                  try {
                    await onSaveWorkCalendar(calCfg);
                    lastServerCalRef.current = JSON.stringify(calCfg);
                    setCalMsg({ ok: true, text: '日历订阅与离家节能规则已保存生效。' });
                  } catch (e: unknown) {
                    setCalMsg({ ok: false, text: e instanceof Error ? e.message : '保存失败' });
                  } finally {
                    setCalSaving(false);
                  }
                }}
                className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-400 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                {calSaving ? '保存中...' : calDirty ? '保存节能规则 (未保存)' : '保存节能规则'}
              </button>
            </div>
          </div>

          {calMsg && (
            <div
              className={`mt-3 rounded-xl border px-3.5 py-2 text-xs ${
                calMsg.ok
                  ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                  : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
              }`}
            >
              {calMsg.text}
            </div>
          )}

          {commuteStatus?.calendar_warning && (
            <div className="mt-3 rounded-xl border border-amber-500/40 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-300">
              {commuteStatus.calendar_warning}
            </div>
          )}

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs">
            <label className="flex cursor-pointer items-center gap-2 text-slate-200">
              <input
                type="checkbox"
                checked={calCfg.enabled}
                onChange={(e) => setCalCfg({ ...calCfg, enabled: e.target.checked })}
                className="h-4 w-4 accent-amber-500"
              />
              <span className="font-medium">开启排班日历订阅 & 家庭离家节能联动</span>
            </label>
            {commuteStatus && (
              <span className="text-[11px] text-slate-400">
                当前状态：<strong className="text-amber-300">{commuteStatus.detail}</strong>
                {commuteStatus.home_occupied !== null && commuteStatus.home_occupied !== undefined && (
                  <> · 家中：{commuteStatus.home_occupied ? '有人' : '无人'}</>
                )}
              </span>
            )}
          </div>

          <div className="mt-3 grid grid-cols-1 gap-3 text-xs sm:grid-cols-2 lg:grid-cols-3">
            <div className="sm:col-span-2">
              <label className="mb-1 block text-[11px] text-slate-400">
                日历订阅链接 ICS（支持 iCloud / Google / 飞书 / 钉钉等 webcal:// 或 https://）
              </label>
              <input
                value={calCfg.ics_url}
                onChange={(e) => setCalCfg({ ...calCfg, ics_url: e.target.value })}
                placeholder="webcal://p...-caldav.icloud.com/... 或 demo://shifts"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">上班日程标题关键词（逗号分隔，留空匹配全日程）</label>
              <input
                value={calCfg.work_keywords}
                onChange={(e) => setCalCfg({ ...calCfg, work_keywords: e.target.value })}
                placeholder="例如 班,值班"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">
                家庭「家中有人」在室实体（支持 HomeKit / person / zone.home，留空仅按日历执行）
              </label>
              {occCandidates.length > 0 ? (
                <select
                  value={calCfg.home_occupancy_entity ?? ''}
                  onChange={(e) =>
                    setCalCfg({ ...calCfg, home_occupancy_entity: e.target.value || null })
                  }
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                >
                  <option value="">-- 未绑定（仅按日历时间段节能）--</option>
                  {occCandidates.map((c) => (
                    <option key={c.entity_id} value={c.entity_id}>
                      {c.friendly_name} ({c.entity_id}: {c.state})
                    </option>
                  ))}
                  {calCfg.home_occupancy_entity &&
                    !occCandidates.some((c) => c.entity_id === calCfg.home_occupancy_entity) && (
                      <option value={calCfg.home_occupancy_entity}>
                        {calCfg.home_occupancy_entity}
                      </option>
                    )}
                </select>
              ) : (
                <input
                  value={calCfg.home_occupancy_entity ?? ''}
                  onChange={(e) =>
                    setCalCfg({ ...calCfg, home_occupancy_entity: e.target.value || null })
                  }
                  placeholder="input_boolean.home_occupied"
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                />
              )}
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">节能触发范围</label>
              <select
                value={calCfg.away_mode_scope}
                onChange={(e) =>
                  setCalCfg({
                    ...calCfg,
                    away_mode_scope: e.target.value as 'shift_only' | 'any_away',
                  })
                }
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="shift_only">仅在我排班时段 & 家中无人时节能</option>
                <option value="any_away">任意时段全员离家即进入节能</option>
              </select>
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">离家节能目标室温 (°C)</label>
              <div className="flex items-center justify-between rounded-xl border border-slate-700 bg-slate-950 px-2.5 py-1">
                <button
                  type="button"
                  onClick={() =>
                    setCalCfg({
                      ...calCfg,
                      eco_target_temp: Math.max(15, Number((calCfg.eco_target_temp - 0.1).toFixed(1))),
                    })
                  }
                  className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-700 bg-slate-800 text-slate-200"
                >
                  <Minus className="h-3 w-3" />
                </button>
                <span className="font-mono text-sm font-bold text-amber-400">
                  {calCfg.eco_target_temp.toFixed(1)} °C
                </span>
                <button
                  type="button"
                  onClick={() =>
                    setCalCfg({
                      ...calCfg,
                      eco_target_temp: Math.min(25, Number((calCfg.eco_target_temp + 0.1).toFixed(1))),
                    })
                  }
                  className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-700 bg-slate-800 text-slate-200"
                >
                  <Plus className="h-3 w-3" />
                </button>
              </div>
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">上班提前出门时长（分钟，按最早出门设如 60）</label>
              <input
                type="number"
                min="0"
                max="180"
                step="5"
                value={calCfg.leave_early_minutes ?? 60}
                onChange={(e) => setCalCfg({ ...calCfg, leave_early_minutes: Number(e.target.value) })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">下班常态通勤时长（分钟，按不堵车设如 35）</label>
              <input
                type="number"
                min="0"
                max="180"
                step="5"
                value={calCfg.commute_minutes}
                onChange={(e) => setCalCfg({ ...calCfg, commute_minutes: Number(e.target.value) })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">突然回家「速暖脉冲」时长（分钟）</label>
              <input
                type="number"
                min="5"
                max="60"
                step="5"
                value={calCfg.arrival_boost_minutes}
                onChange={(e) => setCalCfg({ ...calCfg, arrival_boost_minutes: Number(e.target.value) })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>

            <div>
              <label className="mb-1 block text-[11px] text-slate-400">速暖脉冲临时提高水温（+°C）</label>
              <input
                type="number"
                min="1"
                max="10"
                step="0.5"
                value={calCfg.arrival_boost_delta_c}
                onChange={(e) => setCalCfg({ ...calCfg, arrival_boost_delta_c: Number(e.target.value) })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
              />
            </div>
          </div>

          <div className="mt-3 flex items-start gap-2 rounded-xl border border-slate-800/80 bg-slate-950/40 px-3 py-2 text-[11px] text-slate-400">
            <Home className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-400" />
            <span>
              <strong>零耗电多人在室配置法（推荐）</strong>：在 HA「辅助元素」新建一个「切换（input_boolean）」开关并同步到 HomeKit「家庭」（或直接选用 HA 的 <code>zone.home</code> / 在室传感器），设置两条自动化：「当最后一人离开家 → 关闭此开关」、「当任意家人回到家 → 打开此开关」。只要家中有人系统便维持舒适温度，全员离家自动节能，有人提前归来触发速暖脉冲。
            </span>
          </div>

          {commuteStatus && commuteStatus.upcoming_shifts.length > 0 && (
            <div className="mt-3 border-t border-slate-800 pt-3">
              <div className="mb-2 text-[11px] font-medium text-slate-300">
                已解析到的近期排班日程（共 {commuteStatus.upcoming_shifts_count} 场）
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {commuteStatus.upcoming_shifts.slice(0, 6).map((sh) => {
                  const s = new Date(sh.start_iso);
                  const e = new Date(sh.end_iso);
                  const dep = sh.depart_home_iso ? new Date(sh.depart_home_iso) : null;
                  const arr = new Date(sh.arrival_home_iso);
                  const mmdd = `${String(s.getMonth() + 1).padStart(2, '0')}/${String(s.getDate()).padStart(2, '0')}`;
                  const hm = (d: Date) =>
                    `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
                  return (
                    <div
                      key={`${sh.start_iso}_${sh.summary}`}
                      className="rounded-xl border border-slate-800 bg-slate-950/60 px-3 py-2 text-[11px]"
                    >
                      <div className="flex items-center justify-between font-medium text-slate-200">
                        <span>{sh.summary}</span>
                        <span className="text-amber-300">{mmdd}</span>
                      </div>
                      <div className="mt-0.5 text-slate-400">
                        {dep ? `出门 ${hm(dep)} · ` : ''}上班 {hm(s)}–{hm(e)} · 到家 {hm(arr)}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
