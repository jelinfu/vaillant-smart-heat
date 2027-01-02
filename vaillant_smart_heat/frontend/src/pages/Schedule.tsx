import React, { useEffect, useMemo, useRef, useState } from 'react';
import { CalendarClock, Flame, Minus, Plus, Save, Snowflake, Trash2 } from 'lucide-react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api } from '../api';
import { GlassConfirmModal } from '../components/GlassConfirmModal';
import { CommutePresenceCard } from '../components/schedule/CommutePresenceCard';
import { getBeijingTomorrowWeekday } from '../utils/time';
import type {
  EntityCandidate,
  GasBillingSummary,
  OccupancyConfig,
  OccupancyStatus,
  RoomSensorConfig,
  ScheduleBlock,
  WeatherForecastResponse,
} from '../types';

interface ScheduleProps {
  schedules: ScheduleBlock[];
  rooms: RoomSensorConfig[];
  warmupRate?: number;
  outdoorTemp?: number | null;
  thermalModel?: { heat_gain: number; loss_u: number };
  gasBillingSummary?: GasBillingSummary;
  occupancy?: OccupancyConfig;
  occupancyStatus?: OccupancyStatus;
  onSave: (schedules: ScheduleBlock[]) => Promise<void>;
  onSaveOccupancy?: (occ: OccupancyConfig) => Promise<void>;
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
  targetWeekday: number,
) {
  const daySchedules = schedules.filter((b) => b.days.includes(targetWeekday));
  if (!daySchedules.length) return [];
  const baseRows: { time: string; target: number; phase: string }[] = [];
  const outdoor = (outdoorHigh + outdoorLow) / 2;
  const coldFactor = Math.max(0.85, Math.min(1.45, 1.0 + Math.max(0, (10.0 - outdoor) * 0.025)));
  const effRate = Math.max(0.35, warmupRate / coldFactor);

  for (let m = 0; m < 1440; m += 15) {
    const active = daySchedules.find((b) => blockMatches(b, m)) ?? daySchedules[0];
    let target = active.target_temp;
    let phase = '恒温';

    // Find next distinct block within 24h for the target day
    let nextBlk: ScheduleBlock | null = null;
    let minsToNext = 9999;
    for (const blk of daySchedules) {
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
        daySchedules.find((b) => b.id !== active.id && b.end_time === active.start_time) ??
        daySchedules.find((b) => b.id !== active.id);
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
    baseRows.push({ time: `${hh}:${mm}`, target, phase });
  }

  return baseRows;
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

const DEFAULT_OCCUPANCY: OccupancyConfig = {
  enabled: false,
  ics_url: '',
  work_keywords: '班,值班',
  leave_early_minutes: 60,
  commute_minutes: 35,
  preheat_grace_minutes: 45,
  eco_target_temp: 19.9,
  away_mode_scope: 'shift_only',
  away_debounce_minutes: 15,
  home_occupancy_entities: [],
  presence_sensor_entity: null,
  illuminance_sensor_entity: null,
  light_on_lux_threshold: 25,
  light_off_lux_threshold: 15,
  shift_away_check_before_min: 30,
  sync_homekit_occupancy_switch: true,
  any_away_require_dark: true,
  arrival_boost_minutes: 20,
  arrival_boost_delta_c: 4.0,
};

export const Schedule: React.FC<ScheduleProps> = ({
  schedules,
  rooms,
  warmupRate = 1.2,
  outdoorTemp,
  gasBillingSummary,
  occupancy,
  occupancyStatus,
  onSave,
  onSaveOccupancy,
  onSyncWorkCalendar,
}) => {
  const activeRooms = rooms.filter((r) => r.enabled);
  const [items, setItems] = useState<ScheduleBlock[]>(() => structuredClone(schedules));
  const lastServerJsonRef = useRef<string>(JSON.stringify(schedules));
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const normalizeOccupancy = (occ?: OccupancyConfig): OccupancyConfig => ({
    ...(occ ?? DEFAULT_OCCUPANCY),
    ics_url: '',
    ics_url_configured: Boolean(occ?.ics_url_configured),
  });

  const [forecast, setForecast] = useState<WeatherForecastResponse | null>(null);
  const [calCfg, setCalCfg] = useState<OccupancyConfig>(() => normalizeOccupancy(occupancy));
  const lastServerCalRef = useRef<string>(JSON.stringify(normalizeOccupancy(occupancy)));
  const [occCandidates, setOccCandidates] = useState<EntityCandidate[]>([]);
  const [illuminanceCandidates, setIlluminanceCandidates] = useState<EntityCandidate[]>([]);
  const [calSaving, setCalSaving] = useState(false);
  const [calSyncing, setCalSyncing] = useState(false);
  const [calMsg, setCalMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [pendingDeleteBlock, setPendingDeleteBlock] = useState<ScheduleBlock | null>(null);

  useEffect(() => {
    const incoming = JSON.stringify(schedules);
    if (incoming !== lastServerJsonRef.current) {
      lastServerJsonRef.current = incoming;
      setItems(structuredClone(schedules));
    }
  }, [schedules]);

  useEffect(() => {
    if (!occupancy) return;
    const normalized = normalizeOccupancy(occupancy);
    const incoming = JSON.stringify(normalized);
    if (incoming !== lastServerCalRef.current) {
      lastServerCalRef.current = incoming;
      setCalCfg(normalized);
    }
  }, [occupancy]);

  useEffect(() => {
    api.getWeatherForecast().then(setForecast).catch(() => {});
    api
      .scanEntities()
      .then((d) => {
        setOccCandidates(d.occupancy_candidates ?? []);
        setIlluminanceCandidates(d.illuminance_candidates ?? []);
      })
      .catch(() => {});
  }, []);

  const tomorrowFc = forecast?.available ? forecast.days[1] ?? forecast.days[0] : undefined;
  const targetWeekday = tomorrowFc?.weekday ?? getBeijingTomorrowWeekday();
  const outHigh = tomorrowFc?.temp_high ?? (outdoorTemp != null ? outdoorTemp + 2.5 : 8.0);
  const outLow = tomorrowFc?.temp_low ?? (outdoorTemp != null ? outdoorTemp - 2.5 : 2.0);
  const outMean = tomorrowFc?.temp_mean ?? (outdoorTemp ?? (outHigh + outLow) / 2);

  const isDirty = useMemo(() => JSON.stringify(items) !== lastServerJsonRef.current, [items]);
  const calDirty = useMemo(() => JSON.stringify(calCfg) !== lastServerCalRef.current, [calCfg]);
  const previewData = useMemo(
    () => build24hPreview(items, warmupRate, outHigh, outLow, targetWeekday),
    [items, warmupRate, outHigh, outLow, targetWeekday]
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
    setPendingDeleteBlock(blk);
  };

  const confirmRemoveBlock = () => {
    if (!pendingDeleteBlock) return;
    const id = pendingDeleteBlock.id;
    setPendingDeleteBlock(null);
    setItems((prev) => prev.filter((b) => b.id !== id));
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
    const emptyDaysBlock = items.find((b) => b.days.length === 0);
    if (emptyDaysBlock) {
      setMessage({
        ok: false,
        text: `保存失败：时段「${emptyDaysBlock.name}」至少需要选择 1 个生效星期。`,
      });
      return;
    }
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
      <div className="flex flex-wrap items-center justify-between gap-3 glass-surface rounded-[24px] p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-400/15 text-amber-400">
            <CalendarClock className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">多时段供暖排程 · 预升温与平滑降温</h2>
            <p className="text-xs text-[#D8C2AA]/72">
              支持早间「准时达温预升温」（按室温差与室外气温自动算提前启动时间）及夜间「平滑降温 + 余热滑行」。
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={addBlock}
            className="glass-button inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-medium text-[#F5E8D8]"
          >
            <Plus className="h-4 w-4" /> 添加时段
          </button>
          <button
            disabled={saving}
            onClick={handleSave}
            className="glass-button-primary inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold disabled:opacity-50"
          >
            <Save className="h-4 w-4" /> {saving ? '保存中...' : isDirty ? '保存全部排程 (未保存)' : '保存全部排程'}
          </button>
        </div>
      </div>

      {message && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs ${
            message.ok
              ? 'border-emerald-300/30 bg-emerald-400/12 text-emerald-300'
              : 'border-rose-400/35 bg-rose-500/12 text-rose-300'
          }`}
        >
          {message.text}
        </div>
      )}

      {/* 24h Target Schedule Preview Curve */}
      {previewData.length > 0 && (
        <div className="glass-surface rounded-[24px] p-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold tabular-nums text-[#F5E8D8]">
              24小时目标室温排程曲线（明日预报 {Math.round(outLow)}~{Math.round(outHigh)}°C）
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {estTomorrowGas && (
                <span className="rounded-full border border-amber-300/30 bg-amber-400/15 px-2.5 py-0.5 text-[11px] font-medium tabular-nums text-[#FFD5A0]">
                  按当前排程明日预计采暖 ≈ {estTomorrowGas.m3.toFixed(1)} m³（≈ ¥{estTomorrowGas.yuan}）
                </span>
              )}
              <span className="text-[#D8C2AA]/72">修改下方时段实时预览目标斜坡与明日预计用气</span>
            </div>
          </div>
          <div className="smartheat-chart h-48 w-full sm:h-52">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={previewData}>
                <defs>
                  <linearGradient id="targetSlopeFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#f59e0b" stopOpacity={0.3} />
                    <stop offset="95%" stopColor="#f59e0b" stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,236,210,0.08)" />
                <XAxis dataKey="time" stroke="rgba(232,212,190,0.56)" fontSize={11} minTickGap={28} />
                <YAxis width={40} domain={['dataMin - 0.5', 'dataMax + 0.5']} stroke="rgba(238,220,200,0.68)" fontSize={11} unit="°C" />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: '11px' }} />
                <Area
                  type="monotone"
                  dataKey="target"
                  name="目标室温"
                  stroke="#fbbf24"
                  strokeWidth={2}
                  fill="url(#targetSlopeFill)"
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
            <div key={blk.id} className="glass-surface rounded-[24px] p-4 sm:p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <input
                  value={blk.name}
                  onChange={(e) => updateBlock(blk.id, { name: e.target.value })}
                  className="w-full rounded-xl glass-input px-3 py-1.5 text-sm font-semibold sm:w-auto sm:min-w-[220px]"
                />

                <div className="flex flex-wrap items-center gap-3">
                  <div className="flex items-center gap-1.5 text-xs text-[#E6D2BA]">
                    <span>开始</span>
                    <input
                      type="time"
                      value={blk.start_time}
                      onChange={(e) => updateBlock(blk.id, { start_time: e.target.value })}
                      className="rounded-lg glass-input px-2 py-1 tabular-nums"
                    />
                    <span>结束</span>
                    <input
                      type="time"
                      value={blk.end_time}
                      onChange={(e) => updateBlock(blk.id, { end_time: e.target.value })}
                      className="rounded-lg glass-input px-2 py-1 tabular-nums"
                    />
                  </div>

                  <div className="flex items-center gap-1.5 rounded-xl glass-input px-2.5 py-1">
                    <span className="text-xs text-[#D8C2AA]/72">目标室温</span>
                    <button
                      type="button"
                      disabled={blk.target_temp <= 12}
                      onClick={() =>
                        updateBlock(blk.id, {
                          target_temp: Math.max(12, Number((blk.target_temp - 0.1).toFixed(1))),
                        })
                      }
                      className="flex h-7 w-7 items-center justify-center rounded-lg glass-button text-[#F5E8D8] hover:border-amber-300/45 disabled:opacity-40"
                      aria-label={`时段 ${blk.name} 降温 0.1 摄氏度`}
                      title="降温 0.1°C"
                    >
                      <Minus className="h-3 w-3" />
                    </button>
                    <input
                      type="number"
                      aria-label={`时段 ${blk.name} 目标室温`}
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
                      className="w-14 bg-transparent text-center text-sm font-bold tabular-nums text-[#FFD5A0] focus:outline-none"
                    />
                    <button
                      type="button"
                      disabled={blk.target_temp >= 28}
                      onClick={() =>
                        updateBlock(blk.id, {
                          target_temp: Math.min(28, Number((blk.target_temp + 0.1).toFixed(1))),
                        })
                      }
                      className="flex h-7 w-7 items-center justify-center rounded-lg glass-button text-[#F5E8D8] hover:border-amber-300/45 disabled:opacity-40"
                      aria-label={`时段 ${blk.name} 升温 0.1 摄氏度`}
                      title="升温 0.1°C"
                    >
                      <Plus className="h-3 w-3" />
                    </button>
                    <span className="text-xs text-[#D8C2AA]/72">°C</span>
                  </div>

                  <button
                    type="button"
                    disabled={items.length <= 1}
                    onClick={() => removeBlock(blk)}
                    aria-label={items.length <= 1 ? '至少保留一个供暖时段' : `删除时段 ${blk.name}`}
                    className="glass-press rounded-lg p-2 text-[#D8C2AA]/72 transition-colors duration-150 hover:bg-rose-500/15 hover:text-rose-300 disabled:opacity-30"
                    title={items.length <= 1 ? '至少保留一个供暖时段' : '删除该时段'}
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>

              {/* Days selector (instant zero-animation toggle) */}
              <div className="mt-4 flex flex-wrap gap-1.5">
                {DAY_NAMES.map((dn, idx) => {
                  const active = blk.days.includes(idx);
                  return (
                    <button
                      key={dn}
                      onClick={() => toggleDay(blk, idx)}
                      className={`glass-press rounded-lg border px-2.5 py-1 text-xs font-medium ${
                        active
                          ? 'border-amber-300/35 bg-amber-400/18 text-[#FFD5A0]'
                          : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/45 text-[#D8C2AA]/65 hover:text-[#F5E8D8]'
                      }`}
                    >
                      {dn}
                    </button>
                  );
                })}
              </div>

              {/* Smart Pre-Heat & Smooth Ramp-Down Controls */}
              <div className="mt-4 grid grid-cols-1 gap-3 rounded-xl glass-well p-3 text-xs sm:grid-cols-3">
                <div className="flex items-center justify-between gap-2">
                  <label className="flex cursor-pointer items-center gap-2 text-[#F5E8D8]">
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
                    <span className="text-[11px] text-[#D8C2AA]/72">最多提前</span>
                    <input
                      type="number"
                      min="0"
                      max="240"
                      step="15"
                      disabled={!blk.preheat_enabled}
                      value={blk.max_preheat_minutes ?? 120}
                      onChange={(e) => updateBlock(blk.id, { max_preheat_minutes: Number(e.target.value) })}
                      className="w-14 rounded glass-input px-1.5 py-0.5 text-right tabular-nums text-[#FFD5A0] disabled:opacity-40"
                    />
                    <span className="text-[11px] text-[#D8C2AA]/72">分</span>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1 text-[#E6D2BA]">
                    <Snowflake className="h-3.5 w-3.5 text-[#BEE4F5]" />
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
                      className="w-14 rounded glass-input px-1.5 py-0.5 text-right tabular-nums text-[#BEE4F5]"
                    />
                    <span className="text-[11px] text-[#D8C2AA]/72">分</span>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-[#E6D2BA]">降温前余热滑行</span>
                  <div className="flex items-center gap-1">
                    <input
                      type="number"
                      min="0"
                      max="90"
                      step="5"
                      value={blk.early_coast_minutes ?? 25}
                      onChange={(e) => updateBlock(blk.id, { early_coast_minutes: Number(e.target.value) })}
                      className="w-14 rounded glass-input px-1.5 py-0.5 text-right tabular-nums text-[#A8E8CA]"
                    />
                    <span className="text-[11px] text-[#D8C2AA]/72">分</span>
                  </div>
                </div>
              </div>

              {/* Room weights (100% linked) */}
              <div className="mt-4 border-t border-[#ffe8cc]/[0.10] pt-4">
                <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#D8C2AA]/72">
                  <span>各房间测温权重（联动调节 · 总和恒为 100%）</span>
                  <span>设为 0% 时仅作面板参考展示，不参与控温</span>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  {activeRooms.map((r) => {
                    const share = roomShares[r.id] ?? 0;
                    return (
                      <div
                        key={r.id}
                        className={`rounded-xl p-3 ${
                          share === 0 ? 'bg-[#140d09]/35 border border-[#ffe8cc]/[0.07] opacity-75' : 'glass-well'
                        }`}
                      >
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-medium text-[#F5E8D8]">{r.name}</span>
                          <span className={`font-mono tabular-nums ${share === 0 ? 'text-[#D8C2AA]/65' : 'text-[#FFD5A0]'}`}>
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

      {onSaveOccupancy && (
        <CommutePresenceCard
          calCfg={calCfg}
          calDirty={calDirty}
          calSaving={calSaving}
          calSyncing={calSyncing}
          calMsg={calMsg}
          occupancyStatus={occupancyStatus}
          occCandidates={occCandidates}
          illuminanceCandidates={illuminanceCandidates}
          onChange={setCalCfg}
          onSave={async () => {
            setCalSaving(true);
            setCalMsg(null);
            try {
              const payload: OccupancyConfig = {
                ...calCfg,
                ics_url_configured: Boolean(calCfg.ics_url_configured),
              };
              await onSaveOccupancy(payload);
              const clearedLocal: OccupancyConfig = {
                ...calCfg,
                ics_url: '',
                ics_url_configured:
                  calCfg.ics_url.trim().length > 0 ? true : Boolean(calCfg.ics_url_configured),
              };
              lastServerCalRef.current = JSON.stringify(clearedLocal);
              setCalCfg(clearedLocal);
              setCalMsg({ ok: true, text: '日历订阅与多人在室节能规则已保存生效。' });
            } catch (e: unknown) {
              setCalMsg({ ok: false, text: e instanceof Error ? e.message : '保存失败' });
            } finally {
              setCalSaving(false);
            }
          }}
          onSync={
            onSyncWorkCalendar
              ? async () => {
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
                }
              : undefined
          }
        />
      )}

      <GlassConfirmModal
        open={pendingDeleteBlock !== null}
        title={pendingDeleteBlock ? `确定删除时段「${pendingDeleteBlock.name}」吗？` : ''}
        description="删除后需点击右上角「保存全部排程」才会正式写入引擎。"
        confirmLabel="确认删除"
        tone="danger"
        onConfirm={confirmRemoveBlock}
        onCancel={() => setPendingDeleteBlock(null)}
      />
    </div>
  );
};
