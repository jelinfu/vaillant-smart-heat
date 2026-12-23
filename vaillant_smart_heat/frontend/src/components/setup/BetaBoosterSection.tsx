import React, { useEffect, useMemo, useState } from 'react';
import { Fan, Play, RotateCcw, Save, Square, Zap } from 'lucide-react';
import { api } from '../../api';
import type {
  BetaBoosterConfig,
  ControlSnapshot,
  DiscoveredEntities,
  RoomSensorConfig,
} from '../../types';

interface BetaBoosterSectionProps {
  config: BetaBoosterConfig;
  snapshot?: ControlSnapshot | null;
  scanResult: DiscoveredEntities | null;
  rooms: RoomSensorConfig[];
  busy: boolean;
  onSave: (next: BetaBoosterConfig, successText?: string) => Promise<void>;
  onToast: (type: 'ok' | 'err', text: string) => void;
  onRefresh: () => Promise<void>;
}

export const DEFAULT_BETA_BOOSTER: BetaBoosterConfig = {
  enabled: false,
  pulse_burst_enabled: true,
  pulse_deficit_c: 0.35,
  pulse_flow_boost_c: 3.5,
  suppress_early_lag_hold_when_fan_on: true,
  fan_enabled: true,
  fan_entity: null,
  target_room_id: 'entryway',
  fan_on_flow_temp: 46.0,
  fan_off_flow_temp: 38.0,
  fan_low_flow_confirm_sec: 150,
  normal_speed_pct: 25,
  boost_speed_pct: 50,
  preheat_unoccupied_speed_pct: 75,
  allow_in_eco: true,
  quiet_hours_enabled: true,
  quiet_start: '22:00',
  quiet_end: '07:00',
  daytime_soft_maintain_enabled: false,
  daytime_overshoot_cut_c: 0.3,
  daytime_maintain_flow_drop_c: 10.0,
  daytime_maintain_min_flow_c: 48.0,
  daytime_maintain_max_flow_c: 56.0,
  fan_assist_flow_offset_c: 0.0,
  ramp_down_fan_flow_offset_c: -5.0,
  allow_occupied_high_speed: true,
  high_speed_deficit_c: 0.28,
  gear_downshift_dwell_sec: 240,
  gear_change_cooldown_sec: 180,
};

const STATE_LABEL: Record<string, string> = {
  disabled: '未启用（纯 v4.1.3）',
  idle_silent: '静音待机停风',
  pulse_boost: '脉冲深烧 + 助热吹风',
  scavenge: 'S.07 余热榨取续转',
  deep_sleep: '零风感停风锁温',
  test: '手动试转自检中',
};

