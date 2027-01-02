import React, { useMemo, useState } from 'react';
import { Plus, Sparkles, X } from 'lucide-react';
import type {
  DiscoveredEntities,
  DiscoveredRoomCandidate,
  RoomFanConfig,
  RoomSensorConfig,
  ScheduleBlock,
} from '../../types';
import { DEFAULT_ROOM_FAN } from './RoomFanPanel';
import { RoomSensorEditor } from './RoomSensorEditor';

interface RoomSensorsSectionProps {
  rooms: RoomSensorConfig[];
  savedRooms: RoomSensorConfig[];
  scanResult: DiscoveredEntities | null;
  onlyEnabledRooms: boolean;
  busy?: boolean;
  onToggleOnlyEnabled: (val: boolean) => void;
  onChangeRooms: (next: RoomSensorConfig[]) => void;
  onTestFan?: (params: {
    room_id: string;
    fan_entity: string;
    action: 'start' | 'stop';
    speed_pct?: number;
    duration_sec?: number;
  }) => Promise<void>;
}

export function analyzeRoomEntityImpact(
  savedRooms: RoomSensorConfig[],
  draftRooms: RoomSensorConfig[],
  schedules: ScheduleBlock[],
): string[] {
  const warnings: string[] = [];
  const savedById = new Map(savedRooms.map((r) => [r.id, r]));
  const draftById = new Map(draftRooms.map((r) => [r.id, r]));

  const affectedBlockNames = (roomId: string) =>
    schedules
      .filter((blk) => Number(blk.room_weights?.[roomId] ?? 0) > 0)
      .map((blk) => blk.name);

  for (const prev of savedRooms) {
    const next = draftById.get(prev.id);
    if (!next) {
      const blocks = affectedBlockNames(prev.id);
      const blockHint = blocks.length > 0 ? `，并自动清理排程权重（涉及：${blocks.join('、')}）` : '';
      warnings.push(
        `删除房间「${prev.name}」：将停止记录该房间的历史温度与水力平衡数据${blockHint}，当前全屋加权室温基线将发生变化。`,
      );
      continue;
    }

    if (prev.temp_entity !== next.temp_entity) {
      warnings.push(
        `更换房间「${next.name}」的温度传感器（${prev.temp_entity} → ${next.temp_entity}）：该房间的历史曲线与水力平衡将衔接至新传感器，系统将在保存后自动清空该房间的短期斜率缓存以防误判。`,
      );
    }

    const blocks = affectedBlockNames(prev.id);
    const hadControlWeight = prev.default_weight > 0 || blocks.length > 0;
    if (prev.enabled && !next.enabled && hadControlWeight) {
      warnings.push(
        `停用参与控温的房间「${next.name}」：当前加权室温将按其余已启用房间重新归一化计算。`,
      );
    } else if (!prev.enabled && next.enabled && next.default_weight > 0) {
      warnings.push(
        `重新启用带权重的房间「${next.name}」（默认权重 ${next.default_weight}）：将影响加权室温，建议保存后前往「排程」页确认各时段权重。`,
      );
    } else if (next.enabled && Math.abs(prev.default_weight - next.default_weight) > 1e-6) {
      warnings.push(
        `调整房间「${next.name}」默认权重（${prev.default_weight} → ${next.default_weight}）：可能影响自动权重平衡，建议保存后在「排程」页核对各时段分配。`,
      );
    }
  }

  for (const next of draftRooms) {
    if (!savedById.has(next.id) && next.enabled && next.default_weight > 0) {
      warnings.push(
        `新增房间「${next.name}」且默认权重为 ${next.default_weight}（> 0）：建议新传感器先设 0 仅观察读数准确性，或保存后到「排程」页手动分配权重。`,
      );
    }
  }

  return warnings;
}

function buildUniqueRoomId(seed: string, existing: RoomSensorConfig[]): string {
  const used = new Set(existing.map((r) => r.id));
  const cleaned =
    seed
      .replace(/^sensor\./, '')
      .toLowerCase()
      .replace(/[^a-z0-9_]+/g, '_')
      .replace(/^_+|_+$/g, '') || 'room';
  let candidate = cleaned;
  let idx = 2;
  while (used.has(candidate)) {
    candidate = `${cleaned}_${idx}`;
    idx += 1;
  }
  return candidate;
}

