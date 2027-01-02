import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronUp, Copy, RefreshCw, Save, ShieldCheck } from 'lucide-react';
import { api } from '../../api';
import type { ControlSnapshot, ReliabilityConfig } from '../../types';
import { formatBeijingTime } from '../../utils/time';

interface ReliabilitySectionProps {
  config: ReliabilityConfig;
  snapshot: ControlSnapshot;
  busy: boolean;
  onSave: (next: ReliabilityConfig) => Promise<void>;
  onToast: (type: 'ok' | 'err', text: string) => void;
  onRefresh: () => Promise<void>;
}

const DEFAULT_RELIABILITY: ReliabilityConfig = {
  auto_reload_sensors: true,
  auto_reload_boiler: true,
  sensor_freeze_minutes: 45,
  boiler_offline_reload_minutes: 10,
  reload_cooldown_minutes: 30,
  reload_max_per_24h: 3,
  failsafe_max_flow_temp: 55.0,
  failsafe_standby_temp: 50.0,
  command_reconcile_enabled: true,
  heartbeat_enabled: true,
};

export const ReliabilitySection: React.FC<ReliabilitySectionProps> = ({
  config,
  snapshot,
  busy,
  onSave,
  onToast,
  onRefresh,
}) => {
  const [form, setForm] = useState<ReliabilityConfig>(() => ({ ...DEFAULT_RELIABILITY, ...config }));
  const lastServerJsonRef = useRef<string>(JSON.stringify({ ...DEFAULT_RELIABILITY, ...config }));
  const isDirty = useMemo(() => JSON.stringify(form) !== lastServerJsonRef.current, [form]);
  const [reloading, setReloading] = useState<'sensors' | 'boiler' | null>(null);
  const [showBlueprint, setShowBlueprint] = useState(false);
  const [blueprintYaml, setBlueprintYaml] = useState<string>('');
  const [copied, setCopied] = useState(false);
  const [showEvents, setShowEvents] = useState(false);

  useEffect(() => {
    const merged = { ...DEFAULT_RELIABILITY, ...config };
    const incoming = JSON.stringify(merged);
    if (incoming !== lastServerJsonRef.current) {
      if (!isDirty) {
        lastServerJsonRef.current = incoming;
        setForm(merged);
      }
    }
  }, [config, isDirty]);

  const rel = snapshot.reliability;

  const handleSave = async () => {
    await onSave(form);
    lastServerJsonRef.current = JSON.stringify(form);
  };

  const handleManualReload = async (target: 'sensors' | 'boiler') => {
    setReloading(target);
    try {
      const res = await api.triggerReliabilityReload(target);
      onToast(res.ok ? 'ok' : 'err', res.message);
      await onRefresh();
    } catch (e: unknown) {
      onToast('err', e instanceof Error ? e.message : '触发重载失败');
    } finally {
      setReloading(null);
    }
  };

  const handleToggleBlueprint = async () => {
    if (!showBlueprint && !blueprintYaml) {
      try {
        const res = await api.getReliabilityBlueprint();
        setBlueprintYaml(res.yaml);
      } catch (e: unknown) {
        onToast('err', e instanceof Error ? e.message : '生成 HA 外部看门狗 YAML 失败');
        return;
      }
    }
    setShowBlueprint((v) => !v);
  };

  const handleCopyYaml = async () => {
    if (!blueprintYaml) return;
    try {
      await navigator.clipboard.writeText(blueprintYaml);
      setCopied(true);
      onToast('ok', '已复制 HA 原生看门狗自动化 YAML');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      onToast('err', '浏览器剪贴板受限，请手动全选下方文本框复制');
    }
  };

  return (
    <div className="glass-surface rounded-[28px] p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold tracking-[-0.015em] text-[#FFF9F0]">
            <ShieldCheck className="h-4 w-4 text-[#70CAA1]" />
            高可靠与自愈中心（v4.0 看门狗 / 开环保底 / 对账）
          </h3>
          <p className="mt-0.5 text-xs text-[#D8C2AA]/72">
            针对集成静默假死（如 xiaomi_home MQTT 断流）、云端丢包与 Add-on 宕机的多层自动兜底保护
          </p>
        </div>
        <button
          type="button"
          onClick={handleSave}
          disabled={busy}
          className="glass-press inline-flex items-center gap-1.5 rounded-xl border border-[#91e0bc]/45 bg-gradient-to-b from-[#98e0c0] to-[#4EA885] px-3.5 py-2 text-xs font-semibold text-[#0a1c14] shadow-[inset_0_1px_0_rgba(244,255,249,0.55),0_6px_18px_-8px_rgba(78,168,133,0.55)] hover:brightness-105 disabled:opacity-50"
        >
          <Save className="h-3.5 w-3.5" /> {isDirty ? '保存可靠性配置 (未保存)' : '保存可靠性配置'}
        </button>
      </div>

      {/* Live Compact Telemetry Row */}
      {rel && (
        <div className="mb-4 grid grid-cols-2 gap-2.5 rounded-2xl glass-well p-3 text-xs sm:grid-cols-4">
          <div>
            <div className="text-[11px] text-[#D8C2AA]/72">当前容错状态</div>
            <div className="mt-0.5 font-semibold text-[#FFF9F0]">
              {rel.degraded_mode === 'normal'
                ? '正常闭环'
                : rel.degraded_mode === 'backup_sensor'
                ? '备用探头接管'
                : rel.degraded_mode === 'sensor_reloading'
                ? '集成重载自愈中'
                : rel.degraded_mode === 'open_loop_failsafe'
                ? '室外气候补偿保底'
                : '威能云端离线'}
            </div>
          </div>
          <div>
            <div className="text-[11px] text-[#D8C2AA]/72">主力群体静默</div>
            <div className="mt-0.5 font-mono font-semibold tabular-nums text-[#F5E8D8]">{rel.cohort_silence_min} 分钟</div>
          </div>
          <div>
            <div className="text-[11px] text-[#D8C2AA]/72">24h 自愈重载次数</div>
            <div className="mt-0.5 font-mono font-semibold tabular-nums text-[#F5E8D8]">
              传感 {rel.sensor_reloads_24h} / 锅炉 {rel.boiler_reloads_24h}
              {rel.circuit_breaker_open ? ' (已熔断)' : ''}
            </div>
          </div>
          <div>
            <div className="text-[11px] text-[#D8C2AA]/72">今日丢包补发 / 心跳</div>
            <div className="mt-0.5 font-mono font-semibold tabular-nums text-[#F5E8D8]">
              {rel.reconcile_retries_today} 次 · {rel.heartbeat_last_sent_at ? '心跳在线' : '待上报'}
            </div>
          </div>
        </div>
      )}

      {/* Toggles */}
      <div className="mb-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <label className="flex items-start gap-2.5 rounded-2xl glass-well p-3 text-xs">
          <input
            type="checkbox"
            checked={form.auto_reload_sensors}
            onChange={(e) => setForm({ ...form, auto_reload_sensors: e.target.checked })}
            className="mt-0.5 h-4 w-4 accent-emerald-500"
          />
          <div>
            <div className="font-medium text-[#FFF9F0]">自动重载假死传感器集成（如 xiaomi_home）</div>
            <div className="mt-0.5 text-[11px] text-[#D8C2AA]/72">
              主力传感器群体静默且出现热力学矛盾，或全部不可用 ≥3 分钟时自动调用 HA 重载所属集成
            </div>
          </div>
        </label>

        <label className="flex items-start gap-2.5 rounded-2xl glass-well p-3 text-xs">
          <input
            type="checkbox"
            checked={form.auto_reload_boiler}
            onChange={(e) => setForm({ ...form, auto_reload_boiler: e.target.checked })}
            className="mt-0.5 h-4 w-4 accent-emerald-500"
          />
          <div>
            <div className="font-medium text-[#FFF9F0]">自动重载持久离线锅炉集成（vaillant_plus）</div>
            <div className="mt-0.5 text-[11px] text-[#D8C2AA]/72">
              威能网关云端持续离线超过设定时长时自动尝试重载集成恢复通信
            </div>
          </div>
        </label>

        <label className="flex items-start gap-2.5 rounded-2xl glass-well p-3 text-xs">
          <input
            type="checkbox"
            checked={form.command_reconcile_enabled}
            onChange={(e) => setForm({ ...form, command_reconcile_enabled: e.target.checked })}
            className="mt-0.5 h-4 w-4 accent-emerald-500"
          />
          <div>
            <div className="font-medium text-[#FFF9F0]">水温指令回读对账与丢包补发</div>
            <div className="mt-0.5 text-[11px] text-[#D8C2AA]/72">
              下发 60 秒后若仍停留在旧值自动补发（最多 2 次）；若被威能 App 人工改写则尊重不强覆盖
            </div>
          </div>
        </label>

        <label className="flex items-start gap-2.5 rounded-2xl glass-well p-3 text-xs">
          <input
            type="checkbox"
            checked={form.heartbeat_enabled}
            onChange={(e) => setForm({ ...form, heartbeat_enabled: e.target.checked })}
            className="mt-0.5 h-4 w-4 accent-emerald-500"
          />
          <div>
            <div className="font-medium text-[#FFF9F0]">向 HA 上报运行心跳（sensor.smartheat_heartbeat）</div>
            <div className="mt-0.5 text-[11px] text-[#D8C2AA]/72">
              每 3 分钟轻量更新一次，配合下方 HA 原生看门狗在 Add-on 崩溃时接管防冻
            </div>
          </div>
        </label>
      </div>

      {/* Numeric Thresholds */}
      <div className="mb-4 grid grid-cols-2 gap-3 text-xs sm:grid-cols-3">
        <div>
          <label htmlFor="rel-sensor-freeze" className="mb-1 block text-[11px] text-[#D8C2AA]/72">传感器冻结判定 (分钟)</label>
          <input
            id="rel-sensor-freeze"
            type="number"
            min={15}
            max={180}
            value={form.sensor_freeze_minutes}
            onChange={(e) => setForm({ ...form, sensor_freeze_minutes: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
        <div>
          <label htmlFor="rel-boiler-offline" className="mb-1 block text-[11px] text-[#D8C2AA]/72">威能离线重载等待 (分钟)</label>
          <input
            id="rel-boiler-offline"
            type="number"
            min={3}
            max={60}
            value={form.boiler_offline_reload_minutes}
            onChange={(e) => setForm({ ...form, boiler_offline_reload_minutes: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
        <div>
          <label htmlFor="rel-reload-cooldown" className="mb-1 block text-[11px] text-[#D8C2AA]/72">单次重载冷却 (分钟)</label>
          <input
            id="rel-reload-cooldown"
            type="number"
            min={10}
            max={240}
            value={form.reload_cooldown_minutes}
            onChange={(e) => setForm({ ...form, reload_cooldown_minutes: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
        <div>
          <label htmlFor="rel-reload-max" className="mb-1 block text-[11px] text-[#D8C2AA]/72">24 小时熔断上限 (次)</label>
          <input
            id="rel-reload-max"
            type="number"
            min={1}
            max={10}
            value={form.reload_max_per_24h}
            onChange={(e) => setForm({ ...form, reload_max_per_24h: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
        <div>
          <label htmlFor="rel-failsafe-max" className="mb-1 block text-[11px] text-[#D8C2AA]/72">开环保底最高出水 (°C)</label>
          <input
            id="rel-failsafe-max"
            type="number"
            step={0.5}
            min={40}
            max={65}
            value={form.failsafe_max_flow_temp}
            onChange={(e) => setForm({ ...form, failsafe_max_flow_temp: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
        <div>
          <label htmlFor="rel-failsafe-standby" className="mb-1 block text-[11px] text-[#D8C2AA]/72">宕机接管安全水温 (°C)</label>
          <input
            id="rel-failsafe-standby"
            type="number"
            step={0.5}
            min={40}
            max={58}
            value={form.failsafe_standby_temp}
            onChange={(e) => setForm({ ...form, failsafe_standby_temp: Number(e.target.value) })}
            className="w-full rounded-xl glass-input px-3 py-2 font-mono tabular-nums"
          />
        </div>
      </div>

      {/* Action Buttons: Manual Test Reload + HA Watchdog Blueprint */}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={reloading !== null}
          onClick={() => handleManualReload('sensors')}
          className="glass-button inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs text-[#F5E8D8] disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${reloading === 'sensors' ? 'animate-spin' : ''}`} />
          立即重载传感器集成
        </button>
        <button
          type="button"
          disabled={reloading !== null}
          onClick={() => handleManualReload('boiler')}
          className="glass-button inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs text-[#F5E8D8] disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${reloading === 'boiler' ? 'animate-spin' : ''}`} />
          立即重载威能集成
        </button>
        <button
          type="button"
          onClick={handleToggleBlueprint}
          className="glass-press inline-flex items-center gap-1.5 rounded-xl border border-emerald-300/30 bg-emerald-400/12 px-3 py-1.5 text-xs font-medium text-[#A8E8CA] transition-colors duration-150 hover:bg-emerald-500/20"
        >
          {showBlueprint ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          HA 外部宕机看门狗 YAML
        </button>
        {rel && rel.recent_events.length > 0 && (
          <button
            type="button"
            onClick={() => setShowEvents((v) => !v)}
            className="glass-button inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs tabular-nums text-[#E6D2BA]"
          >
            {showEvents ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
            近期自愈与对账记录 ({rel.recent_events.length})
          </button>
        )}
      </div>

      {/* Expandable HA Watchdog YAML */}
      {showBlueprint && (
        <div className="mt-3 rounded-2xl glass-well p-3">
          <div className="mb-2 flex items-center justify-between gap-2 text-[11px] text-[#D8C2AA]/72">
            <span>在 HAOS「设置 → 自动化与场景 → 创建自动化 → 右上角 YAML 编辑」中粘贴保存即可生效</span>
            <button
              type="button"
              onClick={handleCopyYaml}
              className="glass-button inline-flex shrink-0 items-center gap-1 rounded-lg px-2.5 py-1 text-xs text-[#F5E8D8]"
            >
              {copied ? <Check className="h-3.5 w-3.5 text-[#A8E8CA]" /> : <Copy className="h-3.5 w-3.5" />}
              {copied ? '已复制' : '一键复制'}
            </button>
          </div>
          <pre className="max-h-60 overflow-auto rounded-xl bg-[#fff4e6]/[0.05] p-3 font-mono text-[11px] leading-relaxed text-[#A8E8CA]">
            {blueprintYaml}
          </pre>
        </div>
      )}

      {/* Collapsible Self-Healing Event Log */}
      {showEvents && rel && rel.recent_events.length > 0 && (
        <div className="mt-3 space-y-1.5 rounded-2xl glass-well p-3">
          {rel.recent_events.slice(0, 15).map((ev, idx) => (
            <div
              key={`${ev.ts}-${idx}`}
              className="flex items-start justify-between gap-2 border-b border-[#ffe8cc]/[0.08] pb-1.5 text-[11px] last:border-b-0 last:pb-0"
            >
              <span className={ev.ok ? 'text-[#F5E8D8]' : 'text-[#FFD5A0]'}>{ev.message}</span>
              <span className="shrink-0 font-mono tabular-nums text-[#D8C2AA]/62">
                {formatBeijingTime(ev.ts)}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
