import React, { useState } from 'react';
import { Save, Sliders } from 'lucide-react';
import type { ControllerParams, ControlSnapshot } from '../../types';

interface AdvancedParamsSectionProps {
  params: ControllerParams;
  snapshot?: ControlSnapshot | null;
  busy: boolean;
  onChange: (next: ControllerParams) => void;
  onSave: () => Promise<void>;
  onToast: (text: string, ok?: boolean) => void;
}

const PARAM_FIELDS: {
  key: keyof ControllerParams;
  label: string;
  step: number;
  min: number;
  max: number;
  fallback: number;
}[] = [
  { key: 'hysteresis_c', label: '控温死区 (±°C)', step: 0.05, min: 0.05, max: 2.0, fallback: 0.3 },
  { key: 'command_min_interval_sec', label: '网关下发冷却 (秒)', step: 30, min: 30, max: 1800, fallback: 300 },
  { key: 'open_window_drop_c', label: '开窗识别骤降 (°C)', step: 0.1, min: 0.4, max: 5.0, fallback: 1.5 },
  { key: 'max_step_jump_c', label: '单步异常突变拦截 (°C)', step: 0.1, min: 0.5, max: 5.0, fallback: 1.5 },
  { key: 'min_flow_temp', label: '运行最低水温 (°C)', step: 0.5, min: 25, max: 55, fallback: 34 },
  { key: 'standby_flow_temp', label: '休眠/滑行水温 (°C)', step: 0.5, min: 20, max: 45, fallback: 30 },
  { key: 'max_flow_temp', label: '最高安全水温 (°C)', step: 0.5, min: 40, max: 80, fallback: 62 },
  { key: 'curve_slope', label: '补偿曲线斜率', step: 0.01, min: 0.2, max: 4.0, fallback: 1.15 },
  { key: 'curve_intercept', label: '基础水温截距 (°C)', step: 0.5, min: 10, max: 45, fallback: 24 },
  { key: 'kd', label: '升温斜率阻尼 Kd', step: 0.05, min: 0, max: 20, fallback: 2.8 },
  { key: 'estimated_warmup_rate_c_per_h', label: '估算升温速率 (°C/h)', step: 0.05, min: 0.3, max: 4.0, fallback: 1.2 },
  { key: 'retention_days', label: '历史数据保留天数', step: 1, min: 7, max: 365, fallback: 90 },
  { key: 'sensor_stale_minutes', label: '传感器掉线判定 (分钟)', step: 10, min: 10, max: 720, fallback: 120 },
  { key: 'gas_calibration_factor', label: '采暖燃气校准系数', step: 0.005, min: 0.005, max: 10.0, fallback: 1.0 },
  { key: 'dhw_gas_calibration_factor', label: '生活热水燃气校准系数', step: 0.05, min: 0.05, max: 20.0, fallback: 1.0 },
  { key: 'dhw_recovery_min_duration_min', label: '洗浴识别阈值 (分钟)', step: 1, min: 1, max: 60, fallback: 6 },
  { key: 'dhw_recovery_session_gap_min', label: '连续洗浴合并间隔 (分钟)', step: 1, min: 0, max: 60, fallback: 15 },
  { key: 'dhw_recovery_window_min', label: '浴后柔和恢复时长 (分钟)', step: 5, min: 0, max: 120, fallback: 30 },
  { key: 'deficit_relax_c', label: '持续欠温放宽阈值 (°C)', step: 0.05, min: 0.1, max: 1.5, fallback: 0.3 },
  { key: 'deficit_relax_minutes', label: '持续欠温放宽等待 (分钟)', step: 5, min: 0, max: 180, fallback: 30 },
  { key: 'state_restore_window_minutes', label: '重启热状态保留窗口 (分钟)', step: 10, min: 0, max: 720, fallback: 120 },
];

