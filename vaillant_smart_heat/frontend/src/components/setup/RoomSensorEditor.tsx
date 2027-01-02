import React from 'react';
import { ArrowDown, ArrowUp, Pencil, Trash2 } from 'lucide-react';
import type {
  DiscoveredRoomCandidate,
  EntityCandidate,
  RoomFanConfig,
  RoomSensorConfig,
} from '../../types';
import { DEFAULT_ROOM_FAN, RoomFanPanel } from './RoomFanPanel';

interface RoomSensorEditorProps {
  room: RoomSensorConfig;
  isNew: boolean;
  isRebound: boolean;
  isEditing: boolean;
  isFirst: boolean;
  isLast: boolean;
  lastEnabledLocked: boolean;
  tempOptions: EntityCandidate[];
  humOptions: EntityCandidate[];
  fanOptions: EntityCandidate[];
  suggestedRooms: DiscoveredRoomCandidate[];
  busy?: boolean;
  onToggleEnabled: () => void;
  onUpdateField: (patch: Partial<RoomSensorConfig>) => void;
  onUpdateFan: (patch: Partial<RoomFanConfig>) => void;
  onMove: (delta: -1 | 1) => void;
  onToggleEdit: () => void;
  onDelete: () => void;
  onTestFan?: (params: {
    room_id: string;
    fan_entity: string;
    action: 'start' | 'stop';
    speed_pct?: number;
    duration_sec?: number;
  }) => Promise<void>;
}

