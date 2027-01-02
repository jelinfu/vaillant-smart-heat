import React, { useEffect, useState } from 'react';
import { Droplets, Fan, Flame, Gauge, Minus, Plus } from 'lucide-react';
import { GlassGlintLayer, useGlassGlint } from '../GlassGlintLayer';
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
  const { boiler, strategy, thermal } = snapshot;
  const fans = (snapshot.fans ?? []).filter((f) => f.enabled && f.state !== 'disabled');
  const activeFans = fans.filter((f) => f.fan_on);
  const billing = snapshot.gas_billing_summary;
  const isActiveFlow = snapshot.control_mode === 'active' && strategy.active_driver_mode === 'flow_temp';
  const isStandbyHold = isActiveFlow && thermal.state === 'standby_coast';
  const dispatchedValue =
    snapshot.last_applied_output ?? boiler.flow_setpoint ?? strategy.recommended_command_value;

  const { orbRef: cardGlintRef, glintHandlers: cardGlintHandlers } = useGlassGlint();
  const [showDhwSyncing, setShowDhwSyncing] = useState(false);

  useEffect(() => {
    if (!dhwSyncing) {
      setShowDhwSyncing(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setShowDhwSyncing(true);
    }, 280);
    return () => window.clearTimeout(timer);
  }, [dhwSyncing]);

  const hardwareItems: React.ReactNode[] = [];
  if (boiler.cloud_connected != null) {
    hardwareItems.push(
      <span
        key="cloud"
        title={boiler.cloud_last_update ? `最近更新：${boiler.cloud_last_update}` : undefined}
        className={
          boiler.cloud_connected
            ? 'inline-flex items-center gap-1.5 text-[#E6D2BA]/88'
            : 'inline-flex items-center gap-1 rounded-full border border-rose-300/45 bg-rose-500/20 px-2 py-0.5 font-semibold text-rose-200'
        }
      >
        <span
          className={`h-1.5 w-1.5 rounded-full ${
            boiler.cloud_connected ? 'bg-[#70CAA1]' : 'bg-rose-400'
          }`}
        />
        {boiler.cloud_connected ? '云端在线' : '云端断线'}
        {boiler.cloud_reconnect_count != null && boiler.cloud_reconnect_count > 0
          ? ` · 重连 ${boiler.cloud_reconnect_count}次`
          : ''}
      </span>
    );
  }
  if (boiler.pump_running != null) {
    hardwareItems.push(
      <span key="pump" className={boiler.pump_running ? 'text-[#E6D2BA]/88' : 'text-[#D8C2AA]/62'}>
        水泵 {boiler.pump_running ? '运行' : '停止'}
      </span>
    );
  }
  if (boiler.fan_running != null) {
    hardwareItems.push(
      <span key="fan" className={boiler.fan_running ? 'text-[#E6D2BA]/88' : 'text-[#D8C2AA]/62'}>
        风机{' '}
        {boiler.fan_running
          ? boiler.fan_speed != null && boiler.fan_speed > 0
            ? `${boiler.fan_speed}rpm`
            : '运行'
          : '停止'}
      </span>
    );
  }
  if (boiler.ebus_ok != null) {
    hardwareItems.push(
      <span
        key="ebus"
        className={
          boiler.ebus_ok
            ? 'text-[#D8C2AA]/78'
            : 'rounded-full border border-rose-300/45 bg-rose-500/20 px-2 py-0.5 font-semibold text-rose-200'
        }
      >
        eBUS {boiler.ebus_ok ? '正常' : '断联'}
      </span>
    );
  }
  if (boiler.wifi_rssi != null) {
    hardwareItems.push(
      <span
        key="wifi"
        className={
          boiler.wifi_rssi >= -75
            ? 'text-[#D8C2AA]/78'
            : 'rounded-full border border-amber-300/40 bg-amber-400/18 px-2 py-0.5 font-medium text-[#FFD5A0]'
        }
      >
        {boiler.wifi_rssi}dBm
      </span>
    );
  }
  hardwareItems.push(
    <span
      key="faults"
      className={
        allFaults.length > 0
          ? 'rounded-full border border-rose-300/45 bg-rose-500/20 px-2 py-0.5 font-semibold text-rose-200'
          : 'text-[#E6D2BA]/80'
      }
    >
      {allFaults.length > 0 ? `故障 ${allFaults.join(',')}` : '无故障'}
    </span>
  );

  return (
    <div
      {...cardGlintHandlers}
      className="glass-surface flex flex-col justify-between rounded-[30px] p-5 sm:p-6 lg:col-span-5"
    >
      <GlassGlintLayer orbRef={cardGlintRef} />
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div
              className={`flex h-9 w-9 items-center justify-center rounded-2xl border shadow-[inset_0_1px_0_rgba(255,248,236,0.24)] ${
                boiler.dhw_active
                  ? 'border-sky-200/35 bg-sky-400/18 text-[#BEE4F5]'
                  : boiler.burning
                  ? 'border-[#ffce8c]/40 bg-amber-400/18 text-[#FFD5A0]'
                  : 'border-[#ffe8cc]/[0.14] bg-[#fff0dc]/[0.07] text-[#E6D2BA]'
              }`}
            >
              <Flame className="h-5 w-5" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-[#FFF9F0]">威能锅炉实况</h3>
              <p className="text-xs text-[#E6D2BA]/70">
                {DRIVER_LABELS[strategy.active_driver_mode] ?? strategy.active_driver_mode}
              </p>
            </div>
          </div>
          <span
            className={`rounded-full border px-2.5 py-1 text-xs font-medium shadow-[inset_0_1px_0_rgba(255,248,236,0.18)] ${
              boiler.gateway_offline
                ? 'border-rose-300/35 bg-rose-500/18 text-rose-200'
                : boiler.dhw_active
                ? 'border-sky-200/35 bg-sky-400/18 text-[#BEE4F5]'
                : boiler.burning
                ? 'border-[#ffce8c]/40 bg-amber-400/18 text-[#FFD5A0]'
                : boiler.burn_status_text
                ? boiler.s08_lockout
                  ? 'border-indigo-300/35 bg-indigo-400/18 text-indigo-200'
                  : 'border-[#ffe8cc]/[0.14] bg-[#fff0dc]/[0.07] text-[#F5E8D8]'
                : 'border-[#91e0bc]/30 bg-emerald-400/12 text-[#A8E8CA]'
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

        {fans.length > 0 && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <span
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                activeFans.length > 0
                  ? 'border-[#ffce8c]/40 bg-amber-400/15 text-[#FFD5A0]'
                  : 'border-[#ffe8cc]/[0.14] bg-[#fff0dc]/[0.06] text-[#E6D2BA]/80'
              }`}
            >
              <Fan className="h-3 w-3" />
              {activeFans.length > 0
                ? `暖气风扇助吹中 (${activeFans.length}/${fans.length} 房间)：${activeFans
                    .map((f) => `${f.room_name} ${f.gear_label ?? `${f.target_speed_pct}%`}`)
                    .join(' · ')}`
                : `暖气风扇待命（${fans.length} 个房间已接入 · 单向协同）`}
            </span>
          </div>
        )}

        <div className="mt-4 grid grid-cols-3 gap-2 sm:gap-2.5">
          <div className="glass-well rounded-2xl p-2.5 sm:p-3">
            <div className="text-[11px] text-[#E6D2BA]/70">实时出水</div>
            <div className="mt-1 text-base font-semibold tabular-nums text-[#FFF9F0] sm:text-lg">
              {boiler.flow_temp !== null && boiler.flow_temp !== undefined ? `${boiler.flow_temp.toFixed(1)}°C` : '--'}
            </div>
          </div>
          <div className="glass-well rounded-2xl p-2.5 sm:p-3">
            <div className="text-[11px] text-[#E6D2BA]/70">实时回水</div>
            <div className="mt-1 text-base font-semibold tabular-nums text-[#FFF9F0] sm:text-lg">
              {boiler.return_temp !== null && boiler.return_temp !== undefined ? `${boiler.return_temp.toFixed(1)}°C` : '--'}
            </div>
          </div>
          <div className="glass-well rounded-2xl p-2.5 sm:p-3">
            <div className="text-[11px] text-[#E6D2BA]/70">系统水压</div>
            <div className="mt-1 text-base font-semibold tabular-nums text-[#FFF9F0] sm:text-lg">
              {boiler.pressure_bar !== null && boiler.pressure_bar !== undefined ? `${boiler.pressure_bar.toFixed(2)} bar` : '--'}
            </div>
          </div>
        </div>

        {(boiler.gas_today_kwh != null || boiler.gas_yesterday_kwh != null || boiler.gas_monthly_kwh != null) && (
          <div className="mt-2 grid grid-cols-3 gap-2 sm:mt-2.5 sm:gap-2.5">
            <div className="glass-well rounded-2xl px-2.5 py-2 sm:px-3 sm:py-2.5">
              <div className="text-[11px] text-[#E6D2BA]/70" title="按北京时间每日 00:00 自动清零">
                今日采暖 · 0点起
              </div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-[#FFD5A0]">
                {boiler.gas_today_kwh != null ? `${(boiler.gas_today_kwh / 10).toFixed(2)} m³` : '--'}
              </div>
              {boiler.gas_today_kwh != null && (
                <div className="text-[10px] tabular-nums text-[#D8C2AA]/65">
                  {billing?.today_ch_cost_yuan != null ? `≈ ¥${billing.today_ch_cost_yuan.toFixed(2)} · ` : ''}
                  {boiler.gas_today_kwh.toFixed(1)} kWh
                  {(boiler.gas_calibration_factor ?? 1) !== 1
                    ? ` · ×${boiler.gas_calibration_factor}`
                    : ' · 未校准'}
                </div>
              )}
            </div>
            <div className="glass-well rounded-2xl px-2.5 py-2 sm:px-3 sm:py-2.5">
              <div className="text-[11px] text-[#E6D2BA]/70">昨日采暖</div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-[#FFF9F0]">
                {boiler.gas_yesterday_kwh != null ? `${(boiler.gas_yesterday_kwh / 10).toFixed(2)} m³` : '--'}
              </div>
              {boiler.gas_yesterday_kwh != null && (
                <div className="text-[10px] tabular-nums text-[#D8C2AA]/65">
                  {billing?.yesterday_ch_cost_yuan != null ? `≈ ¥${billing.yesterday_ch_cost_yuan.toFixed(2)} · ` : ''}
                  {boiler.gas_yesterday_kwh.toFixed(1)} kWh
                </div>
              )}
            </div>
            <div className="glass-well rounded-2xl px-2.5 py-2 sm:px-3 sm:py-2.5">
              <div className="text-[11px] text-[#E6D2BA]/70">本月累计</div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-[#FFF9F0]">
                {boiler.gas_monthly_kwh != null ? `${(boiler.gas_monthly_kwh / 10).toFixed(1)} m³` : '--'}
              </div>
              {boiler.gas_monthly_kwh != null && (
                <div className="text-[10px] tabular-nums text-[#D8C2AA]/65">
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
          <div className="mt-2.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-2xl border border-[#ffe8cc]/[0.09] bg-[#140d09]/34 px-3 py-2 text-[11px] tabular-nums text-[#D8C2AA]/78">
            {hardwareItems.map((node, idx) => (
              <React.Fragment key={idx}>
                {idx > 0 && (
                  <span className="text-[#ffe8cc]/20" aria-hidden="true">
                    ·
                  </span>
                )}
                {node}
              </React.Fragment>
            ))}
          </div>
        )}

        {boiler.water_heater_entity && (
          <div className="glass-well mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-2xl px-3 py-2 text-xs">
            <div className="flex items-center gap-2">
              <Droplets className={`h-4 w-4 ${dhwIsOn ? 'text-[#BEE4F5]' : 'text-[#D8C2AA]/50'}`} />
              <span className="font-medium text-[#FFF9F0]">生活热水</span>
              <button
                type="button"
                disabled={busy}
                onClick={onToggleDhwMode}
                className={`glass-press rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors duration-150 disabled:opacity-50 ${
                  dhwIsOn
                    ? 'border-sky-200/35 bg-sky-400/18 text-[#BEE4F5] shadow-[inset_0_1px_0_rgba(255,248,236,0.22)] hover:bg-sky-400/28'
                    : 'border-[#ffe8cc]/[0.14] bg-[#fff0dc]/[0.06] text-[#E6D2BA]/75 hover:text-[#FFF9F0]'
                }`}
              >
                {dhwIsOn ? '已开启' : '已关闭'}
              </button>
              {showDhwSyncing && (
                <span className="animate-pulse text-[11px] text-[#BEE4F5]/85">同步中…</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={busy || displayedDhwTemp <= dhwMin}
                onClick={() => onNudgeDhwTemp(-0.5)}
                className="glass-button flex h-9 w-9 items-center justify-center rounded-xl text-[#FFF9F0] hover:border-sky-200/45 disabled:opacity-40"
                aria-label="生活热水降温 0.5 摄氏度"
                title="生活热水降温 0.5°C"
              >
                <Minus className="h-3.5 w-3.5" />
              </button>
              <div className="min-w-[3.4rem] text-center font-semibold tabular-nums text-[#BEE4F5]">
                {displayedDhwTemp.toFixed(1)}°C
              </div>
              <button
                type="button"
                disabled={busy || displayedDhwTemp >= dhwMax}
                onClick={() => onNudgeDhwTemp(0.5)}
                className="glass-button flex h-9 w-9 items-center justify-center rounded-xl text-[#FFF9F0] hover:border-sky-200/45 disabled:opacity-40"
                aria-label="生活热水升温 0.5 摄氏度"
                title="生活热水升温 0.5°C"
              >
                <Plus className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Controller Formula Breakdown */}
      <div className="glass-well mt-4 rounded-2xl p-3.5 text-xs">
        <div className="flex items-center justify-between text-[#F5E8D8]">
          <span className="flex items-center gap-1.5 font-medium">
            <Gauge className="h-3.5 w-3.5 text-[#FFD5A0]" />
            {snapshot.control_mode === 'active'
              ? isActiveFlow
                ? '当前下发水温'
                : '当前下发输出'
              : '双闭环算法建议输出'}
          </span>
          <span className={`text-sm font-bold tabular-nums ${isStandbyHold ? 'text-[#A8E8CA]' : 'text-[#FFD5A0]'}`}>
            {snapshot.control_mode === 'active'
              ? `${dispatchedValue} ${isStandbyHold ? '°C 待机滑行' : strategy.recommended_command_unit}`
              : `${strategy.recommended_command_value} ${strategy.recommended_command_unit}`}
          </span>
        </div>
        <div className="mt-2.5 grid grid-cols-4 gap-1.5 text-center">
          <div className="rounded-xl border border-[#ffe8cc]/[0.10] bg-[#fff4e6]/[0.045] px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-[#E6D2BA]/65">前馈补偿</div>
            <div className="font-mono tabular-nums text-[#FFF9F0]">{strategy.feedforward_flow_temp}°</div>
          </div>
          <div className="rounded-xl border border-[#ffe8cc]/[0.10] bg-[#fff4e6]/[0.045] px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-[#E6D2BA]/65">比例 P</div>
            <div className="font-mono tabular-nums text-[#FFF9F0]">{strategy.p_term >= 0 ? `+${strategy.p_term}` : strategy.p_term}</div>
          </div>
          <div className="rounded-xl border border-[#ffe8cc]/[0.10] bg-[#fff4e6]/[0.045] px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-[#E6D2BA]/65">积分 I</div>
            <div className="font-mono tabular-nums text-[#FFF9F0]">{strategy.i_term >= 0 ? `+${strategy.i_term}` : strategy.i_term}</div>
          </div>
          <div className="rounded-xl border border-[#ffe8cc]/[0.10] bg-[#fff4e6]/[0.045] px-1.5 py-1.5 sm:px-2">
            <div className="text-[10px] text-[#E6D2BA]/65">斜率阻尼 D</div>
            <div className="font-mono tabular-nums text-[#BEE4F5]">
              {strategy.d_term < 0 ? `+${Math.abs(strategy.d_term)}` : `-${strategy.d_term}`}
            </div>
          </div>
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-[11px] tabular-nums text-[#E6D2BA]/72">
          <span>
            近1小时采暖点火：{thermal.cycles_last_hour} 次
            <span className="ml-1 text-[10px] text-[#D8C2AA]/58">
              (下限 {strategy.min_active_floor_temp.toFixed(0)}°C)
            </span>
          </span>
          <span>
            {snapshot.control_mode === 'shadow'
              ? '观察模式：仅计算不下发'
              : isStandbyHold
              ? `算法理论值：${strategy.recommended_command_value}°C（待机已拦截）`
              : `算法理论值：${strategy.recommended_command_value}${
                  strategy.active_driver_mode === 'flow_temp' ? '°C' : ''
                }`}
          </span>
        </div>
      </div>
    </div>
  );
};
