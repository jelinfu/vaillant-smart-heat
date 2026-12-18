import React, { useState } from 'react';
import { Calendar, Check, Home, Minus, Plus, RefreshCw, Save, SunMedium, Users, X } from 'lucide-react';
import type { CommuteEcoStatus, EntityCandidate, WorkCalendarConfig } from '../../types';

interface CommutePresenceCardProps {
  calCfg: WorkCalendarConfig;
  calDirty: boolean;
  calSaving: boolean;
  calSyncing: boolean;
  calMsg: { ok: boolean; text: string } | null;
  commuteStatus?: CommuteEcoStatus;
  occCandidates: EntityCandidate[];
  illuminanceCandidates?: EntityCandidate[];
  onChange: (next: WorkCalendarConfig) => void;
  onSave: () => Promise<void>;
  onSync?: () => Promise<void>;
}

export const CommutePresenceCard: React.FC<CommutePresenceCardProps> = ({
  calCfg,
  calDirty,
  calSaving,
  calSyncing,
  calMsg,
  commuteStatus,
  occCandidates,
  illuminanceCandidates = [],
  onChange,
  onSave,
  onSync,
}) => {
  const [customEntity, setCustomEntity] = useState('');

  const selectedEntities = (() => {
    const list = calCfg.home_occupancy_entities ?? [];
    if (list.length > 0) return list;
    return calCfg.home_occupancy_entity ? [calCfg.home_occupancy_entity] : [];
  })();

  const updateSelectedEntities = (nextList: string[]) => {
    const deduped = Array.from(new Set(nextList.map((s) => s.trim()).filter(Boolean)));
    onChange({
      ...calCfg,
      home_occupancy_entities: deduped,
      home_occupancy_entity: deduped[0] ?? null,
    });
  };

  const toggleEntity = (eid: string) => {
    if (selectedEntities.includes(eid)) {
      updateSelectedEntities(selectedEntities.filter((item) => item !== eid));
    } else {
      updateSelectedEntities([...selectedEntities, eid]);
    }
  };

  const addCustomEntity = () => {
    const trimmed = customEntity.trim();
    if (!trimmed) return;
    if (!selectedEntities.includes(trimmed)) {
      updateSelectedEntities([...selectedEntities, trimmed]);
    }
    setCustomEntity('');
  };

  const extraSelected = selectedEntities.filter(
    (eid) => !occCandidates.some((c) => c.entity_id === eid)
  );

  return (
    <div className="rounded-2xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-500/15 text-sky-400">
            <Calendar className="h-5 w-5" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-white">
              排班日历订阅 & 多人家庭在室离家节能
            </h3>
            <p className="text-xs text-slate-400">
              支持通用 ICS 日历订阅与多在室实体 OR 融合：任一家人在家即按常驻舒适供暖，全员离家自动降为温和节能档，提前归来触发「速暖脉冲」。
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {onSync && (
            <button
              type="button"
              disabled={calSyncing}
              onClick={onSync}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${calSyncing ? 'animate-spin' : ''}`} />
              同步并预览排班
            </button>
          )}
          <button
            type="button"
            disabled={calSaving}
            onClick={onSave}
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
            onChange={(e) => onChange({ ...calCfg, enabled: e.target.checked })}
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
            onChange={(e) => onChange({ ...calCfg, ics_url: e.target.value })}
            placeholder="webcal://p...-caldav.icloud.com/... 或 demo://shifts"
            className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-500 focus:outline-none"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-slate-400">上班日程标题关键词（逗号分隔，留空匹配全日程）</label>
          <input
            value={calCfg.work_keywords}
            onChange={(e) => onChange({ ...calCfg, work_keywords: e.target.value })}
            placeholder="例如 班,值班"
            className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-500 focus:outline-none"
          />
        </div>

        {/* Multi-entity OR presence selection */}
        <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 sm:col-span-2 lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-200">
              <Users className="h-3.5 w-3.5 text-sky-400" />
              家庭在室实体多选融合（支持 HomeKit 开关 / person.* / device_tracker.* / zone.home）
            </div>
            <div className="flex items-center gap-2 text-[11px] text-slate-400">
              <span>已选 {selectedEntities.length} 个（任一在室=有人，全员离开=无人）</span>
              {selectedEntities.length > 0 && (
                <button
                  type="button"
                  onClick={() => updateSelectedEntities([])}
                  className="text-slate-400 hover:text-rose-300"
                >
                  清空绑定
                </button>
              )}
            </div>
          </div>

          {occCandidates.length > 0 && (
            <div className="mt-2.5 flex flex-wrap gap-2">
              {occCandidates.map((c) => {
                const selected = selectedEntities.includes(c.entity_id);
                const isOccupied = commuteStatus?.occupied_entities?.includes(c.entity_id);
                return (
                  <button
                    key={c.entity_id}
                    type="button"
                    onClick={() => toggleEntity(c.entity_id)}
                    className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-left text-[11px] transition ${
                      selected
                        ? 'border-amber-500/50 bg-amber-500/15 text-amber-200'
                        : 'border-slate-800 bg-slate-900/70 text-slate-400 hover:border-slate-700 hover:text-slate-200'
                    }`}
                  >
                    <span
                      className={`flex h-3.5 w-3.5 items-center justify-center rounded border ${
                        selected ? 'border-amber-400 bg-amber-500 text-slate-950' : 'border-slate-600'
                      }`}
                    >
                      {selected && <Check className="h-2.5 w-2.5" />}
                    </span>
                    <span className="font-medium">{c.friendly_name}</span>
                    <span className="font-mono text-[10px] opacity-75">({c.state})</span>
                    {selected && isOccupied && (
                      <span className="rounded bg-emerald-500/20 px-1 py-0.5 text-[9px] text-emerald-300">
                        在室
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          )}

          {extraSelected.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {extraSelected.map((eid) => (
                <span
                  key={eid}
                  className="inline-flex items-center gap-1 rounded-lg border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-[11px] text-sky-200"
                >
                  <span className="font-mono">{eid}</span>
                  <button
                    type="button"
                    onClick={() => toggleEntity(eid)}
                    className="text-sky-300 hover:text-rose-300"
                    title="移除该实体"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              ))}
            </div>
          )}

          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <input
              value={customEntity}
              onChange={(e) => setCustomEntity(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  addCustomEntity();
                }
              }}
              placeholder="手动补充实体 ID（如 person.zhangsan 或 input_boolean.home_occupied）"
              className="min-w-[220px] flex-1 rounded-xl border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white focus:border-amber-500 focus:outline-none"
            />
            <button
              type="button"
              onClick={addCustomEntity}
              className="rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-[11px] text-slate-200 hover:bg-slate-700"
            >
              + 添加实体
            </button>
          </div>
        </div>

        {/* Optional Living-Room Presence + Illuminance Pet-Safe Fusion */}
        <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 sm:col-span-2 lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-200">
              <SunMedium className="h-3.5 w-3.5 text-amber-400" />
              客厅「人在传感器 + 光照度」防宠物联合感知（可选）
            </div>
            {commuteStatus?.presence_lux_state && commuteStatus.presence_lux_state !== 'disabled' && (
              <span
                className={`rounded-md border px-2 py-0.5 text-[10px] ${
                  commuteStatus.presence_lux_state === 'confirmed_human' ||
                  commuteStatus.presence_lux_state === 'shift_checked_home' ||
                  commuteStatus.presence_lux_state === 'short_outing_light_hold'
                    ? 'border-emerald-500/30 bg-emerald-500/15 text-emerald-300'
                    : commuteStatus.presence_lux_state === 'pet_filtered' ||
                      commuteStatus.presence_lux_state === 'departure_coasting'
                    ? 'border-sky-500/30 bg-sky-500/15 text-sky-300'
                    : commuteStatus.presence_lux_state === 'shift_missed_away_synced'
                    ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                    : 'border-slate-700 bg-slate-800 text-slate-300'
                }`}
              >
                {commuteStatus.presence_lux_detail}
              </span>
            )}
          </div>
          <p className="mt-1 text-[11px] text-slate-400">
            按班表出门窗口智能协同：出门时间起先 30°C 低温滑行；若上班前 N 分钟 HomeKit 仍显示有人，自动核验客厅人在与光照（无人且关灯自动同步 HomeKit 切离家；有人或亮灯维持舒适）；离家期间仅「有人且光照 ≥ 开灯阈值」才确认有人回家并防宠物暗光误触。
          </p>

          <div className="mt-2.5 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
            <div className="lg:col-span-2">
              <label className="mb-1 block text-[11px] text-slate-400">辅助人在传感器 (binary_sensor.*)</label>
              {occCandidates.some((c) => c.entity_id.startsWith('binary_sensor.')) ? (
                <select
                  value={calCfg.presence_sensor_entity ?? ''}
                  onChange={(e) =>
                    onChange({ ...calCfg, presence_sensor_entity: e.target.value || null })
                  }
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="">-- 不启用人在+光照联合感知 --</option>
                  {occCandidates
                    .filter((c) => c.entity_id.startsWith('binary_sensor.'))
                    .map((c) => (
                      <option key={c.entity_id} value={c.entity_id}>
                        {c.friendly_name} ({c.state})
                      </option>
                    ))}
                  {calCfg.presence_sensor_entity &&
                    !occCandidates.some((c) => c.entity_id === calCfg.presence_sensor_entity) && (
                      <option value={calCfg.presence_sensor_entity}>
                        {calCfg.presence_sensor_entity}
                      </option>
                    )}
                </select>
              ) : (
                <input
                  value={calCfg.presence_sensor_entity ?? ''}
                  onChange={(e) =>
                    onChange({ ...calCfg, presence_sensor_entity: e.target.value || null })
                  }
                  placeholder="binary_sensor.xiaomi_..."
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                />
              )}
            </div>

            <div className="lg:col-span-2">
              <label className="mb-1 block text-[11px] text-slate-400">配套光照度传感器 (lux)</label>
              {illuminanceCandidates.length > 0 ? (
                <select
                  value={calCfg.illuminance_sensor_entity ?? ''}
                  onChange={(e) =>
                    onChange({ ...calCfg, illuminance_sensor_entity: e.target.value || null })
                  }
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="">-- 请选择光照度实体 --</option>
                  {illuminanceCandidates.map((c) => (
                    <option key={c.entity_id} value={c.entity_id}>
                      {c.friendly_name} ({c.state} {c.unit ?? 'lx'})
                    </option>
                  ))}
                  {calCfg.illuminance_sensor_entity &&
                    !illuminanceCandidates.some((c) => c.entity_id === calCfg.illuminance_sensor_entity) && (
                      <option value={calCfg.illuminance_sensor_entity}>
                        {calCfg.illuminance_sensor_entity}
                      </option>
                    )}
                </select>
              ) : (
                <input
                  value={calCfg.illuminance_sensor_entity ?? ''}
                  onChange={(e) =>
                    onChange({ ...calCfg, illuminance_sensor_entity: e.target.value || null })
                  }
                  placeholder="sensor.xiaomi_..._illuminance"
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                />
              )}
            </div>

            <div className="grid grid-cols-3 gap-2 sm:col-span-2 lg:col-span-5">
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">开灯有人阈值 (lux)</label>
                <input
                  type="number"
                  min="1"
                  max="5000"
                  step="1"
                  value={calCfg.light_on_lux_threshold ?? 25}
                  onChange={(e) =>
                    onChange({ ...calCfg, light_on_lux_threshold: Number(e.target.value) })
                  }
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-amber-300"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">关灯无人阈值 (lux)</label>
                <input
                  type="number"
                  min="0"
                  max="2000"
                  step="1"
                  value={calCfg.light_off_lux_threshold ?? 15}
                  onChange={(e) =>
                    onChange({ ...calCfg, light_off_lux_threshold: Number(e.target.value) })
                  }
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-sky-300"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-400">上班前核验漏切 (分)</label>
                <input
                  type="number"
                  min="0"
                  max="120"
                  step="5"
                  value={calCfg.shift_away_check_before_min ?? 30}
                  onChange={(e) =>
                    onChange({ ...calCfg, shift_away_check_before_min: Number(e.target.value) })
                  }
                  title="上班前多少分钟核验 HomeKit 是否漏切离家，设 0 关闭"
                  className="w-full rounded-xl border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-white"
                />
              </div>
            </div>

            <div className="flex flex-wrap gap-x-5 gap-y-2 pt-0.5 sm:col-span-2 lg:col-span-5">
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-slate-300">
                <input
                  type="checkbox"
                  checked={calCfg.shift_departure_coast_enabled ?? false}
                  onChange={(e) =>
                    onChange({ ...calCfg, shift_departure_coast_enabled: e.target.checked })
                  }
                  className="h-3.5 w-3.5 accent-amber-500"
                />
                <span>出门时间起先 30°C 低温滑行（等待核验/HomeKit 切离家）</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-slate-300">
                <input
                  type="checkbox"
                  checked={calCfg.sync_homekit_occupancy_switch ?? true}
                  onChange={(e) =>
                    onChange({ ...calCfg, sync_homekit_occupancy_switch: e.target.checked })
                  }
                  className="h-3.5 w-3.5 accent-amber-500"
                />
                <span>核验异常或归家开灯时自动同步 HomeKit「家中有人」开关</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-slate-300">
                <input
                  type="checkbox"
                  checked={calCfg.any_away_require_dark ?? true}
                  onChange={(e) =>
                    onChange({ ...calCfg, any_away_require_dark: e.target.checked })
                  }
                  className="h-3.5 w-3.5 accent-amber-500"
                />
                <span>非排班全员离家时，若客厅亮灯则视为短时外出暂不节能</span>
              </label>
            </div>
          </div>
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-slate-400">节能触发范围</label>
          <select
            value={calCfg.away_mode_scope}
            onChange={(e) =>
              onChange({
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
                onChange({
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
                onChange({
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
          <label className="mb-1 block text-[11px] text-slate-400">全员离家确认防抖 (分钟，防瞬时误判)</label>
          <input
            type="number"
            min="0"
            max="60"
            step="1"
            value={calCfg.away_debounce_minutes ?? 15}
            onChange={(e) => onChange({ ...calCfg, away_debounce_minutes: Number(e.target.value) })}
            className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-slate-400">上班提前出门时长（分钟，按最早出门设如 60）</label>
          <input
            type="number"
            min="0"
            max="180"
            step="5"
            value={calCfg.leave_early_minutes ?? 60}
            onChange={(e) => onChange({ ...calCfg, leave_early_minutes: Number(e.target.value) })}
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
            onChange={(e) => onChange({ ...calCfg, commute_minutes: Number(e.target.value) })}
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
            onChange={(e) => onChange({ ...calCfg, arrival_boost_minutes: Number(e.target.value) })}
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
            onChange={(e) => onChange({ ...calCfg, arrival_boost_delta_c: Number(e.target.value) })}
            className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-white"
          />
        </div>
      </div>

      <div className="mt-3 flex items-start gap-2 rounded-xl border border-slate-800/80 bg-slate-950/40 px-3 py-2 text-[11px] text-slate-400">
        <Home className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-400" />
        <span>
          <strong>零耗电多人在室联动说明</strong>：可同时勾选 HomeKit「家庭在室」开关与成员 <code>person.*</code> 实体（OR 融合互补防单点漏触发）。只要任一实体在线且判定在家，系统即维持舒适温度；全部离开满防抖时长后自动节能，归来自动触发速暖脉冲。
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
  );
};