export const AdvancedParamsSection: React.FC<AdvancedParamsSectionProps> = ({
  params,
  snapshot,
  busy,
  onChange,
  onSave,
  onToast,
}) => {
  const [meterYesterdayM3, setMeterYesterdayM3] = useState<string>('');

  return (
    <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
            <Sliders className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-white">3. 暖气片防频繁启停与算法参数微调</h2>
            <p className="text-xs text-slate-400">
              正常情况下由自学习模块自动渐进调优，这里可设置物理硬保护上下限及欠温放宽/重启热恢复策略。
            </p>
          </div>
        </div>
        <button
          disabled={busy}
          onClick={onSave}
          className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-700"
        >
          <Save className="h-4 w-4" /> 更新算法参数
        </button>
      </div>

      <div className="mt-4 rounded-2xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs">
        <label className="flex cursor-pointer items-center gap-2.5 text-slate-200">
          <input
            type="checkbox"
            checked={Boolean(params.auto_apply_learning)}
            onChange={(e) => onChange({ ...params, auto_apply_learning: e.target.checked })}
            className="h-4 w-4 shrink-0 accent-amber-500"
          />
          <span>
            自动应用每日自学习结果（关闭时仅生成「待确认建议」，需你在复盘页手动采纳后才生效，推荐保持关闭）
          </span>
        </label>
      </div>

      <div className="mt-4 grid grid-cols-2 gap-3 text-xs sm:grid-cols-3 lg:grid-cols-5">
        {PARAM_FIELDS.map((field) => (
          <div key={field.key} className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
            <div className="text-[11px] text-slate-400">{field.label}</div>
            <input
              type="number"
              step={field.step}
              min={field.min}
              max={field.max}
              value={Number(params[field.key] ?? field.fallback)}
              onChange={(e) =>
                onChange({
                  ...params,
                  [field.key]: Number(e.target.value),
                })
              }
              className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white focus:border-amber-500 focus:outline-none"
            />
          </div>
        ))}
      </div>

      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs">
        <div className="space-y-0.5">
          <div className="font-medium text-slate-200">燃气表一键反算校准系数</div>
          <div className="text-[11px] text-slate-400">
            当前 HA 昨日采暖原值：
            <span className="font-mono text-amber-300">
              {snapshot?.boiler.gas_raw_yesterday_kwh != null
                ? `${snapshot.boiler.gas_raw_yesterday_kwh.toFixed(1)} kWh`
                : '--'}
            </span>
            ，抄一天燃气表实测用气立方数即可自动反算准确倍率。
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="number"
            step="0.1"
            min="0.1"
            value={meterYesterdayM3}
            onChange={(e) => setMeterYesterdayM3(e.target.value)}
            placeholder="昨日燃气表实测 m³ (如 12.5)"
            className="w-full rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white focus:border-amber-500 focus:outline-none sm:w-52"
          />
          <button
            type="button"
            onClick={() => {
              const rawYest = snapshot?.boiler.gas_raw_yesterday_kwh;
              const meterVal = Number(meterYesterdayM3);
              if (!rawYest || rawYest <= 0) {
                onToast('暂无 HA 昨日采暖原值，请等待数据同步或直接手动填写「燃气读数校准系数」。', false);
                return;
              }
              if (!Number.isFinite(meterVal) || meterVal <= 0) {
                onToast('请先输入昨日燃气表实测耗气立方数（m³），再点击反算。', false);
                return;
              }
              const factor = Math.min(10, Math.max(0.005, Number(((meterVal * 10.0) / rawYest).toFixed(3))));
              onChange({ ...params, gas_calibration_factor: factor });
              onToast(`已反算校准系数为 ${factor}（按 1 m³ ≈ 10 kWh 折算），请点击上方「更新算法参数」保存生效。`, true);
            }}
            className="rounded-xl border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 font-medium text-amber-300 transition hover:bg-amber-500/25"
          >
            反算并填入系数
          </button>
        </div>
      </div>
    </div>
  );
};