export const RoomSensorEditor: React.FC<RoomSensorEditorProps> = ({
  room: r,
  isNew,
  isRebound,
  isEditing,
  isFirst,
  isLast,
  lastEnabledLocked,
  tempOptions,
  humOptions,
  fanOptions,
  suggestedRooms,
  busy = false,
  onToggleEnabled,
  onUpdateField,
  onUpdateFan,
  onMove,
  onToggleEdit,
  onDelete,
  onTestFan,
}) => {
  const idPrefix = `room-edit-${r.id}`;

  return (
    <div
      className={`rounded-xl border p-3 text-xs ${
        isNew
          ? 'border-emerald-300/35 bg-emerald-500/5'
          : isRebound
          ? 'border-[#ffce8c]/35 bg-amber-400/[0.07]'
          : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40'
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 items-center gap-2.5">
          <input
            type="checkbox"
            checked={r.enabled}
            disabled={lastEnabledLocked}
            aria-label={`启用或停用房间 ${r.name}`}
            title={lastEnabledLocked ? '至少保留 1 个启用中的房间传感器' : '启用或停用该房间'}
            onChange={onToggleEnabled}
            className="h-4 w-4 accent-amber-500 disabled:opacity-40"
          />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <input
                value={r.name}
                aria-label="房间名称"
                onChange={(e) => onUpdateField({ name: e.target.value })}
                placeholder="输入房间位置名"
                className="w-28 rounded bg-transparent font-semibold text-[#FFF9F0] focus:bg-[#fff0dc]/[0.06] focus:px-1.5 focus:outline-none sm:w-36"
              />
              {isNew && (
                <span className="shrink-0 rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-[#A8E8CA]">
                  新增待保存
                </span>
              )}
              {isRebound && (
                <span className="shrink-0 rounded bg-amber-400/18 px-1.5 py-0.5 text-[10px] text-[#FFD5A0]">
                  已换绑
                </span>
              )}
            </div>
            <div className="truncate font-mono text-[10px] text-[#D8C2AA]/60">{r.temp_entity}</div>
            {r.humidity_entity && (
              <div className="truncate font-mono text-[10px] text-[#BEE4F5]/70">{r.humidity_entity}</div>
            )}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <label htmlFor={`${idPrefix}-weight`} className="text-[11px] text-[#D8C2AA]/72">
            权重
          </label>
          <input
            id={`${idPrefix}-weight`}
            type="number"
            step="0.05"
            min="0"
            max="1"
            value={r.default_weight}
            onChange={(e) => onUpdateField({ default_weight: Number(e.target.value) })}
            className="w-14 rounded-lg glass-input px-1.5 py-1 text-right tabular-nums text-[#FFD5A0]"
          />
          <button
            type="button"
            disabled={isFirst}
            onClick={() => onMove(-1)}
            aria-label={`上移房间 ${r.name}`}
            title="上移（提高首页显示优先级）"
            className="glass-press rounded-lg border border-[#ffe8cc]/[0.10] bg-[#fff0dc]/[0.05] p-1.5 text-[#D8C2AA]/75 transition-colors duration-150 hover:text-[#FFF9F0] disabled:cursor-not-allowed disabled:opacity-30"
          >
            <ArrowUp className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            disabled={isLast}
            onClick={() => onMove(1)}
            aria-label={`下移房间 ${r.name}`}
            title="下移（降低首页显示优先级）"
            className="glass-press rounded-lg border border-[#ffe8cc]/[0.10] bg-[#fff0dc]/[0.05] p-1.5 text-[#D8C2AA]/75 transition-colors duration-150 hover:text-[#FFF9F0] disabled:cursor-not-allowed disabled:opacity-30"
          >
            <ArrowDown className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onToggleEdit}
            aria-label={isEditing ? `收起房间 ${r.name} 详情` : `编辑房间 ${r.name} 实体绑定`}
            aria-expanded={isEditing}
            title="编辑所属实体绑定"
            className={`glass-press rounded-lg border p-1.5 transition-colors duration-150 ${
              isEditing
                ? 'border-amber-300/45 bg-amber-400/15 text-[#FFD5A0]'
                : 'border-[#ffe8cc]/[0.10] bg-[#fff0dc]/[0.05] text-[#D8C2AA]/75 hover:text-[#FFF9F0]'
            }`}
          >
            <Pencil className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            disabled={lastEnabledLocked}
            onClick={onDelete}
            aria-label={`删除房间 ${r.name}`}
            title={lastEnabledLocked ? '至少保留 1 个启用中的房间传感器' : '删除该房间传感器'}
            className="glass-press rounded-lg border border-[#ffe8cc]/[0.10] bg-[#fff0dc]/[0.05] p-1.5 text-[#D8C2AA]/75 transition-colors duration-150 hover:border-rose-400/35 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-35"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {isEditing && (
        <div className="mt-2.5 grid grid-cols-1 gap-2 border-t border-[#ffe8cc]/[0.09] pt-2.5 text-[11px]">
          <div>
            <label htmlFor={`${idPrefix}-temp`} className="mb-1 block text-[#D8C2AA]/72">
              温度传感器实体 (sensor.*)
            </label>
            {tempOptions.length > 0 ? (
              <select
                aria-label="选择主温度传感器实体"
                value={
                  tempOptions.some((c) => c.entity_id === r.temp_entity)
                    ? r.temp_entity
                    : '__custom__'
                }
                onChange={(e) => {
                  const nextTemp = e.target.value;
                  if (nextTemp !== '__custom__' && nextTemp !== r.temp_entity) {
                    const matched = suggestedRooms.find((s) => s.temp_entity === nextTemp);
                    onUpdateField({
                      temp_entity: nextTemp,
                      humidity_entity: matched?.humidity_entity ?? null,
                      battery_entity: matched?.battery_entity ?? null,
                    });
                  }
                }}
                className="mb-1.5 w-full rounded-lg glass-input px-2 py-1 text-xs text-[#FFF9F0]"
              >
                {tempOptions.map((c) => (
                  <option key={c.entity_id} value={c.entity_id}>
                    {c.friendly_name} ({c.entity_id} = {c.state})
                  </option>
                ))}
                {!tempOptions.some((c) => c.entity_id === r.temp_entity) && (
                  <option value="__custom__">自定义：{r.temp_entity}</option>
                )}
              </select>
            ) : null}
            <input
              id={`${idPrefix}-temp`}
              value={r.temp_entity}
              onChange={(e) => onUpdateField({ temp_entity: e.target.value })}
              placeholder="sensor.xxx_temperature"
              className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFF9F0]"
            />
          </div>

          <div>
            <label htmlFor={`${idPrefix}-backup`} className="mb-1 block text-[#D8C2AA]/72">
              备用温度传感器 (可选，主探头离线/冻结时自动无感接管)
            </label>
            {tempOptions.length > 0 ? (
              <select
                aria-label="选择备用温度传感器实体"
                value={
                  !r.backup_temp_entity
                    ? ''
                    : tempOptions.some((c) => c.entity_id === r.backup_temp_entity)
                    ? r.backup_temp_entity
                    : '__custom__'
                }
                onChange={(e) => {
                  if (e.target.value !== '__custom__') {
                    onUpdateField({ backup_temp_entity: e.target.value || null });
                  }
                }}
                className="mb-1.5 w-full rounded-lg glass-input px-2 py-1 text-xs text-[#FFF9F0]"
              >
                <option value="">-- 不配置备用传感器 --</option>
                {tempOptions
                  .filter((c) => c.entity_id !== r.temp_entity)
                  .map((c) => (
                    <option key={c.entity_id} value={c.entity_id}>
                      {c.friendly_name} ({c.entity_id} = {c.state})
                    </option>
                  ))}
                {r.backup_temp_entity &&
                  !tempOptions.some((c) => c.entity_id === r.backup_temp_entity) && (
                    <option value="__custom__">自定义：{r.backup_temp_entity}</option>
                  )}
              </select>
            ) : null}
            <input
              id={`${idPrefix}-backup`}
              value={r.backup_temp_entity ?? ''}
              onChange={(e) => onUpdateField({ backup_temp_entity: e.target.value.trim() || null })}
              placeholder="sensor.backup_room_temperature (可选)"
              className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFF9F0]"
            />
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div>
              <label htmlFor={`${idPrefix}-hum`} className="mb-1 block text-[#D8C2AA]/72">
                湿度实体 (可选)
              </label>
              {humOptions.length > 0 ? (
                <select
                  aria-label="选择湿度传感器实体"
                  value={
                    !r.humidity_entity
                      ? ''
                      : humOptions.some((c) => c.entity_id === r.humidity_entity)
                      ? r.humidity_entity
                      : '__custom__'
                  }
                  onChange={(e) => {
                    if (e.target.value !== '__custom__') {
                      onUpdateField({ humidity_entity: e.target.value || null });
                    }
                  }}
                  className="mb-1.5 w-full rounded-lg glass-input px-2 py-1 text-xs text-[#FFF9F0]"
                >
                  <option value="">-- 不绑定湿度 --</option>
                  {humOptions.map((c) => (
                    <option key={c.entity_id} value={c.entity_id}>
                      {c.friendly_name} ({c.entity_id} = {c.state}
                      {c.unit ?? '%'})
                    </option>
                  ))}
                  {r.humidity_entity &&
                    !humOptions.some((c) => c.entity_id === r.humidity_entity) && (
                      <option value="__custom__">自定义：{r.humidity_entity}</option>
                    )}
                </select>
              ) : null}
              <input
                id={`${idPrefix}-hum`}
                value={r.humidity_entity ?? ''}
                onChange={(e) => onUpdateField({ humidity_entity: e.target.value.trim() || null })}
                placeholder="sensor.xxx_humidity"
                className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFF9F0]"
              />
            </div>
            <div>
              <label htmlFor={`${idPrefix}-bat`} className="mb-1 block text-[#D8C2AA]/72">
                电量实体 (可选)
              </label>
              <input
                id={`${idPrefix}-bat`}
                value={r.battery_entity ?? ''}
                onChange={(e) => onUpdateField({ battery_entity: e.target.value.trim() || null })}
                placeholder="sensor.xxx_battery"
                className="w-full rounded-lg glass-input px-2 py-1 font-mono text-xs text-[#FFF9F0]"
              />
            </div>
          </div>

          <RoomFanPanel
            roomId={r.id}
            fanCfg={r.fan ?? DEFAULT_ROOM_FAN}
            fanOptions={fanOptions}
            busy={busy}
            onUpdateFan={onUpdateFan}
            onTestFan={onTestFan}
          />
        </div>
      )}
    </div>
  );
};
