import React from 'react';
import { Fan, Play, Square } from 'lucide-react';
import type { EntityCandidate, RoomFanConfig } from '../../types';

export const DEFAULT_ROOM_FAN: RoomFanConfig = {
  enabled: false,
  fan_entity: null,
  normal_speed_pct: 25,
  boost_speed_pct: 50,
  high_speed_pct: 75,
  allow_occupied_high_speed: false,
  quiet_hours_enabled: true,
  quiet_start: '22:30',
  quiet_end: '07:30',
};

interface RoomFanPanelProps {
  roomId: string;
  fanCfg: RoomFanConfig;
  fanOptions: EntityCandidate[];
  busy?: boolean;
  onUpdateFan: (patch: Partial<RoomFanConfig>) => void;
  onTestFan?: (params: {
    room_id: string;
    fan_entity: string;
    action: 'start' | 'stop';
    speed_pct?: number;
    duration_sec?: number;
  }) => Promise<void>;
}

export const RoomFanPanel: React.FC<RoomFanPanelProps> = ({
  roomId,
  fanCfg,
  fanOptions,
  busy = false,
  onUpdateFan,
  onTestFan,
}) => {
  const idPrefix = `room-fan-${roomId}`;
  return (
    <div className="mt-1 rounded-xl border border-[#ffe8cc]/[0.12] bg-[#140d09]/45 p-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className="flex cursor-pointer items-center gap-1.5 text-xs font-medium text-[#FFD5A0]">
          <input
            type="checkbox"
            checked={fanCfg.enabled}
            onChange={(e) => onUpdateFan({ enabled: e.target.checked })}
            className="h-3.5 w-3.5 accent-amber-500"
          />
          <Fan className="h-3.5 w-3.5" />
          启用本房间暖气片风扇（单向协同）
        </label>
        {onTestFan && fanCfg.fan_entity && (
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                onTestFan({
                  room_id: roomId,
                  fan_entity: fanCfg.fan_entity!,
                  action: 'start',
                  speed_pct: fanCfg.boost_speed_pct,
                  duration_sec: 15,
                })
              }
              className="glass-press inline-flex items-center gap-1 rounded-lg border border-amber-300/35 bg-amber-400/15 px-2 py-1 text-[10px] font-medium text-[#FFE1B3] transition-colors duration-150 hover:bg-amber-400/25 disabled:opacity-40"
            >
              <Play className="h-2.5 w-2.5" /> 15秒试转
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                onTestFan({
                  room_id: roomId,
                  fan_entity: fanCfg.fan_entity!,
                  action: 'stop',
                })
              }
              className="glass-press inline-flex items-center gap-1 rounded-lg border border-[#ffe8cc]/[0.12] bg-[#fff0dc]/[0.06] px-2 py-1 text-[10px] font-medium text-[#F5E8D8] transition-colors duration-150 hover:border-rose-300/35 hover:text-rose-200 disabled:opacity-40"
            >
              <Square className="h-2.5 w-2.5" /> 立即停风
            </button>
          </div>
        )}
      </div>
      <div className="mt-1 text-[10px] text-[#D8C2AA]/72">
        风扇仅根据本房间欠温、开窗与出水热度独立调速，绝不反向改写锅炉水温。
      </div>

      {fanCfg.enabled && (
        <div className="mt-2 space-y-2">
          <div>
            <label htmlFor={`${idPrefix}-entity`} className="mb-1 block text-[#D8C2AA]/72">
              风扇实体 (fan.*)
            </label>
            {fanOptions.length > 0 && (
              <select
                aria-label="从扫描列表选择风扇实体"
                value={
                  !fanCfg.fan_entity
                    ? ''
                    : fanOptions.some((c) => c.entity_id === fanCfg.fan_entity)
                    ? fanCfg.fan_entity
                    : '__custom__'
                }
                onChange={(e) => {
                  if (e.target.value !== '__custom__') {
                    onUpdateFan({ fan_entity: e.target.value || null });
                  }
                }}
                className="mb-1 w-full rounded-lg glass-input px-2 py-1 text-xs text-[#FFF9F0]"
              >
                <option value="">-- 请选择风扇实体 --</option>
                {fanOptions.map((c) => (
                  <option key={c.entity_id} value={c.entity_id}>
                    {c.friendly_name} ({c.entity_id} = {c.state})
                  </option>
                ))}
                {fanCfg.fan_entity &&
                  !fanOptions.some((c) => c.entity_id === fanCfg.fan_entity) && (
                    <option value="__custom__">自定义：{fanCfg.fan_entity}</option>
                  )}
              </select>
            )}
            <input
              id={`${idPrefix}-entity`}
              value={fanCfg.fan_entity ?? ''}
              onChange={(e) => onUpdateFan({ fan_entity: e.target.value.trim() || null })}
              placeholder="fan.aqara_bedroom_radiator_fan"
              className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFF9F0]"
            />
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div>
              <label htmlFor={`${idPrefix}-normal`} className="mb-0.5 block text-[10px] text-[#D8C2AA]/72">
                1档 常态 (%)
              </label>
              <input
                id={`${idPrefix}-normal`}
                type="number"
                min="1"
                max="100"
                value={fanCfg.normal_speed_pct}
                onChange={(e) =>
                  onUpdateFan({
                    normal_speed_pct: Math.min(100, Math.max(1, Number(e.target.value) || 25)),
                  })
                }
                className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFF9F0] tabular-nums"
              />
            </div>
            <div>
              <label htmlFor={`${idPrefix}-boost`} className="mb-0.5 block text-[10px] text-[#D8C2AA]/72">
                2档 加速 (%)
              </label>
              <input
                id={`${idPrefix}-boost`}
                type="number"
                min="1"
                max="100"
                value={fanCfg.boost_speed_pct}
                onChange={(e) =>
                  onUpdateFan({
                    boost_speed_pct: Math.min(100, Math.max(1, Number(e.target.value) || 50)),
                  })
                }
                className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFE1B3] tabular-nums"
              />
            </div>
            <div>
              <label htmlFor={`${idPrefix}-high`} className="mb-0.5 block text-[10px] text-[#D8C2AA]/72">
                3档 强吹 (%)
              </label>
              <input
                id={`${idPrefix}-high`}
                type="number"
                min="1"
                max="100"
                value={fanCfg.high_speed_pct}
                onChange={(e) =>
                  onUpdateFan({
                    high_speed_pct: Math.min(100, Math.max(1, Number(e.target.value) || 75)),
                  })
                }
                className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFD5A0] tabular-nums"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
            <label className="flex cursor-pointer items-center gap-1.5 text-[10px] text-[#E6D2BA]">
              <input
                type="checkbox"
                checked={fanCfg.allow_occupied_high_speed}
                onChange={(e) => onUpdateFan({ allow_occupied_high_speed: e.target.checked })}
                className="h-3 w-3 accent-amber-500"
              />
              在家也允许 3 档强吹
            </label>
            <label className="flex cursor-pointer items-center gap-1.5 text-[10px] text-[#E6D2BA]">
              <input
                type="checkbox"
                checked={fanCfg.quiet_hours_enabled}
                onChange={(e) => onUpdateFan({ quiet_hours_enabled: e.target.checked })}
                className="h-3 w-3 accent-amber-500"
              />
              启用夜间静音停风
            </label>
          </div>

          {fanCfg.quiet_hours_enabled && (
            <div className="flex items-center gap-2 text-[10px] tabular-nums text-[#E6D2BA]">
              <span>静音时段</span>
              <input
                type="time"
                aria-label="静音开始时间"
                value={fanCfg.quiet_start}
                onChange={(e) => onUpdateFan({ quiet_start: e.target.value })}
                className="rounded-lg glass-input px-1.5 py-0.5 text-[11px] tabular-nums"
              />
              <span>至</span>
              <input
                type="time"
                aria-label="静音结束时间"
                value={fanCfg.quiet_end}
                onChange={(e) => onUpdateFan({ quiet_end: e.target.value })}
                className="rounded-lg glass-input px-1.5 py-0.5 text-[11px] tabular-nums"
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
};
