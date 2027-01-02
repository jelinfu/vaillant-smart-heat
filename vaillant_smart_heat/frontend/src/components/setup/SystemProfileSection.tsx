import React, { useState } from 'react';
import { ChevronDown, ChevronUp, Flame, Gauge, RotateCcw, Save, Sliders, Wind } from 'lucide-react';
import type {
  BoilerType,
  ComfortPreset,
  ControlSnapshot,
  ExpertOverrides,
  HeatingSystemProfile,
} from '../../types';

interface SystemProfileSectionProps {
  profile: HeatingSystemProfile;
  snapshot?: ControlSnapshot | null;
  busy: boolean;
  onChange: (next: HeatingSystemProfile) => void;
  onSave: () => Promise<void>;
  onResetOverrides: () => void | Promise<void>;
  onToast: (text: string, ok?: boolean) => void;
}

const BOILER_OPTIONS: {
  value: BoilerType;
  title: string;
  subtitle: string;
  highlight: string;
}[] = [
  {
    value: 'standard_radiator',
    title: '常规炉 + 暖气片（高穿透）',
    subtitle: '最小热功率偏高，避免 <64°C 反复短循环熄火',
    highlight: '有效燃烧钳位 64–70°C · 30°C 零耗气待机 · 15m 斜率预判唤醒',
  },
  {
    value: 'condensing_modulating',
    title: '冷凝炉 + 宽幅调制',
    subtitle: '支持低负荷连续潜热冷凝，适合地暖或大面积暖气片',
    highlight: '38–58°C 连续低温调制 · 更高天气前馈权重',
  },
];

const PRESET_OPTIONS: {
  value: ComfortPreset;
  label: string;
  desc: string;
}[] = [
  { value: 'eco_gentle', label: '柔和省气', desc: '提前收火 · 更注重燃气经济性' },
  { value: 'balanced', label: '均衡舒适', desc: '推荐默认 · 兼顾恒温与护炉' },
  { value: 'fast_penetrate', label: '强劲穿透', desc: '响应更快 · 适合寒潮大户型' },
];

const OVERRIDE_FIELDS: {
  key: keyof ExpertOverrides;
  label: string;
  step: number;
  min: number;
  max: number;
  unit?: string;
}[] = [
  { key: 'min_active_flow_temp', label: '有效燃烧最低水温', step: 0.5, min: 30, max: 75, unit: '°C' },
  { key: 'max_flow_temp', label: '最高安全出水温度', step: 0.5, min: 40, max: 80, unit: '°C' },
  { key: 'standby_flow_temp', label: '待机滑行目标水温', step: 0.5, min: 20, max: 45, unit: '°C' },
  { key: 'upper_deadband_c', label: '上死区关火阈值', step: 0.01, min: 0.05, max: 1.0, unit: '°C' },
  { key: 'wake_margin_c', label: '下死区唤醒裕度', step: 0.01, min: 0.02, max: 1.0, unit: '°C' },
  { key: 'kp', label: '比例增益 Kp', step: 0.1, min: 0.1, max: 20 },
  { key: 'ki', label: '积分增益 Ki', step: 0.05, min: 0, max: 5.0 },
  { key: 'kd', label: '斜率阻尼 Kd', step: 0.1, min: 0, max: 20 },
  { key: 'forecast_weight', label: '天气预报前馈权重', step: 0.05, min: 0, max: 1 },
  { key: 'command_min_interval_sec', label: '网关下发冷却', step: 30, min: 30, max: 1800, unit: 's' },
  { key: 'open_window_drop_c', label: '开窗识别骤降', step: 0.1, min: 0.4, max: 5.0, unit: '°C' },
  { key: 'open_window_window_min', label: '开窗检测窗口', step: 1, min: 3, max: 30, unit: '分' },
  { key: 'max_step_jump_c', label: '单步异常突变拦截', step: 0.1, min: 0.5, max: 5.0, unit: '°C' },
  { key: 'trv_rise_rate_alert_c_per_min', label: 'TRV 憋闷温升告警', step: 0.1, min: 0.5, max: 10, unit: '°C/m' },
  { key: 'sensor_stale_minutes', label: '传感器掉线判定', step: 10, min: 10, max: 720, unit: '分' },
  { key: 'dhw_recovery_min_duration_min', label: '洗浴识别阈值', step: 1, min: 1, max: 60, unit: '分' },
  { key: 'dhw_recovery_session_gap_min', label: '洗浴合并间隔', step: 1, min: 0, max: 60, unit: '分' },
  { key: 'dhw_recovery_window_min', label: '浴后柔和恢复时长', step: 5, min: 0, max: 120, unit: '分' },
  { key: 'deficit_relax_c', label: '持续欠温放宽阈值', step: 0.05, min: 0.1, max: 1.5, unit: '°C' },
  { key: 'deficit_relax_minutes', label: '持续欠温放宽等待', step: 5, min: 0, max: 180, unit: '分' },
  { key: 'state_restore_window_minutes', label: '重启热状态保留窗', step: 10, min: 0, max: 720, unit: '分' },
  { key: 'fan_on_flow_temp', label: '风扇启动水温阈值', step: 0.5, min: 35, max: 65, unit: '°C' },
  { key: 'fan_off_flow_temp', label: '风扇停风水温阈值', step: 0.5, min: 30, max: 60, unit: '°C' },
  { key: 'fan_low_flow_confirm_sec', label: '低温停风确认延时', step: 10, min: 0, max: 300, unit: 's' },
];