export const BetaBoosterSection: React.FC<BetaBoosterSectionProps> = ({
  config,
  snapshot,
  scanResult,
  rooms,
  busy,
  onSave,
  onToast,
  onRefresh,
}) => {
  const [form, setForm] = useState<BetaBoosterConfig>({ ...DEFAULT_BETA_BOOSTER, ...config });
  const [testing, setTesting] = useState(false);
  const configSig = JSON.stringify(config);

  useEffect(() => {
    setForm({ ...DEFAULT_BETA_BOOSTER, ...config });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [configSig]);

  const fanCandidates = scanResult?.fan_candidates ?? [];
  const selectedCandidate = useMemo(
    () => fanCandidates.find((c) => c.entity_id === (form.fan_entity ?? '')),
    [fanCandidates, form.fan_entity]
  );

  const detectedStep = useMemo(() => {
    const rawAttr = selectedCandidate?.attributes?.percentage_step;
    const stepFromAttr = typeof rawAttr === 'number' ? rawAttr : Number(rawAttr);
    if (Number.isFinite(stepFromAttr) && stepFromAttr > 0 && stepFromAttr <= 100) {
      return stepFromAttr;
    }
    if (selectedCandidate?.step && selectedCandidate.step > 0 && selectedCandidate.step <= 100) {
      return selectedCandidate.step;
    }
    if (snapshot?.beta_booster_status?.percentage_step) {
      return snapshot.beta_booster_status.percentage_step;
    }
    return null;
  }, [selectedCandidate, snapshot?.beta_booster_status?.percentage_step]);

  const isSwitchEntity = useMemo(() => {
    const eid = (form.fan_entity ?? '').trim().toLowerCase();
    return eid.startsWith('switch.') || eid.startsWith('input_boolean.');
  }, [form.fan_entity]);

  const gearPills = useMemo(() => {
    if (isSwitchEntity) return [];
    const step = detectedStep ?? 25;
    const count = Math.round(100 / step);
    if (count >= 2 && count <= 6 && Math.abs(count * step - 100) < 1) {
      return Array.from({ length: count }, (_, idx) => {
        const gear = idx + 1;
        const pct = Math.min(100, Math.round(gear * step));
        return { gear, pct, label: `${gear}档 (${pct}%)` };
      });
    }
    return [25, 50, 75, 100].map((pct, idx) => ({ gear: idx + 1, pct, label: `${pct}%` }));
  }, [detectedStep, isSwitchEntity]);

  const gearSpecBadge = useMemo(() => {
    if (!(form.fan_entity ?? '').trim()) return '待绑定实体';
    if (isSwitchEntity) return '开关模式（仅 ON/OFF）';
    if (detectedStep && detectedStep > 0) {
      const count = Math.round(100 / detectedStep);
      if (count >= 2 && count <= 6 && Math.abs(count * detectedStep - 100) < 1) {
        return `${count}档位 · 每档 ${detectedStep}%`;
      }
      return `调速步进 ${detectedStep}%`;
    }
    return '自适应百分比调速（自动吸附设备档位）';
  }, [detectedStep, form.fan_entity, isSwitchEntity]);

  const live = snapshot?.beta_booster_status;

  const handleSave = async () => {
    if (form.fan_off_flow_temp >= form.fan_on_flow_temp) {
      onToast('err', '停机水温必须小于启动水温（例如停机 38.0°C < 启动 46.0°C）');
      return;
    }
    const minM = form.daytime_maintain_min_flow_c ?? 48;
    const maxM = form.daytime_maintain_max_flow_c ?? 56;
    if (minM >= maxM) {
      onToast('err', '白天保温水温下限必须小于上限（例如 48.0°C < 56.0°C）');
      return;
    }
    await onSave(
      form,
      form.enabled ? '暖气片风冷增效与智能保温配置已保存并生效' : '配置已保存（当前保持关闭）'
    );
  };

  const handleRollback = async () => {
    const next = { ...form, enabled: false };
    setForm(next);
    await onSave(next, '已一键停用并回退至纯 v4.1.3 逻辑，同时尝试立即停止暖气片风扇');
  };

  const handleTest = async (action: 'start' | 'stop') => {
    const eid = (form.fan_entity ?? '').trim();
    if (!eid) {
      onToast('err', '请先在下拉框选择或手动填写风扇实体 ID');
      return;
    }
    setTesting(true);
    try {
      const res = await api.testBetaBooster({
        action,
        fan_entity: eid,
        speed_pct: action === 'start' ? form.boost_speed_pct : undefined,
        duration_sec: 15,
      });
      onToast(res.ok ? 'ok' : 'err', res.message);
      await onRefresh();
    } catch (e: unknown) {
      onToast('err', e instanceof Error ? e.message : '风扇测试指令失败');
    } finally {
      setTesting(false);
    }
  };

  const renderSpeedField = (
    label: string,
    hint: string,
    value: number,
    onChange: (pct: number) => void
  ) => (
    <div className="rounded-2xl glass-well p-3">
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-xs font-medium text-[#FFF9F0]">{label}</div>
          <div className="text-[11px] text-[#E6D2BA]/65">{hint}</div>
        </div>
        <div className="flex items-center gap-1">
          <input
            type="number"
            min={1}
            max={100}
            step={1}
            disabled={isSwitchEntity}
            value={value}
            onChange={(e) => onChange(Math.max(1, Math.min(100, Number(e.target.value) || 25)))}
            className="w-16 rounded-xl glass-input px-2 py-1 text-right text-xs tabular-nums disabled:opacity-50"
          />
          <span className="text-[11px] text-[#E6D2BA]/70">%</span>
        </div>
      </div>
      {gearPills.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {gearPills.map((g) => {
            const active = Math.abs(value - g.pct) <= 2;
            return (
              <button
                key={g.pct}
                type="button"
                onClick={() => onChange(g.pct)}
                className={`rounded-full border px-2 py-0.5 text-[11px] transition ${
                  active
                    ? 'border-[#ffce8c]/55 bg-amber-400/20 text-[#FFD5A0]'
                    : 'border-[#ffe8cc]/[0.14] bg-[#fff0dc]/[0.05] text-[#E6D2BA]/75 hover:border-[#ffce8c]/35'
                }`}
              >
                {g.label}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );

  return (
    <div className="glass-surface rounded-[28px] p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold text-[#FFF9F0]">
            <Fan className="h-4 w-4 text-[#FFD5A0]" />
            暖气片风冷增效与智能保温（v4.2.1）
          </h3>
          <p className="mt-0.5 text-xs text-[#E6D2BA]/70">
            白天 30°C 零耗气待机 + 斜率预测唤醒 + 稳态偏置解耦 + 睡前降坡轻风协同 + 三档防抽风与低温防抖；DHW / 冷机 / 静音 0s 急停
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy || testing}
            onClick={handleRollback}
            className="inline-flex items-center gap-1.5 rounded-xl border border-rose-300/35 bg-rose-500/12 px-3 py-2 text-xs font-medium text-rose-200 transition hover:bg-rose-500/20 disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" /> 一键停用回退至 v4.1.3 逻辑
          </button>
          <button
            type="button"
            disabled={busy || testing}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-3.5 py-2 text-xs font-semibold disabled:opacity-50"
          >
            <Save className="h-3.5 w-3.5" /> 保存增效配置
          </button>
        </div>
      </div>

      {/* Live status strip */}
      <div className="mt-4 grid grid-cols-2 gap-2.5 rounded-2xl glass-well p-3 text-xs sm:grid-cols-4">
        <div>
          <div className="text-[11px] text-[#E6D2BA]/65">当前协同状态</div>
          <div className="mt-0.5 font-semibold text-[#FFF9F0]">
            {live ? STATE_LABEL[live.state] ?? live.state : '未启用（纯 v4.1.3）'}
          </div>
        </div>
        <div>
          <div className="text-[11px] text-[#E6D2BA]/65">风扇与档位</div>
          <div className="mt-0.5 font-semibold tabular-nums text-[#FFD5A0]">
            {live?.fan_on
              ? live.gear_label || `${live.target_speed_pct}%`
              : live?.state === 'disabled'
              ? '未接管'
              : '已停风'}
          </div>
        </div>
        <div>
          <div className="text-[11px] text-[#E6D2BA]/65">水温偏置 / 温和保温</div>
          <div className="mt-0.5 font-semibold tabular-nums text-[#A8E8CA]">
            {live?.soft_maintain_active && live.soft_maintain_flow_temp != null
              ? `温和保温 ${live.soft_maintain_flow_temp.toFixed(1)}°C`
              : live?.flow_offset_c
              ? `${live.flow_offset_c > 0 ? '+' : ''}${live.flow_offset_c.toFixed(1)}°C`
              : live?.pulse_boost_active
              ? `+${live.pulse_boost_c.toFixed(1)}°C 脉冲`
              : '待命'}
          </div>
        </div>
        <div>
          <div className="text-[11px] text-[#E6D2BA]/65">抑制提前 lag hold</div>
          <div className="mt-0.5 font-semibold text-[#F5E8D8]">
            {live?.suppress_lag_hold_active ? '生效中（防误停）' : '未触发'}
          </div>
        </div>
        {live?.reason && (
          <div className="col-span-2 border-t border-[#ffe8cc]/[0.08] pt-2 text-[11px] text-[#E6D2BA]/75 sm:col-span-4">
            当前判定：{live.reason}
          </div>
        )}
      </div>

      {/* Master toggles */}
      <div className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <label className="flex cursor-pointer items-center justify-between gap-3 rounded-2xl glass-well px-3.5 py-2.5">
          <div>
            <div className="text-xs font-medium text-[#FFF9F0]">启用风冷增效与智能保温总开关</div>
            <div className="text-[11px] text-[#E6D2BA]/65">关闭时与 v4.1.3 行为完全一致，并自动停风</div>
          </div>
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            className="h-4 w-4 accent-amber-400"
          />
        </label>

        <label className="flex cursor-pointer items-center justify-between gap-3 rounded-2xl glass-well px-3.5 py-2.5">
          <div>
            <div className="text-xs font-medium text-[#FFF9F0]">启用暖气片风扇自动联动</div>
            <div className="text-[11px] text-[#E6D2BA]/65">仅关闭此项时仍可保留脉冲速热水温策略</div>
          </div>
          <input
            type="checkbox"
            checked={form.fan_enabled}
            onChange={(e) => setForm({ ...form, fan_enabled: e.target.checked })}
            className="h-4 w-4 accent-amber-400"
          />
        </label>
      </div>

      {/* Entity binding & manual 15s test */}
      <div className="mt-4 rounded-2xl glass-well p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-medium text-[#FFF9F0]">风扇实体与 15 秒自检</div>
          <span className="rounded-full border border-[#ffce8c]/30 bg-amber-400/12 px-2.5 py-0.5 text-[11px] text-[#FFD5A0]">
            {gearSpecBadge}
          </span>
        </div>

        <div className="mt-2.5 grid grid-cols-1 gap-2.5 md:grid-cols-2">
          <div>
            <label className="mb-1 block text-[11px] text-[#E6D2BA]/70">从扫描结果选择（自动排除净化器/新风/浴霸）</label>
            <select
              value={fanCandidates.some((c) => c.entity_id === form.fan_entity) ? form.fan_entity ?? '' : ''}
              onChange={(e) => setForm({ ...form, fan_entity: e.target.value || null })}
              className="w-full rounded-xl glass-input px-3 py-2 text-xs"
            >
              <option value="">-- 选择已发现的风扇或插座 --</option>
              {fanCandidates.map((c) => (
                <option key={c.entity_id} value={c.entity_id}>
                  {c.friendly_name} ({c.entity_id} = {c.state})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-[#E6D2BA]/70">或手动填写实体 ID（fan.* / switch.*）</label>
            <input
              value={form.fan_entity ?? ''}
              onChange={(e) => setForm({ ...form, fan_entity: e.target.value.trim() || null })}
              placeholder="fan.living_room_radiator_fan"
              className="w-full rounded-xl glass-input px-3 py-2 text-xs font-mono"
            />
          </div>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-[11px] text-[#E6D2BA]/65">
            <span>关联房间：</span>
            <select
              value={form.target_room_id}
              onChange={(e) => setForm({ ...form, target_room_id: e.target.value })}
              className="rounded-lg glass-input px-2 py-1 text-[11px]"
            >
              {rooms.length > 0 ? (
                rooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} ({r.id})
                  </option>
                ))
              ) : (
                <option value="entryway">客厅 (entryway)</option>
              )}
            </select>
            <span>· 未开启 Beta 也可先试转验通</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busy || testing}
              onClick={() => handleTest('start')}
              className="inline-flex items-center gap-1 rounded-xl border border-[#91e0bc]/40 bg-emerald-400/15 px-3 py-1.5 text-xs font-medium text-[#A8E8CA] transition hover:bg-emerald-400/25 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" /> 试转 15 秒
            </button>
            <button
              type="button"
              disabled={busy || testing}
              onClick={() => handleTest('stop')}
              className="inline-flex items-center gap-1 rounded-xl glass-button px-3 py-1.5 text-xs text-[#F5E8D8] disabled:opacity-50"
            >
              <Square className="h-3 w-3" /> 立即停风
            </button>
          </div>
        </div>
      </div>

      {/* Speed tiers (adaptive 1-4 gear pills) */}
      <div className="mt-4 grid grid-cols-1 gap-2.5 md:grid-cols-3">
        {renderSpeedField(
          '稳态助热档',
          '有人稳态采暖与余热榨取',
          form.normal_speed_pct,
          (pct) => setForm({ ...form, normal_speed_pct: pct })
        )}
        {renderSpeedField(
          '脉冲速热档',
          '欠温加速 / 到家速暖 / 预热',
          form.boost_speed_pct,
          (pct) => setForm({ ...form, boost_speed_pct: pct })
        )}
        {renderSpeedField(
          '无人预热档',
          '下班前无人快热冲刺',
          form.preheat_unoccupied_speed_pct,
          (pct) => setForm({ ...form, preheat_unoccupied_speed_pct: pct })
        )}
      </div>

      {/* Water temp hysteresis & pulse settings */}
      <div className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-2xl glass-well p-3">
          <label className="block text-[11px] text-[#E6D2BA]/70">启动风扇出水温度 (°C)</label>
          <input
            type="number"
            min={35}
            max={65}
            step={0.5}
            value={form.fan_on_flow_temp}
            onChange={(e) => setForm({ ...form, fan_on_flow_temp: Number(e.target.value) || 46 })}
            className="mt-1 w-full rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums"
          />
        </div>
        <div className="rounded-2xl glass-well p-3">
          <label className="block text-[11px] text-[#E6D2BA]/70">急停风扇出水温度 (°C)</label>
          <input
            type="number"
            min={30}
            max={60}
            step={0.5}
            value={form.fan_off_flow_temp}
            onChange={(e) => setForm({ ...form, fan_off_flow_temp: Number(e.target.value) || 38 })}
            className="mt-1 w-full rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums"
          />
        </div>
        <div className="rounded-2xl glass-well p-3">
          <label className="block text-[11px] text-[#E6D2BA]/70">脉冲增益水温 (+°C)</label>
          <input
            type="number"
            min={0}
            max={10}
            step={0.5}
            value={form.pulse_flow_boost_c}
            onChange={(e) => setForm({ ...form, pulse_flow_boost_c: Number(e.target.value) || 0 })}
            className="mt-1 w-full rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums"
          />
        </div>
        <div className="rounded-2xl glass-well p-3">
          <label className="block text-[11px] text-[#E6D2BA]/70">脉冲触发欠温 (°C)</label>
          <input
            type="number"
            min={0.05}
            max={1.5}
            step={0.05}
            value={form.pulse_deficit_c}
            onChange={(e) => setForm({ ...form, pulse_deficit_c: Number(e.target.value) || 0.2 })}
            className="mt-1 w-full rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums"
          />
        </div>
      </div>

      {/* Daytime 2-stage soft maintain & fan curve offsets */}
      <div className="mt-3 rounded-2xl glass-well p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-medium text-[#FFF9F0]">白天温和保温（高级可选）与风冷曲线</div>
          <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#FFD5A0]">
            <span>启用白天达标温和保温（高最小功率炉型建议关闭，改用 30°C 待机+白天预测唤醒）</span>
            <input
              type="checkbox"
              checked={form.daytime_soft_maintain_enabled ?? false}
              onChange={(e) =>
                setForm({ ...form, daytime_soft_maintain_enabled: e.target.checked })
              }
              className="h-3.5 w-3.5 accent-amber-400"
            />
          </label>
        </div>
        <div className="mt-2.5 grid grid-cols-2 gap-2.5 lg:grid-cols-6">
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">过冲兜底 (+°C)</label>
            <input
              type="number"
              min={0.15}
              max={0.8}
              step={0.05}
              value={form.daytime_overshoot_cut_c ?? 0.3}
              onChange={(e) =>
                setForm({ ...form, daytime_overshoot_cut_c: Number(e.target.value) || 0.3 })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">保温下探 (°C)</label>
            <input
              type="number"
              min={4}
              max={20}
              step={0.5}
              value={form.daytime_maintain_flow_drop_c ?? 10}
              onChange={(e) =>
                setForm({ ...form, daytime_maintain_flow_drop_c: Number(e.target.value) || 10 })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">保温下限 (°C)</label>
            <input
              type="number"
              min={40}
              max={58}
              step={0.5}
              value={form.daytime_maintain_min_flow_c ?? 48}
              onChange={(e) =>
                setForm({ ...form, daytime_maintain_min_flow_c: Number(e.target.value) || 48 })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">保温上限 (°C)</label>
            <input
              type="number"
              min={46}
              max={64}
              step={0.5}
              value={form.daytime_maintain_max_flow_c ?? 56}
              onChange={(e) =>
                setForm({ ...form, daytime_maintain_max_flow_c: Number(e.target.value) || 56 })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">稳态风冷偏置 (°C)</label>
            <input
              type="number"
              min={-10}
              max={0}
              step={0.5}
              value={form.fan_assist_flow_offset_c ?? 0}
              onChange={(e) =>
                setForm({ ...form, fan_assist_flow_offset_c: Number(e.target.value) })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">降坡风冷偏置 (°C)</label>
            <input
              type="number"
              min={-12}
              max={0}
              step={0.5}
              value={form.ramp_down_fan_flow_offset_c ?? -5}
              onChange={(e) =>
                setForm({ ...form, ramp_down_fan_flow_offset_c: Number(e.target.value) })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
        </div>
      </div>

      {/* 3-gear staging & anti-flap protection */}
      <div className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-2">
        <div className="rounded-2xl glass-well p-3">
          <label className="flex cursor-pointer items-center justify-between gap-2 text-xs text-[#F5E8D8]">
            <span>允许有人时按大温差自动上 3 档速热</span>
            <input
              type="checkbox"
              checked={form.allow_occupied_high_speed ?? true}
              onChange={(e) =>
                setForm({ ...form, allow_occupied_high_speed: e.target.checked })
              }
              className="h-4 w-4 accent-amber-400"
            />
          </label>
          <div className="mt-2 flex items-center justify-between gap-2">
            <span className="text-[11px] text-[#E6D2BA]/65">触发 3 档欠温门槛 (°C)</span>
            <input
              type="number"
              min={0.25}
              max={1.2}
              step={0.01}
              value={form.high_speed_deficit_c ?? 0.28}
              onChange={(e) =>
                setForm({ ...form, high_speed_deficit_c: Number(e.target.value) || 0.28 })
              }
              className="w-20 rounded-xl glass-input px-2 py-1 text-right text-xs tabular-nums"
            />
          </div>
        </div>

        <div className="grid grid-cols-3 gap-2.5 rounded-2xl glass-well p-3">
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">降档驻留防抽风 (秒)</label>
            <input
              type="number"
              min={0}
              max={900}
              step={30}
              value={form.gear_downshift_dwell_sec ?? 240}
              onChange={(e) =>
                setForm({ ...form, gear_downshift_dwell_sec: Number(e.target.value) })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">切档冷却间隔 (秒)</label>
            <input
              type="number"
              min={45}
              max={600}
              step={15}
              value={form.gear_change_cooldown_sec ?? 180}
              onChange={(e) =>
                setForm({ ...form, gear_change_cooldown_sec: Number(e.target.value) || 180 })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
          <div>
            <label className="block text-[11px] text-[#E6D2BA]/65">低温停风确认防抖 (秒)</label>
            <input
              type="number"
              min={0}
              max={300}
              step={30}
              value={form.fan_low_flow_confirm_sec ?? 150}
              onChange={(e) =>
                setForm({ ...form, fan_low_flow_confirm_sec: Number(e.target.value) })
              }
              className="mt-1 w-full rounded-xl glass-input px-2 py-1.5 text-xs tabular-nums"
            />
          </div>
        </div>
      </div>

      {/* Strategy flags & quiet hours */}
      <div className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-2">
        <div className="flex flex-col gap-2 rounded-2xl glass-well p-3">
          <label className="flex cursor-pointer items-center justify-between gap-2 text-xs text-[#F5E8D8]">
            <span className="flex items-center gap-1.5">
              <Zap className="h-3.5 w-3.5 text-[#FFD5A0]" /> 启用脉冲前馈加压（含 Kd 刹车衰减）
            </span>
            <input
              type="checkbox"
              checked={form.pulse_burst_enabled}
              onChange={(e) => setForm({ ...form, pulse_burst_enabled: e.target.checked })}
              className="h-4 w-4 accent-amber-400"
            />
          </label>
          <label className="flex cursor-pointer items-center justify-between gap-2 text-xs text-[#F5E8D8]">
            <span>吹风助热期间抑制过早 sensor_lag_hold</span>
            <input
              type="checkbox"
              checked={form.suppress_early_lag_hold_when_fan_on}
              onChange={(e) =>
                setForm({ ...form, suppress_early_lag_hold_when_fan_on: e.target.checked })
              }
              className="h-4 w-4 accent-amber-400"
            />
          </label>
          <label className="flex cursor-pointer items-center justify-between gap-2 text-xs text-[#F5E8D8]">
            <span>允许离家节能期（Eco）联动风扇</span>
            <input
              type="checkbox"
              checked={form.allow_in_eco}
              onChange={(e) => setForm({ ...form, allow_in_eco: e.target.checked })}
              className="h-4 w-4 accent-amber-400"
            />
          </label>
        </div>

        <div className="rounded-2xl glass-well p-3">
          <label className="flex cursor-pointer items-center justify-between gap-2 text-xs text-[#F5E8D8]">
            <span>夜间静音时段强制停风</span>
            <input
              type="checkbox"
              checked={form.quiet_hours_enabled}
              onChange={(e) => setForm({ ...form, quiet_hours_enabled: e.target.checked })}
              className="h-4 w-4 accent-amber-400"
            />
          </label>
          <div className="mt-2.5 grid grid-cols-2 gap-2.5">
            <div>
              <label className="block text-[11px] text-[#E6D2BA]/65">开始（默认 22:00）</label>
              <input
                type="time"
                value={form.quiet_start}
                onChange={(e) => setForm({ ...form, quiet_start: e.target.value })}
                className="mt-1 w-full rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums"
              />
            </div>
            <div>
              <label className="block text-[11px] text-[#E6D2BA]/65">结束（默认 07:00）</label>
              <input
                type="time"
                value={form.quiet_end}
                onChange={(e) => setForm({ ...form, quiet_end: e.target.value })}
                className="mt-1 w-full rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums"
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