export const RoomSensorsSection: React.FC<RoomSensorsSectionProps> = ({
  rooms,
  savedRooms,
  scanResult,
  onlyEnabledRooms,
  busy = false,
  onToggleOnlyEnabled,
  onChangeRooms,
  onTestFan,
}) => {
  const [showAddForm, setShowAddForm] = useState(false);
  const [editingRoomId, setEditingRoomId] = useState<string | null>(null);
  const [addName, setAddName] = useState('');
  const [addTempEntity, setAddTempEntity] = useState('');
  const [addTempManualMode, setAddTempManualMode] = useState(false);
  const [addHumEntity, setAddHumEntity] = useState('');
  const [addBatEntity, setAddBatEntity] = useState('');
  const [addWeight, setAddWeight] = useState(0);
  const [addError, setAddError] = useState<string | null>(null);

  const savedById = useMemo(() => new Map(savedRooms.map((r) => [r.id, r])), [savedRooms]);
  const enabledCount = useMemo(() => rooms.filter((r) => r.enabled).length, [rooms]);
  const boundTempSet = useMemo(() => new Set(rooms.map((r) => r.temp_entity.trim())), [rooms]);
  const suggestedRooms = useMemo(() => scanResult?.suggested_rooms ?? [], [scanResult]);

  const unboundRooms: DiscoveredRoomCandidate[] = useMemo(
    () => suggestedRooms.filter((sr) => !boundTempSet.has(sr.temp_entity.trim())),
    [suggestedRooms, boundTempSet],
  );

  const deletedRooms = useMemo(
    () => savedRooms.filter((prev) => !rooms.some((r) => r.id === prev.id)),
    [savedRooms, rooms],
  );

  const visibleRooms = useMemo(
    () => rooms.filter((r) => !onlyEnabledRooms || r.enabled),
    [rooms, onlyEnabledRooms],
  );

  const tempOptions = scanResult?.room_temp_sensors ?? [];
  const humOptions = scanResult?.room_humidity_sensors ?? [];
  const fanOptions = scanResult?.fan_candidates ?? [];

  const handleQuickAddCandidate = (cand: DiscoveredRoomCandidate) => {
    const newId = buildUniqueRoomId(cand.id || cand.temp_entity, rooms);
    onChangeRooms([
      ...rooms,
      {
        id: newId,
        name: cand.name || '新房间',
        temp_entity: cand.temp_entity,
        humidity_entity: cand.humidity_entity ?? null,
        battery_entity: cand.battery_entity ?? null,
        default_weight: 0,
        enabled: true,
      },
    ]);
  };

  const handleSelectCandidateForManualAdd = (tempEid: string) => {
    if (tempEid === '__manual__') {
      setAddTempManualMode(true);
      setAddTempEntity('');
      return;
    }
    setAddTempEntity(tempEid);
    const matched = suggestedRooms.find((s) => s.temp_entity === tempEid);
    if (matched && !addName.trim()) {
      setAddName(matched.name);
    }
    setAddHumEntity(matched?.humidity_entity ?? '');
    setAddBatEntity(matched?.battery_entity ?? '');
  };

  const handleConfirmManualAdd = () => {
    const name = addName.trim();
    const tempEid = addTempEntity.trim();
    if (!name) {
      setAddError('请填写所属房间名称（例如：玄关）');
      return;
    }
    if (!tempEid) {
      setAddError('请选择或填写温度传感器实体 ID');
      return;
    }
    if (boundTempSet.has(tempEid)) {
      setAddError(`实体 ${tempEid} 已绑定在房间列表中，请勿重复添加`);
      return;
    }
    const newId = buildUniqueRoomId(tempEid, rooms);
    onChangeRooms([
      ...rooms,
      {
        id: newId,
        name,
        temp_entity: tempEid,
        humidity_entity: addHumEntity.trim() || null,
        battery_entity: addBatEntity.trim() || null,
        default_weight: Number.isFinite(addWeight) ? Math.max(0, Math.min(1, addWeight)) : 0,
        enabled: true,
      },
    ]);
    setAddName('');
    setAddTempEntity('');
    setAddTempManualMode(false);
    setAddHumEntity('');
    setAddBatEntity('');
    setAddWeight(0);
    setAddError(null);
    setShowAddForm(false);
  };

  const toggleRoomEnabled = (roomId: string) => {
    const target = rooms.find((r) => r.id === roomId);
    if (!target) return;
    if (target.enabled && enabledCount <= 1) return;
    onChangeRooms(rooms.map((r) => (r.id === roomId ? { ...r, enabled: !r.enabled } : r)));
  };

  const updateRoomField = (roomId: string, patch: Partial<RoomSensorConfig>) => {
    onChangeRooms(rooms.map((r) => (r.id === roomId ? { ...r, ...patch } : r)));
  };

  const updateRoomFan = (roomId: string, patch: Partial<RoomFanConfig>) => {
    const target = rooms.find((item) => item.id === roomId);
    if (!target) return;
    const base = target.fan ?? DEFAULT_ROOM_FAN;
    updateRoomField(roomId, { fan: { ...base, ...patch } });
  };

  const deleteRoom = (roomId: string) => {
    const target = rooms.find((r) => r.id === roomId);
    if (!target) return;
    if (target.enabled && enabledCount <= 1) return;
    onChangeRooms(rooms.filter((r) => r.id !== roomId));
    if (editingRoomId === roomId) setEditingRoomId(null);
  };

  const moveRoom = (roomId: string, delta: -1 | 1) => {
    const idx = rooms.findIndex((r) => r.id === roomId);
    if (idx < 0) return;
    const targetIdx = idx + delta;
    if (targetIdx < 0 || targetIdx >= rooms.length) return;
    const next = [...rooms];
    const [moved] = next.splice(idx, 1);
    next.splice(targetIdx, 0, moved);
    onChangeRooms(next);
  };

  return (
    <div className="mt-5">
      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-xs font-medium text-[#F5E8D8]">
            已绑定的房间传感器（支持自动发现新增、编辑所属房间/实体与删除）
          </div>
          <div className="text-[11px] text-[#D8C2AA]/65">
            修改房间名称或点击 ↑↓ 调整显示排序不影响历史曲线与控温；添加权重为 0 的新传感器可先仅观察温度读数。
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex cursor-pointer items-center gap-1.5 text-xs text-[#D8C2AA]/72">
            <input
              type="checkbox"
              checked={onlyEnabledRooms}
              onChange={(e) => onToggleOnlyEnabled(e.target.checked)}
              className="h-3.5 w-3.5 accent-amber-500"
            />
            仅显示已启用房间
          </label>
          <button
            type="button"
            onClick={() => {
              setShowAddForm((v) => !v);
              setAddError(null);
            }}
            className="glass-press inline-flex items-center gap-1 rounded-xl border border-amber-300/35 bg-amber-500/10 px-2.5 py-1.5 text-xs font-medium text-[#FFD5A0] transition-colors duration-150 hover:bg-amber-400/18"
          >
            {showAddForm ? <X className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
            {showAddForm ? '收起添加栏' : '手动添加温度传感器'}
          </button>
        </div>
      </div>

      {/* Unbound newly discovered temperature sensors */}
      {unboundRooms.length > 0 && (
        <div className="mb-3 rounded-2xl border border-emerald-300/30 bg-emerald-400/12 p-3">
          <div className="flex items-center gap-1.5 text-xs font-medium text-[#A8E8CA]">
            <Sparkles className="h-3.5 w-3.5" />
            自动发现 {unboundRooms.length} 个未绑定的新温度传感器（默认以权重 0 接入观察，不破坏现有控温权重）
          </div>
          <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-2">
            {unboundRooms.map((cand) => (
              <div
                key={cand.temp_entity}
                className="flex items-center justify-between gap-2 rounded-xl border border-emerald-400/25 bg-[#140d09]/45 px-3 py-2 text-xs"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 font-medium text-[#FFF9F0]">
                    <span className="truncate">{cand.name}</span>
                    {cand.current_temp !== null && cand.current_temp !== undefined && (
                      <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-[#A8E8CA]">
                        {cand.current_temp.toFixed(1)}°C
                      </span>
                    )}
                  </div>
                  <div className="truncate font-mono text-[10px] text-[#D8C2AA]/72">{cand.temp_entity}</div>
                  {cand.humidity_entity && (
                    <div className="truncate text-[10px] text-[#BEE4F5]/80">
                      已配对湿度：{cand.humidity_entity}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => handleQuickAddCandidate(cand)}
                  className="glass-press shrink-0 rounded-lg border border-[#91e0bc]/45 bg-gradient-to-b from-[#98e0c0] to-[#4EA885] px-2.5 py-1 text-[11px] font-semibold text-[#0a1c14] shadow-[inset_0_1px_0_rgba(244,255,249,0.55)] hover:brightness-105"
                >
                  + 添加 (仅观察)
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Manual add form */}
      {showAddForm && (
        <div className="mb-3 rounded-2xl glass-well p-3.5 text-xs">
          <div className="mb-2.5 font-medium text-[#FFD5A0]">手动添加温度传感器 & 指定所属房间</div>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <label htmlFor="add-room-name" className="mb-1 block text-[11px] text-[#D8C2AA]/72">
                所属房间名称 *
              </label>
              <input
                id="add-room-name"
                value={addName}
                onChange={(e) => setAddName(e.target.value)}
                placeholder="例如：玄关"
                className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs focus:border-amber-500 focus:outline-none"
              />
            </div>

            <div className="lg:col-span-2">
              <div className="mb-1 flex items-center justify-between text-[11px] text-[#D8C2AA]/72">
                <label htmlFor="add-room-temp">温度传感器实体 (sensor.*) *</label>
                {tempOptions.length > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      setAddTempManualMode((v) => !v);
                      setAddTempEntity('');
                    }}
                    className="text-[#BEE4F5] hover:underline"
                  >
                    {addTempManualMode ? '改为从扫描列表选择' : '手动输入实体 ID'}
                  </button>
                )}
              </div>
              {tempOptions.length > 0 && !addTempManualMode ? (
                <select
                  id="add-room-temp"
                  value={addTempEntity}
                  onChange={(e) => handleSelectCandidateForManualAdd(e.target.value)}
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs"
                >
                  <option value="">-- 请选择温度实体 --</option>
                  {tempOptions.map((c) => (
                    <option key={c.entity_id} value={c.entity_id} disabled={boundTempSet.has(c.entity_id)}>
                      {c.friendly_name} ({c.entity_id} = {c.state}
                      {c.unit ?? '°C'}){boundTempSet.has(c.entity_id) ? ' [已绑定]' : ''}
                    </option>
                  ))}
                  <option value="__manual__">手动输入其他实体 ID...</option>
                </select>
              ) : (
                <input
                  id="add-room-temp"
                  value={addTempEntity}
                  onChange={(e) => setAddTempEntity(e.target.value)}
                  placeholder="sensor.xiaomi_entrance_temperature"
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-amber-500 focus:outline-none"
                />
              )}
            </div>

            <div>
              <label htmlFor="add-room-weight" className="mb-1 block text-[11px] text-[#D8C2AA]/72">
                默认权重 (建议先设 0 仅观察)
              </label>
              <input
                id="add-room-weight"
                type="number"
                step="0.05"
                min="0"
                max="1"
                value={addWeight}
                onChange={(e) => setAddWeight(Number(e.target.value))}
                className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs !text-[#FFD5A0] tabular-nums"
              />
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="add-room-hum" className="mb-1 block text-[11px] text-[#D8C2AA]/72">
                配套湿度传感器 (可选)
              </label>
              {humOptions.length > 0 ? (
                <select
                  id="add-room-hum"
                  value={addHumEntity}
                  onChange={(e) => setAddHumEntity(e.target.value)}
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs"
                >
                  <option value="">-- 不绑定湿度 --</option>
                  {humOptions.map((c) => (
                    <option key={c.entity_id} value={c.entity_id}>
                      {c.friendly_name} ({c.entity_id})
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id="add-room-hum"
                  value={addHumEntity}
                  onChange={(e) => setAddHumEntity(e.target.value)}
                  placeholder="sensor.xiaomi_entrance_humidity (可选)"
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              )}
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="add-room-bat" className="mb-1 block text-[11px] text-[#D8C2AA]/72">
                配套电量传感器 (可选)
              </label>
              <input
                id="add-room-bat"
                value={addBatEntity}
                onChange={(e) => setAddBatEntity(e.target.value)}
                placeholder="sensor.xiaomi_entrance_battery (可选)"
                className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs tabular-nums"
              />
            </div>
          </div>

          {addError && <div className="mt-2 text-[11px] text-rose-400">{addError}</div>}

          <div className="mt-3 flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowAddForm(false)}
              className="glass-button rounded-xl px-3 py-1.5 text-xs text-[#E6D2BA]"
            >
              取消
            </button>
            <button
              type="button"
              onClick={handleConfirmManualAdd}
              className="glass-button-primary rounded-xl px-3.5 py-1.5 text-xs font-semibold"
            >
              加入待保存列表
            </button>
          </div>
        </div>
      )}

      {deletedRooms.length > 0 && (
        <div className="mb-2.5 rounded-xl border border-rose-400/30 bg-rose-500/12 px-3 py-2 text-[11px] text-rose-300">
          待删除房间（保存后生效）：{deletedRooms.map((r) => `「${r.name}」`).join('、')}
        </div>
      )}

      <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
        {visibleRooms.map((r) => {
          const prev = savedById.get(r.id);
          const idx = rooms.findIndex((item) => item.id === r.id);
          return (
            <RoomSensorEditor
              key={r.id}
              room={r}
              isNew={!prev}
              isRebound={Boolean(prev && prev.temp_entity !== r.temp_entity)}
              isEditing={editingRoomId === r.id}
              isFirst={idx <= 0}
              isLast={idx >= rooms.length - 1}
              lastEnabledLocked={r.enabled && enabledCount <= 1}
              tempOptions={tempOptions}
              humOptions={humOptions}
              fanOptions={fanOptions}
              suggestedRooms={suggestedRooms}
              busy={busy}
              onToggleEnabled={() => toggleRoomEnabled(r.id)}
              onUpdateField={(patch) => updateRoomField(r.id, patch)}
              onUpdateFan={(patch) => updateRoomFan(r.id, patch)}
              onMove={(delta) => moveRoom(r.id, delta)}
              onToggleEdit={() => setEditingRoomId((cur) => (cur === r.id ? null : r.id))}
              onDelete={() => deleteRoom(r.id)}
              onTestFan={onTestFan}
            />
          );
        })}
      </div>
    </div>
  );
};
