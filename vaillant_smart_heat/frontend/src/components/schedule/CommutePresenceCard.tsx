import React, { useState } from 'react';
import { Calendar, Check, Home, Minus, Plus, RefreshCw, Save, SunMedium, Users, X } from 'lucide-react';
import type { EntityCandidate, OccupancyConfig, OccupancyStatus } from '../../types';
import { formatBeijingHM, formatBeijingMMDD } from '../../utils/time';

interface CommutePresenceCardProps {
  calCfg: OccupancyConfig;
  calDirty: boolean;
  calSaving: boolean;
  calSyncing: boolean;
  calMsg: { ok: boolean; text: string } | null;
  occupancyStatus?: OccupancyStatus;
  occCandidates: EntityCandidate[];
  illuminanceCandidates?: EntityCandidate[];
  onChange: (next: OccupancyConfig) => void;
  onSave: () => Promise<void>;
  onSync?: () => Promise<void>;
}

export const CommutePresenceCard: React.FC<CommutePresenceCardProps> = ({
  calCfg,
  calDirty,
  calSaving,
  calSyncing,
  calMsg,
  occupancyStatus,
  occCandidates,
  illuminanceCandidates = [],
  onChange,
  onSave,
  onSync,
}) => {
  const [customEntity, setCustomEntity] = useState('');

  const selectedEntities = calCfg.home_occupancy_entities ?? [];

  const updateSelectedEntities = (nextList: string[]) => {
    const deduped = Array.from(new Set(nextList.map((s) => s.trim()).filter(Boolean)));
    onChange({
      ...calCfg,
      home_occupancy_entities: deduped,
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
    <div className="glass-surface rounded-[24px] p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-400/15 text-sky-400">
            <Calendar className="h-5 w-5" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-[#FFF9F0]">
              排班日历订阅 & 多人家庭在室离家节能
            </h3>
            <p className="text-xs text-[#D8C2AA]/72">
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
              className="glass-button inline-flex items-center gap-1.5 rounded-xl px-3 py-2 text-xs font-medium text-[#F5E8D8] disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${calSyncing ? 'animate-spin' : ''}`} />
              同步并预览排班
            </button>
          )}
          <button
            type="button"
            disabled={calSaving}
            onClick={onSave}
            className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-3.5 py-2 text-xs font-semibold disabled:opacity-50"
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
              ? 'border-emerald-300/30 bg-emerald-400/12 text-emerald-300'
              : 'border-rose-400/35 bg-rose-500/12 text-rose-300'
          }`}
        >
          {calMsg.text}
        </div>
      )}

      {occupancyStatus?.calendar_warning && (
        <div className="mt-3 rounded-xl border border-amber-300/35 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-300">
          {occupancyStatus.calendar_warning}
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl glass-well p-3 text-xs">
        <label className="flex cursor-pointer items-center gap-2 text-[#F5E8D8]">
          <input
            type="checkbox"
            checked={calCfg.enabled}
            onChange={(e) => onChange({ ...calCfg, enabled: e.target.checked })}
            className="h-4 w-4 accent-amber-500"
          />
          <span className="font-medium">开启排班日历订阅 & 家庭离家节能联动</span>
        </label>
        {occupancyStatus && (
          <span className="text-[11px] text-[#D8C2AA]/72">
            当前状态：<strong className="text-[#FFD5A0]">{occupancyStatus.detail}</strong>
            {occupancyStatus.home_occupied !== null && occupancyStatus.home_occupied !== undefined && (
              <> · 家中：{occupancyStatus.home_occupied ? '有人' : '无人'}</>
            )}
          </span>
        )}
      </div>

      <div className="mt-3 grid grid-cols-1 gap-3 text-xs sm:grid-cols-2 lg:grid-cols-3">
        <div className="sm:col-span-2">
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <label htmlFor="occ-ics-url" className="text-[#D8C2AA]/72">
              日历订阅链接 ICS（支持 iCloud / Google / 飞书 / 钉钉等 webcal:// 或 https://）
            </label>
            {calCfg.ics_url_configured && (
              <div className="flex items-center gap-2">
                <span className="rounded-full border border-emerald-300/30 bg-emerald-400/15 px-2 py-0.5 text-[10px] font-medium text-[#A8E8CA]">
                  已配置
                </span>
                <button
                  type="button"
                  onClick={() => onChange({ ...calCfg, ics_url: '', ics_url_configured: false })}
                  className="text-[11px] text-rose-300 hover:underline"
                >
                  清除链接
                </button>
              </div>
            )}
          </div>
          <input
            id="occ-ics-url"
            type="password"
            autoComplete="new-password"
            value={calCfg.ics_url}
            onChange={(e) => onChange({ ...calCfg, ics_url: e.target.value })}
            placeholder={
              calCfg.ics_url_configured
                ? '已配置（留空保持不变，输入新值将覆盖）'
                : 'webcal://p...-caldav.icloud.com/... 或 demo://shifts'
            }
            className="w-full rounded-xl glass-input px-3 py-2 text-xs"
          />
          {calCfg.ics_url_configured && (
            <p className="mt-1 text-[10px] text-[#D8C2AA]/65">
              链接已脱敏保护，留空保存将保持原链接不变；如需移除请点击「清除链接」后保存。
            </p>
          )}
        </div>

        <div>
          <label htmlFor="occ-work-keywords" className="mb-1 block text-[11px] text-[#D8C2AA]/72">
            上班日程标题关键词（逗号分隔，留空匹配全日程）
          </label>
          <input
            id="occ-work-keywords"
            value={calCfg.work_keywords}
            onChange={(e) => onChange({ ...calCfg, work_keywords: e.target.value })}
            placeholder="例如 班,值班"
            className="w-full rounded-xl glass-input px-3 py-2 text-xs"
          />
        </div>

        {/* Multi-entity OR presence selection */}
        <div className="rounded-xl glass-well p-3 sm:col-span-2 lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-[#F5E8D8]">
              <Users className="h-3.5 w-3.5 text-[#BEE4F5]" />
              家庭在室实体多选融合（支持 HomeKit 开关 / person.* / device_tracker.* / zone.home）
            </div>
            <div className="flex items-center gap-2 text-[11px] tabular-nums text-[#D8C2AA]/72">
              <span>已选 {selectedEntities.length} 个（任一在室=有人，全员离开=无人）</span>
              {selectedEntities.length > 0 && (
                <button
                  type="button"
                  onClick={() => updateSelectedEntities([])}
                  className="text-[#D8C2AA]/72 hover:text-rose-300"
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
                const isOccupied = occupancyStatus?.occupied_entities?.includes(c.entity_id);
                return (
                  <button
                    key={c.entity_id}
                    type="button"
                    onClick={() => toggleEntity(c.entity_id)}
                    className={`glass-press inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-left text-[11px] ${
                      selected
                        ? 'border-amber-300/45 bg-amber-400/15 text-[#FFE1B3]'
                        : 'border-[#ffe8cc]/[0.10] bg-[#fff0dc]/[0.04] text-[#D8C2AA]/72 hover:border-[#ffe8cc]/[0.20] hover:text-[#F5E8D8]'
                    }`}
                  >
                    <span
                      className={`flex h-3.5 w-3.5 items-center justify-center rounded border ${
                        selected ? 'border-[#ffe4be]/65 bg-amber-400 text-[#1D1006]' : 'border-[#ffe8cc]/[0.24]'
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
                  className="inline-flex items-center gap-1 rounded-lg border border-sky-300/30 bg-sky-500/10 px-2 py-1 text-[11px] text-sky-200"
                >
                  <span className="font-mono">{eid}</span>
                  <button
                    type="button"
                    onClick={() => toggleEntity(eid)}
                    className="text-sky-300 hover:text-rose-300"
                    aria-label={`移除实体 ${eid}`}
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
              className="min-w-[220px] flex-1 rounded-xl glass-input px-3 py-1.5 text-xs"
            />
            <button
              type="button"
              onClick={addCustomEntity}
              className="glass-button rounded-xl px-3 py-1.5 text-[11px] text-[#F5E8D8]"
            >
              + 添加实体
            </button>
          </div>
        </div>

        {/* Optional Living-Room Presence + Illuminance Pet-Safe Fusion */}
        <div className="rounded-xl glass-well p-3 sm:col-span-2 lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[11px] font-medium text-[#F5E8D8]">
              <SunMedium className="h-3.5 w-3.5 text-[#FFD5A0]" />
              客厅「人在传感器 + 光照度」防宠物联合感知（可选）
            </div>
            {occupancyStatus?.presence_lux_state && occupancyStatus.presence_lux_state !== 'disabled' && (
              <span
                className={`rounded-md border px-2 py-0.5 text-[10px] ${
                  occupancyStatus.presence_lux_state === 'confirmed_human' ||
                  occupancyStatus.presence_lux_state === 'shift_checked_home' ||
                  occupancyStatus.presence_lux_state === 'short_outing_light_hold'
                    ? 'border-emerald-300/30 bg-emerald-400/15 text-[#A8E8CA]'
                    : occupancyStatus.presence_lux_state === 'pet_filtered'
                    ? 'border-sky-300/30 bg-sky-400/15 text-[#BEE4F5]'
                    : occupancyStatus.presence_lux_state === 'shift_missed_away_synced'
                    ? 'border-amber-300/35 bg-amber-400/15 text-[#FFD5A0]'
                    : 'border-[#ffe8cc]/[0.13] bg-[#fff0dc]/[0.07] text-[#E6D2BA]'
                }`}
              >
                {occupancyStatus.presence_lux_detail}
              </span>
            )}
          </div>
          <p className="mt-1 text-[11px] text-[#D8C2AA]/75">
            按班表出门窗口智能协同：支持上班前 N 分钟人在与光照漏切核验（无人且关灯自动同步 HomeKit 切离家；有人或亮灯维持舒适）、离家防宠物暗光过滤，以及下班晚到保温宽限期。
          </p>

          <div className="mt-2.5 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
            <div className="lg:col-span-2">
              <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">辅助人在传感器 (binary_sensor.*)</label>
              {occCandidates.some((c) => c.entity_id.startsWith('binary_sensor.')) ? (
                <select
                  value={calCfg.presence_sensor_entity ?? ''}
                  onChange={(e) =>
                    onChange({ ...calCfg, presence_sensor_entity: e.target.value || null })
                  }
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs"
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
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs"
                />
              )}
            </div>

            <div className="lg:col-span-2">
              <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">配套光照度传感器 (lux)</label>
              {illuminanceCandidates.length > 0 ? (
                <select
                  value={calCfg.illuminance_sensor_entity ?? ''}
                  onChange={(e) =>
                    onChange({ ...calCfg, illuminance_sensor_entity: e.target.value || null })
                  }
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs"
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
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 text-xs"
                />
              )}
            </div>

            <div className="grid grid-cols-3 gap-2 sm:col-span-2 lg:col-span-5">
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">开灯有人阈值 (lux)</label>
                <input
                  type="number"
                  min="1"
                  max="5000"
                  step="1"
                  value={calCfg.light_on_lux_threshold ?? 25}
                  onChange={(e) =>
                    onChange({ ...calCfg, light_on_lux_threshold: Number(e.target.value) })
                  }
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs !text-[#FFD5A0] tabular-nums"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">关灯无人阈值 (lux)</label>
                <input
                  type="number"
                  min="0"
                  max="2000"
                  step="1"
                  value={calCfg.light_off_lux_threshold ?? 15}
                  onChange={(e) =>
                    onChange({ ...calCfg, light_off_lux_threshold: Number(e.target.value) })
                  }
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs !text-[#BEE4F5] tabular-nums"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">上班前核验漏切 (分)</label>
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
                  className="w-full rounded-xl glass-input px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              </div>
            </div>

            <div className="flex flex-wrap gap-x-5 gap-y-2 pt-0.5 sm:col-span-2 lg:col-span-5">
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#E6D2BA]">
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
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#E6D2BA]">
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
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">节能触发范围</label>
          <select
            value={calCfg.away_mode_scope}
            onChange={(e) =>
              onChange({
                ...calCfg,
                away_mode_scope: e.target.value as 'shift_only' | 'any_away',
              })
            }
            className="w-full rounded-xl glass-input px-3 py-2 text-xs"
          >
            <option value="shift_only">仅在我排班时段 & 家中无人时节能</option>
            <option value="any_away">任意时段全员离家即进入节能</option>
          </select>
        </div>

        <div>
          <div className="mb-1 block text-[11px] text-[#D8C2AA]/72">离家节能目标室温 (°C)</div>
          <div className="flex items-center justify-between rounded-xl glass-input px-2.5 py-1">
            <button
              type="button"
              aria-label="离家节能目标室温降低 0.1 摄氏度"
              disabled={calCfg.eco_target_temp <= 18}
              onClick={() =>
                onChange({
                  ...calCfg,
                  eco_target_temp: Math.max(18, Number((calCfg.eco_target_temp - 0.1).toFixed(1))),
                })
              }
              className="flex h-7 w-7 items-center justify-center rounded-lg glass-button text-[#F5E8D8] disabled:opacity-40"
            >
              <Minus className="h-3 w-3" />
            </button>
            <span className="font-mono text-sm font-bold tabular-nums text-[#FFD5A0]">
              {calCfg.eco_target_temp.toFixed(1)} °C
            </span>
            <button
              type="button"
              aria-label="离家节能目标室温升高 0.1 摄氏度"
              disabled={calCfg.eco_target_temp >= 25}
              onClick={() =>
                onChange({
                  ...calCfg,
                  eco_target_temp: Math.min(25, Number((calCfg.eco_target_temp + 0.1).toFixed(1))),
                })
              }
              className="flex h-7 w-7 items-center justify-center rounded-lg glass-button text-[#F5E8D8] disabled:opacity-40"
            >
              <Plus className="h-3 w-3" />
            </button>
          </div>
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">全员离家确认防抖 (分钟，防瞬时误判)</label>
          <input
            type="number"
            min="0"
            max="60"
            step="1"
            value={calCfg.away_debounce_minutes ?? 15}
            onChange={(e) => onChange({ ...calCfg, away_debounce_minutes: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">上班提前出门时长（分钟，按最早出门设如 60）</label>
          <input
            type="number"
            min="0"
            max="180"
            step="5"
            value={calCfg.leave_early_minutes ?? 60}
            onChange={(e) => onChange({ ...calCfg, leave_early_minutes: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">下班常态通勤时长（分钟，按不堵车设如 35）</label>
          <input
            type="number"
            min="0"
            max="180"
            step="5"
            value={calCfg.commute_minutes}
            onChange={(e) => onChange({ ...calCfg, commute_minutes: Number(e.target.value) })}
            className="glass-input w-full rounded-xl px-3 py-2 font-mono tabular-nums"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">下班晚到保温宽限（分钟，超时未归回落节能）</label>
          <input
            type="number"
            min="0"
            max="180"
            step="5"
            value={calCfg.preheat_grace_minutes ?? 45}
            onChange={(e) => onChange({ ...calCfg, preheat_grace_minutes: Number(e.target.value) })}
            className="glass-input w-full rounded-xl px-3 py-2 font-mono tabular-nums"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">突然回家「速暖脉冲」时长（分钟）</label>
          <input
            type="number"
            min="5"
            max="60"
            step="5"
            value={calCfg.arrival_boost_minutes}
            onChange={(e) => onChange({ ...calCfg, arrival_boost_minutes: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>

        <div>
          <label className="mb-1 block text-[11px] text-[#D8C2AA]/72">速暖脉冲临时提高水温（+°C）</label>
          <input
            type="number"
            min="1"
            max="10"
            step="0.5"
            value={calCfg.arrival_boost_delta_c}
            onChange={(e) => onChange({ ...calCfg, arrival_boost_delta_c: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
      </div>

      <div className="mt-3 flex items-start gap-2 rounded-xl glass-well opacity-85 px-3 py-2 text-[11px] text-[#D8C2AA]/75">
        <Home className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#BEE4F5]" />
        <span>
          <strong>零耗电多人在室联动说明</strong>：可同时勾选 HomeKit「家庭在室」开关与成员 <code>person.*</code> 实体（OR 融合互补防单点漏触发）。只要任一实体在线且判定在家，系统即维持舒适温度；全部离开满防抖时长后自动节能，归来自动触发速暖脉冲。
        </span>
      </div>

      {occupancyStatus && occupancyStatus.upcoming_shifts.length > 0 && (
        <div className="mt-3 border-t border-[#ffe8cc]/[0.10] pt-3">
          <div className="mb-2 text-[11px] font-medium tabular-nums text-[#E6D2BA]">
            已解析到的近期排班日程（共 {occupancyStatus.upcoming_shifts_count} 场）
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {occupancyStatus.upcoming_shifts.slice(0, 6).map((sh) => {
              const mmdd = formatBeijingMMDD(sh.start_iso);
              const depHm = sh.depart_home_iso ? formatBeijingHM(sh.depart_home_iso) : null;
              const startHm = formatBeijingHM(sh.start_iso) ?? '--:--';
              const endHm = formatBeijingHM(sh.end_iso) ?? '--:--';
              const arrHm = formatBeijingHM(sh.arrival_home_iso) ?? '--:--';
              return (
                <div
                  key={`${sh.start_iso}_${sh.summary}`}
                  className="rounded-xl glass-well px-3 py-2 text-[11px] tabular-nums"
                >
                  <div className="flex items-center justify-between font-medium text-[#F5E8D8]">
                    <span>{sh.summary}</span>
                    <span className="text-[#FFD5A0]">{mmdd}</span>
                  </div>
                  <div className="mt-0.5 text-[#D8C2AA]/72">
                    {depHm ? `出门 ${depHm} · ` : ''}上班 {startHm}–{endHm} · 到家 {arrHm}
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
