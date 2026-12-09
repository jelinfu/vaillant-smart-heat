import React from 'react';
import { Droplets, Flame, Gauge, Minus, Plus } from 'lucide-react';
import type { ControlSnapshot } from '../../types';

interface BoilerTelemetryCardProps {
  snapshot: ControlSnapshot;
  busy: boolean;
  displayedDhwTemp: number;
  dhwMin: number;
  dhwMax: number;
  dhwIsOn: boolean;
  dhwSyncing: boolean;
  allFaults: string[];
  onNudgeDhwTemp: (delta: number) => void;
  onToggleDhwMode: () => void;
}

const DRIVER_LABELS: Record<string, string> = {
  flow_temp: 'Mode A · 出水温度直控',
  heating_curve: 'Mode B · 动态补偿曲线',
  setpoint_offset: 'Mode C · 虚拟室温偏置',
};

export const BoilerTelemetryCard: React.FC<BoilerTelemetryCardProps> = ({
  snapshot,
  busy,
  displayedDhwTemp,
  dhwMin,
  dhwMax,
  dhwIsOn,
  dhwSyncing,
  allFaults,
  onNudgeDhwTemp,
  onToggleDhwMode,
}) => {
  const { boiler, controller, guard } = snapshot;
  const billing = snapshot.gas_billing_summary;
  const isActiveFlow = snapshot.control_mode === 'active' && controller.active_driver_mode === 'flow_temp';
  const isStandbyHold = isActiveFlow && guard.state === 'deadband_hold';
  const dispatchedValue =
    snapshot.last_applied_output ?? boiler.flow_setpoint ?? controller.recommended_command_value;

  return (
    <div className="flex flex-col justify-between rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-6 lg:col-span-5">
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div
              className={`flex h-9 w-9 items-center justify-center rounded-xl ${
                boiler.dhw_active
                  ? 'bg-sky-500/20 text-sky-400'
                  : boiler.burning
                  ? 'bg-amber-500/20 text-amber-400'
                  : 'bg-slate-800 text-slate-400'
              }`}
            >
              <Flame className="h-5 w-5" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-white">威能锅炉实况</h3>
              <p className="text-xs text-slate-400">
                {DRIVER_LABELS[controller.active_driver_mode] ?? controller.active_driver_mode}
              </p>
            </div>
          </div>
          <span
            className={`rounded-full px-2.5 py-1 text-xs font-medium ${
              boiler.gateway_offline
                ? 'bg-rose-500/20 text-rose-300'
                : boiler.dhw_active
                ? 'bg-sky-500/20 text-sky-300'
                : boiler.burning
                ? 'bg-amber-500/20 text-amber-300'
                : boiler.burn_status_text
                ? boiler.s08_lockout
                  ? 'bg-indigo-500/20 text-indigo-300'
                  : 'bg-slate-800 text-slate-300'
                : 'bg-slate-800 text-slate-400'
            }`}
          >
            {boiler.gateway_offline
              ? '云端断线 · 实体离线'
              : boiler.dhw_active
              ? boiler.modulation_pct != null
                ? `生活热水加热中 · 火力 ${Math.round(boiler.modulation_pct)}%`
                : '生活热水加热中'
              : boiler.burning
              ? boiler.modulation_pct != null
                ? `采暖燃烧中 · 火力 ${Math.round(boiler.modulation_pct)}%`
                : '采暖燃烧中'
              : boiler.burn_status_text || '熄火待机'}
          </span>
        </div>

        <div className="mt-4 grid grid-cols-3 gap-2 sm:gap-2.5">
          <div className="rounded-2xl bg-slate-950/70 p-2.5 sm:p-3">
            <div className="text-[11px] text-slate-400">实时出水</div>
            <div className="mt-1 text-base font-semibold text-white sm:text-lg">
              {boiler.flow_temp !== null && boiler.flow_temp !== undefined ? `${boiler.flow_temp.toFixed(1)}°C` : '--'}
            </div>
          </div>
          <div className="rounded-2xl bg-slate-950/70 p-2.5 sm:p-3">
            <div className="text-[11px] text-slate-400">实时回水</div>
            <div className="mt-1 text-base font-semibold text-white sm:text-lg">
              {boiler.return_temp !== null && boiler.return_temp !== undefined ? `${boiler.return_temp.toFixed(1)}°C` : '--'}
            </div>
          </div>
          <div className="rounded-2xl bg-slate-950/70 p-2.5 sm:p-3">
            <div className="text-[11px] text-slate-400">系统水压</div>
            <div className="mt-1 text-base font-semibold text-white sm:text-lg">
              {boiler.pressure_bar !== null && boiler.pressure_bar !== undefined ? `${boiler.pressure_bar.toFixed(2)} bar` : '--'}
            </div>
          </div>
        </div>

        {(boiler.gas_today_kwh != null || boiler.gas_yesterday_kwh != null || boiler.gas_monthly_kwh != null) && (
          <div className="mt-2 grid grid-cols-3 gap-2 sm:mt-2.5 sm:gap-2.5">
            <div className="rounded-2xl bg-slate-950/70 px-2.5 py-2 sm:px-3 sm:py-2.5">
              <div className="text-[11px] text-slate-400" title="按北京时间每日 00:00 自动清零">
                今日采暖 · 0点起
              </div>
              <div className="mt-0.5 text-sm font-semibold text-amber-300">
                {boiler.gas_today_kwh != null ? `${(boiler.gas_today_kwh / 10).toFixed(2)} m³` : '--'}
              </div>
              {boiler.gas_today_kwh != null && (
                <div className="text-[10px] text-slate-500">
                  {billing?.today_ch_cost_yuan != null ? `≈ ¥${billing.today_ch_cost_yuan.toFixed(2)} · ` : ''}
                  {boiler.gas_today_kwh.toFixed(1)} kWh
                  {(boiler.gas_calibration_factor ?? 1) !== 1
                    ? ` · ×${boiler.gas_calibration_factor}`
                    : ' · 未校准'}
                </div>
              )}
            </div>
            <div className="rounded-2xl bg-slate-950/70 px-2.5 py-2 sm:px-3 sm:py-2.5">
              <div className="text-[11px] text-slate-400">昨日采暖</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-200">
                {boiler.gas_yesterday_kwh != null ? `${(boiler.gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
              </div>
              {boiler.gas_yesterday_kwh != null && (
                <div className="text-[10px] text-slate-500">
                  {billing?.yesterday_ch_cost_yuan != null ? `≈ ¥${billing.yesterday_ch_cost_yuan.toFixed(2)} · ` : ''}
                  {boiler.gas_yesterday_kwh.toFixed(1)} kWh
                </div>
              )}
            </div>
            <div className="rounded-2xl bg-slate-950/70 px-2.5 py-2 sm:px-3 sm:py-2.5">
              <div className="text-[11px] text-slate-400">本月累计</div>
              <div className="mt-0.5 text-sm font-semibold text-slate-200">
                {boiler.gas_monthly_kwh != null ? `${(boiler.gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
              </div>
              {boiler.gas_monthly_kwh != null && (
                <div className="text-[10px] text-slate-500">
                  {billing?.month_ch_cost_yuan != null ? `≈ ¥${billing.month_ch_cost_yuan.toFixed(0)} · ` : ''}
                  {boiler.gas_monthly_kwh.toFixed(0)} kWh
                </div>
              )}
            </div>
          </div>
        )}

        {(boiler.pump_running != null ||
          boiler.fan_running != null ||
          boiler.ebus_ok != null ||
          boiler.wifi_rssi != null ||
          boiler.cloud_connected != null) && (
          <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px]">
            {boiler.cloud_connected != null && (
              <span
                title={boiler.cloud_last_update ? `最近更新：${boiler.cloud_last_update}` : undefined}
                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                  boiler.cloud_connected
                    ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                    : 'border-rose-500/40 bg-rose-500/15 text-rose-300 font-semibold'
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    boiler.cloud_connected ? 'bg-emerald-400' : 'bg-rose-400'
                  }`}
                />
                {boiler.cloud_connected ? '云端在线' : '云端断线'}
                {boiler.cloud_reconnect_count != null && boiler.cloud_reconnect_count > 0
                  ? ` · 重连 ${boiler.cloud_reconnect_count}次`
                  : ''}
              </span>
            )}
            {boiler.pump_running != null && (
              <span
                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                  boiler.pump_running
                    ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                    : 'border-slate-800 bg-slate-950/60 text-slate-400'
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    boiler.pump_running ? 'bg-emerald-400' : 'bg-slate-600'
                  }`}
                />
                水泵 {boiler.pump_running ? '运行' : '停止'}
              </span>
            )}
            {boiler.fan_running != null && (
              <span
                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                  boiler.fan_running
                    ? 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                    : 'border-slate-800 bg-slate-950/60 text-slate-400'
                }`}
              >
                风机{' '}
                {boiler.fan_running
                  ? boiler.fan_speed != null && boiler.fan_speed > 0
                    ? `${boiler.fan_speed}rpm`
                    : '运行'
                  : '停止'}
              </span>
            )}
            {boiler.ebus_ok != null && (
              <span
                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                  boiler.ebus_ok
                    ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                    : 'border-rose-500/40 bg-rose-500/15 text-rose-300 font-semibold'
                }`}
              >
                eBUS {boiler.ebus_ok ? '正常' : '断联'}
              </span>
            )}
            {boiler.wifi_rssi != null && (
              <span
                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                  boiler.wifi_rssi >= -75
                    ? 'border-slate-800 bg-slate-950/60 text-slate-300'
                    : 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                }`}
              >
                Wi-Fi {boiler.wifi_rssi}dBm
              </span>
            )}
            <span
              className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 ${
                allFaults.length > 0
                  ? 'border-rose-500/40 bg-rose-500/15 text-rose-300 font-semibold'
                  : 'border-slate-800 bg-slate-950/60 text-emerald-300/90'
              }`}
            >
              {allFaults.length > 0 ? `故障 ${allFaults.join(',')}` : '无故障'}
            </span>
          </div>
        )}

        {boiler.water_heater_entity && (
          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs">
            <div className="flex items-center gap-2">
              <Droplets className={`h-4 w-4 ${dhwIsOn ? 'text-sky-400' : 'text-slate-500'}`} />
              <span className="font-medium text-slate-200">生活热水</span>
              <button
                type="button"
                disabled={busy}
                onClick={onToggleDhwMode}
                className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition disabled:opacity-50 ${
                  dhwIsOn
                    ? 'border-sky-500/40 bg-sky-500/15 text-sky-300 hover:bg-sky-500/25'
                    : 'border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200'
                }`}
              >
                {dhwIsOn ? '已开启' : '已关闭'}
              </button>
              {dhwSyncing && (
                <span className="animate-pulse text-[11px] text-sky-300/80">同步中…</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={busy || displayedDhwTemp <= dhwMin}
                onClick={() => onNudgeDhwTemp(-0.5)}
                className="flex h-9 w-9 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 transition hover:border-sky-500/50 hover:text-white active:scale-95 disabled:opacity-40"
                title="生活热水降温 0.5°C"
              >
                <Minus className="h-3.5 w-3.5" />
              </button>
              <div className="min-w-[3.4rem] text-center font-semibold text-sky-300">
                {displayedDhwTemp.toFixed(1)}°C
              </div>
              <button
                type="button"
                disabled={busy || displayedDhwTemp >= dhwMax}
                onClick={() => onNudgeDhwTemp(0.5)}
                className="flex h-9 w-9 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 transition hover:border-sky-500/50 hover:text-white active:scale-95 disabled:opacity-40"
                title="生活热水升温 0.5°C"
              >
                <Plus className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Controller Formula Breakdown */}
      <div className="mt-4 rounded-2xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs">
        <div className="flex items-center justify-between text-slate-300">
          <span className="flex items-center gap-1.5 font-medium">
            <Gauge className="h-3.5 w-3.5 text-amber-400" />
            {snapshot.control_mode === 'active'
              ? isActiveFlow
                ? '当前下发水温'
                : '当前下发输出'
              : '双闭环算法建议输出'}
          </span>
          <span className={`text-sm font-bold ${isStandbyHold ? 'text-sky-300' : 'text-amber-300'}`}>
            {snapshot.control_mode === 'active'
              ? `${dispatchedValue} ${isStandbyHold ? '°C 待机滑行' : controller.recommended_command_unit}`
              : `${controller.recommended_command_value} ${controller.recommended_command_unit}`}
          </span>
        </div>
        <div className="mt-2.5 grid grid-cols-4 gap-1.5 text-center">
          <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-slate-500">前馈补偿</div>
            <div className="font-mono text-slate-200">{controller.feedforward_flow_temp}°</div>
          </div>
          <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-slate-500">比例 P</div>
            <div className="font-mono text-slate-200">{controller.p_term >= 0 ? `+${controller.p_term}` : controller.p_term}</div>
          </div>
          <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-slate-500">积分 I</div>
            <div className="font-mono text-slate-200">{controller.i_term >= 0 ? `+${controller.i_term}` : controller.i_term}</div>
          </div>
          <div className="rounded-lg bg-slate-900 px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-slate-500">斜率阻尼 D</div>
            <div className="font-mono text-sky-300">
              {controller.d_term < 0 ? `+${Math.abs(controller.d_term)}` : `-${controller.d_term}`}
            </div>
          </div>
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-[11px] text-slate-400">
          <span>
            近1小时采暖点火：{guard.cycles_last_hour} 次
            <span className="ml-1 text-[10px] text-slate-500">
              ({guard.cycle_count_source === 'hardware' ? '硬件计数' : '软件消抖'})
            </span>
          </span>
          <span>
            {snapshot.control_mode === 'shadow'
              ? '观察模式：仅计算不下发'
              : isStandbyHold
              ? `算法理论值：${controller.recommended_command_value}°C（待机已拦截）`
              : `算法理论值：${controller.recommended_command_value}${
                  controller.active_driver_mode === 'flow_temp' ? '°C' : ''
                }`}
          </span>
        </div>
      </div>
    </div>
  );
};