export const SystemProfileSection: React.FC<SystemProfileSectionProps> = ({
  profile,
  snapshot,
  busy,
  onChange,
  onSave,
  onResetOverrides,
  onToast,
}) => {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [meterYesterdayM3, setMeterYesterdayM3] = useState('');
  const resolved = snapshot?.resolved_profile;
  const overrides = profile.expert_overrides ?? {};
  const activeOverrideCount = OVERRIDE_FIELDS.filter(
    (f) => overrides[f.key] !== undefined && overrides[f.key] !== null
  ).length;

  const updateOverride = (key: keyof ExpertOverrides, rawValue: string) => {
    const nextOverrides: ExpertOverrides = { ...overrides };
    if (rawValue.trim() === '') {
      nextOverrides[key] = null;
    } else {
      const num = Number(rawValue);
      if (Number.isFinite(num)) {
        nextOverrides[key] = num;
      }
    }
    onChange({ ...profile, expert_overrides: nextOverrides });
  };

  return (
    <div className="glass-surface rounded-[28px] p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/15 text-amber-400">
            <Sliders className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">3. 锅炉物理画像与舒适预设</h2>
            <p className="text-xs text-[#D8C2AA]/72">
              只需选择锅炉类型与舒适偏好；底层参数由策略自动推导。专家覆盖项在标注的安全范围内直接生效，无额外隐藏限制。
            </p>
          </div>
        </div>
        <button
          type="button"
          disabled={busy}
          onClick={onSave}
          className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-4 py-2 text-xs font-semibold disabled:opacity-50"
        >
          <Save className="h-4 w-4" /> 保存画像配置
        </button>
      </div>

      {/* Boiler physics strategy cards */}
      <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2">
        {BOILER_OPTIONS.map((opt) => {
          const selected = profile.boiler_type === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              onClick={() => onChange({ ...profile, boiler_type: opt.value })}
              className={`glass-press rounded-2xl border p-4 text-left transition-colors duration-150 ${
                selected
                  ? 'border-[#ffce8c]/50 bg-amber-400/14 shadow-[inset_0_1px_0_rgba(255,248,236,0.22)]'
                  : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40 hover:border-[#ffe8cc]/[0.24]'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  {opt.value === 'standard_radiator' ? (
                    <Flame className={`h-4 w-4 ${selected ? 'text-[#FFD5A0]' : 'text-[#D8C2AA]/72'}`} />
                  ) : (
                    <Wind className={`h-4 w-4 ${selected ? 'text-[#BEE4F5]' : 'text-[#D8C2AA]/72'}`} />
                  )}
                  <span className="text-sm font-semibold text-[#FFF9F0]">{opt.title}</span>
                </div>
                {selected && (
                  <span className="rounded-full border border-[#ffce8c]/40 bg-amber-400/20 px-2 py-0.5 text-[10px] font-semibold text-[#FFD5A0]">
                    当前选用
                  </span>
                )}
              </div>
              <p className="mt-1.5 text-xs text-[#E6D2BA]/85">{opt.subtitle}</p>
              <div className="mt-2 text-[11px] font-medium text-[#FFD5A0]/90">{opt.highlight}</div>
            </button>
          );
        })}
      </div>

      {/* Comfort preset pills */}
      <div className="mt-4">
        <div className="mb-2 text-xs font-medium text-[#E6D2BA]">舒适偏好预设</div>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          {PRESET_OPTIONS.map((p) => {
            const selected = profile.comfort_preset === p.value;
            return (
              <button
                key={p.value}
                type="button"
                onClick={() => onChange({ ...profile, comfort_preset: p.value })}
                className={`glass-press rounded-xl border px-3.5 py-2.5 text-left transition-colors duration-150 ${
                  selected
                    ? 'border-[#ffce8c]/45 bg-amber-400/16 text-[#FFF9F0]'
                    : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40 text-[#E6D2BA] hover:text-[#FFF9F0]'
                }`}
              >
                <div className="text-xs font-semibold">{p.label}</div>
                <div className="mt-0.5 text-[11px] text-[#D8C2AA]/72">{p.desc}</div>
              </button>
            );
          })}
        </div>
      </div>

      {/* Live effective summary bar */}
      {resolved && (
        <div className="mt-4 flex flex-wrap items-center gap-2 rounded-2xl glass-well px-3.5 py-2.5 text-[11px] text-[#F5E8D8]">
          <span className="inline-flex items-center gap-1 font-medium text-[#FFD5A0]">
            <Gauge className="h-3.5 w-3.5" /> 当前实际生效参数：
          </span>
          <span className="glass-pill rounded-full px-2 py-0.5 tabular-nums">
            出水 {resolved.min_active_flow_temp}–{resolved.max_flow_temp}°C
          </span>
          <span className="glass-pill rounded-full px-2 py-0.5 tabular-nums">
            待机 {resolved.standby_flow_temp}°C
          </span>
          <span className="glass-pill rounded-full px-2 py-0.5 tabular-nums">
            上死区 +{resolved.upper_deadband_c}°C
          </span>
          <span className="glass-pill rounded-full px-2 py-0.5 tabular-nums">
            唤醒 -{resolved.wake_margin_c}°C
          </span>
          <span className="glass-pill rounded-full px-2 py-0.5 font-mono tabular-nums">
            Kp {resolved.kp} / Ki {resolved.ki} / Kd {resolved.kd}
          </span>
          {resolved.overridden_fields.length > 0 && (
            <span className="rounded-full border border-amber-300/40 bg-amber-400/18 px-2 py-0.5 font-medium text-amber-200">
              已覆盖 {resolved.overridden_fields.length} 项
            </span>
          )}
        </div>
      )}

      {/* Learned curve & retention */}
      <div className="mt-4 grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
        <div className="rounded-xl glass-well p-3">
          <label htmlFor="profile-curve-slope" className="block text-[11px] text-[#D8C2AA]/72">
            补偿曲线斜率 (自学习)
          </label>
          <input
            id="profile-curve-slope"
            type="number"
            step="0.01"
            min="0.2"
            max="4.0"
            value={profile.curve_slope}
            onChange={(e) => onChange({ ...profile, curve_slope: Number(e.target.value) })}
            className="mt-1.5 w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
          />
        </div>
        <div className="rounded-xl glass-well p-3">
          <label htmlFor="profile-curve-intercept" className="block text-[11px] text-[#D8C2AA]/72">
            基础水温截距 °C (自学习)
          </label>
          <input
            id="profile-curve-intercept"
            type="number"
            step="0.5"
            min="15"
            max="48"
            value={profile.curve_intercept}
            onChange={(e) => onChange({ ...profile, curve_intercept: Number(e.target.value) })}
            className="mt-1.5 w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
          />
        </div>
        <div className="rounded-xl glass-well p-3">
          <label htmlFor="profile-warmup-rate" className="block text-[11px] text-[#D8C2AA]/72">
            晨间预热速度 °C/h
          </label>
          <input
            id="profile-warmup-rate"
            type="number"
            step="0.05"
            min="0.3"
            max="4.0"
            value={profile.estimated_warmup_rate_c_per_h}
            onChange={(e) =>
              onChange({ ...profile, estimated_warmup_rate_c_per_h: Number(e.target.value) })
            }
            className="mt-1.5 w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
          />
        </div>
        <div className="rounded-xl glass-well p-3">
          <label htmlFor="profile-retention-days" className="block text-[11px] text-[#D8C2AA]/72">
            历史数据保留天数
          </label>
          <input
            id="profile-retention-days"
            type="number"
            step="1"
            min="7"
            max="365"
            value={profile.retention_days}
            onChange={(e) => onChange({ ...profile, retention_days: Number(e.target.value) })}
            className="mt-1.5 w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
          />
        </div>
      </div>

      {/* Auto-apply learning toggle */}
      <div className="mt-3 rounded-2xl glass-well p-3.5 text-xs">
        <label className="flex cursor-pointer items-center gap-2.5 text-[#F5E8D8]">
          <input
            type="checkbox"
            checked={Boolean(profile.auto_apply_learning)}
            onChange={(e) => onChange({ ...profile, auto_apply_learning: e.target.checked })}
            className="h-4 w-4 shrink-0 accent-amber-500"
          />
          <span>
            自动应用每日自学习结果（自学习仅校准曲线斜率、截距与预热速度，绝不改动死区或 PID 增益；推荐保持关闭）
          </span>
        </label>
      </div>

      {/* Gas meter calibration calculator */}
      <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-12">
        <div className="rounded-xl glass-well p-3 text-xs md:col-span-3">
          <div className="text-[11px] text-[#D8C2AA]/72">采暖燃气校准系数</div>
          <input
            type="number"
            step="0.005"
            min="0.005"
            max="10"
            value={profile.gas_calibration_factor}
            onChange={(e) =>
              onChange({ ...profile, gas_calibration_factor: Number(e.target.value) })
            }
            className="mt-1.5 w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
          />
        </div>
        <div className="rounded-xl glass-well p-3 text-xs md:col-span-3">
          <div className="text-[11px] text-[#D8C2AA]/72">生活热水校准系数</div>
          <input
            type="number"
            step="0.05"
            min="0.05"
            max="20"
            value={profile.dhw_gas_calibration_factor}
            onChange={(e) =>
              onChange({ ...profile, dhw_gas_calibration_factor: Number(e.target.value) })
            }
            className="mt-1.5 w-full rounded-lg glass-input px-2.5 py-1.5 font-mono tabular-nums text-[#FFF9F0]"
          />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl glass-well p-3 text-xs md:col-span-6">
          <div className="space-y-0.5">
            <div className="font-medium text-[#F5E8D8]">燃气表一键反算</div>
            <div className="text-[11px] text-[#D8C2AA]/72">
              昨日原值：
              <span className="font-mono tabular-nums text-[#FFD5A0]">
                {snapshot?.boiler.gas_raw_yesterday_kwh != null
                  ? `${snapshot.boiler.gas_raw_yesterday_kwh.toFixed(1)} kWh`
                  : '--'}
              </span>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="number"
              step="0.1"
              min="0.1"
              value={meterYesterdayM3}
              onChange={(e) => setMeterYesterdayM3(e.target.value)}
              placeholder="实测 m³ (如 12.5)"
              className="w-36 rounded-xl glass-input px-2.5 py-1.5 text-xs tabular-nums text-[#FFF9F0]"
            />
            <button
              type="button"
              onClick={() => {
                const rawYest = snapshot?.boiler.gas_raw_yesterday_kwh;
                const meterVal = Number(meterYesterdayM3);
                if (!rawYest || rawYest <= 0) {
                  onToast('暂无 HA 昨日采暖原值，请等待数据同步或直接手动填写系数。', false);
                  return;
                }
                if (!Number.isFinite(meterVal) || meterVal <= 0) {
                  onToast('请先输入昨日燃气表实测耗气立方数（m³）。', false);
                  return;
                }
                const factor = Math.min(
                  10,
                  Math.max(0.005, Number(((meterVal * 10.0) / rawYest).toFixed(3)))
                );
                onChange({ ...profile, gas_calibration_factor: factor });
                onToast(`已反算校准系数为 ${factor}（按 1 m³ ≈ 10 kWh 折算），请点击「保存画像配置」生效。`, true);
              }}
              className="glass-press rounded-xl border border-amber-300/35 bg-amber-400/15 px-3 py-1.5 font-medium text-[#FFD5A0] transition-colors duration-150 hover:bg-amber-500/25"
            >
              反算并填入
            </button>
          </div>
        </div>
      </div>

      {/* Default-collapsed Expert Overrides Drawer */}
      <div className="mt-4 rounded-2xl border border-[#ffe8cc]/[0.12] bg-[#140d09]/40">
        <button
          type="button"
          onClick={() => setDrawerOpen((v) => !v)}
          className="flex w-full items-center justify-between px-4 py-3 text-left text-xs font-medium text-[#F5E8D8] transition-colors duration-150 hover:bg-[#fff0dc]/[0.04]"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span>专家参数覆盖抽屉（留空则自动跟随预设）</span>
            {activeOverrideCount > 0 && (
              <span className="rounded-full border border-amber-300/40 bg-amber-400/18 px-2 py-0.5 text-[10px] font-semibold tabular-nums text-[#FFE1B3]">
                当前有 {activeOverrideCount} 项手动覆盖
              </span>
            )}
          </div>
          {drawerOpen ? (
            <ChevronUp className="h-4 w-4 text-[#D8C2AA]/72" />
          ) : (
            <ChevronDown className="h-4 w-4 text-[#D8C2AA]/72" />
          )}
        </button>

        {drawerOpen && (
          <div className="border-t border-[#ffe8cc]/[0.09] p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#D8C2AA]/72">
              <span>所有填写的覆盖值在输入框标注的安全范围内直接生效，无额外隐藏限制。留空即可恢复跟随上方预设。</span>
              <button
                type="button"
                disabled={busy || activeOverrideCount === 0}
                onClick={onResetOverrides}
                className="glass-press inline-flex items-center gap-1 rounded-xl border border-amber-300/35 bg-amber-400/12 px-3 py-1.5 font-medium text-[#FFE1B3] transition-colors duration-150 hover:bg-amber-400/22 disabled:opacity-40"
              >
                <RotateCcw className="h-3 w-3" /> 恢复推荐预设（清空手动覆盖）
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2.5 text-xs sm:grid-cols-3 lg:grid-cols-4">
              {OVERRIDE_FIELDS.map((field) => {
                const rawOverride = overrides[field.key];
                const isOverridden = rawOverride !== undefined && rawOverride !== null;
                const resolvedValue = resolved ? resolved[field.key] : undefined;
                const presetPlaceholder =
                  resolvedValue !== undefined ? `预设 ${String(resolvedValue)}` : '跟随预设';
                const inputId = `override-${field.key}`;
                return (
                  <div
                    key={field.key}
                    className={`rounded-xl border p-2.5 ${
                      isOverridden
                        ? 'border-amber-300/45 bg-amber-400/[0.08]'
                        : 'border-[#ffe8cc]/[0.08] bg-[#fff0dc]/[0.03]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1 text-[10px]">
                      <label htmlFor={inputId} className="truncate text-[#E6D2BA]">
                        {field.label}
                        {field.unit ? ` (${field.unit})` : ''}
                      </label>
                      {isOverridden && (
                        <span className="shrink-0 rounded bg-amber-400/25 px-1 py-0.5 text-[9px] font-semibold text-[#FFE1B3]">
                          覆盖
                        </span>
                      )}
                    </div>
                    <input
                      id={inputId}
                      type="number"
                      step={field.step}
                      min={field.min}
                      max={field.max}
                      placeholder={presetPlaceholder}
                      value={isOverridden ? String(rawOverride) : ''}
                      onChange={(e) => updateOverride(field.key, e.target.value)}
                      className="mt-1.5 w-full rounded-lg glass-input px-2 py-1 font-mono text-xs tabular-nums text-[#FFF9F0] placeholder:text-[#D8C2AA]/45"
                    />
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
