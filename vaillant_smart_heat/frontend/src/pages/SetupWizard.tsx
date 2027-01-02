import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  Cpu,
  Link2,
  Radar,
  Save,
  Sparkles,
  X,
} from 'lucide-react';
import { api } from '../api';
import { GlassConfirmModal } from '../components/GlassConfirmModal';
import { ReliabilitySection } from '../components/setup/ReliabilitySection';
import { analyzeRoomEntityImpact, RoomSensorsSection } from '../components/setup/RoomSensorsSection';
import { SystemProfileSection } from '../components/setup/SystemProfileSection';
import type {
  AppConfig,
  ControlSnapshot,
  DiscoveredEntities,
  DriverModeChoice,
  EntityBinding,
  HAConfig,
  HeatingSystemProfile,
  ReliabilityConfig,
} from '../types';

interface SetupWizardProps {
  config: AppConfig;
  snapshot?: ControlSnapshot | null;
  onRefresh: () => Promise<void>;
}

function normalizeHaForForm(src: HAConfig): HAConfig {
  return {
    ...src,
    ha_token: '',
    ha_token_configured: Boolean(src.ha_token_configured),
  };
}

export const SetupWizard: React.FC<SetupWizardProps> = ({ config, snapshot, onRefresh }) => {
  const [ha, setHa] = useState<HAConfig>(() => normalizeHaForForm(config.ha));
  const [entities, setEntities] = useState<EntityBinding>(config.entities);
  const [profile, setProfile] = useState<HeatingSystemProfile>(config.profile);
  const [scanResult, setScanResult] = useState<DiscoveredEntities | null>(null);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);
  const [onlyEnabledRooms, setOnlyEnabledRooms] = useState(false);
  const [notifyServices, setNotifyServices] = useState<string[]>([]);
  const [confirmModal, setConfirmModal] = useState<{
    title: string;
    description?: string;
    bullets?: string[];
    confirmLabel: string;
    tone?: 'amber' | 'danger';
    onConfirm: () => Promise<void> | void;
  } | null>(null);
  const serverHaJsonRef = useRef<string>(JSON.stringify(normalizeHaForForm(config.ha)));
  const serverEntitiesJsonRef = useRef<string>(JSON.stringify(config.entities));
  const serverProfileJsonRef = useRef<string>(JSON.stringify(config.profile));

  const haDirty = useMemo(() => JSON.stringify(ha) !== serverHaJsonRef.current, [ha]);
  const entitiesDirty = useMemo(
    () => JSON.stringify(entities) !== serverEntitiesJsonRef.current,
    [entities]
  );
  const profileDirty = useMemo(
    () => JSON.stringify(profile) !== serverProfileJsonRef.current,
    [profile]
  );

  const showToast = (text: string, ok = true) => setToast({ ok, text });

  const handleSaveReliability = async (next: ReliabilityConfig) => {
    setBusy(true);
    setToast(null);
    try {
      await api.saveReliabilityConfig(next);
      await onRefresh();
      showToast('高可靠与自愈中心配置已保存并生效');
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '保存可靠性配置失败', false);
    } finally {
      setBusy(false);
    }
  };

  const handleTestFan = async (fanReq: {
    room_id: string;
    fan_entity: string;
    action: 'start' | 'stop';
    speed_pct?: number;
    duration_sec?: number;
  }) => {
    setBusy(true);
    setToast(null);
    try {
      const res = await api.testRoomFan(fanReq);
      showToast(res.message, res.ok);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '风扇控制测试失败', false);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    const normalizedHa = normalizeHaForForm(config.ha);
    const nextHaJson = JSON.stringify(normalizedHa);
    if (nextHaJson !== serverHaJsonRef.current && !haDirty) {
      serverHaJsonRef.current = nextHaJson;
      setHa(normalizedHa);
    }
    const nextEntJson = JSON.stringify(config.entities);
    if (nextEntJson !== serverEntitiesJsonRef.current && !entitiesDirty) {
      serverEntitiesJsonRef.current = nextEntJson;
      setEntities(config.entities);
    }
    const nextProfJson = JSON.stringify(config.profile);
    if (nextProfJson !== serverProfileJsonRef.current && !profileDirty) {
      serverProfileJsonRef.current = nextProfJson;
      setProfile(config.profile);
    }
  }, [config, haDirty, entitiesDirty, profileDirty]);

  useEffect(() => {
    api
      .getNotifyServices()
      .then((res) => setNotifyServices(res.services || []))
      .catch(() => {});
    api
      .scanEntities()
      .then(setScanResult)
      .catch(() => {});
  }, []);

  const buildHaPayload = (): HAConfig => ({
    ...ha,
    ha_token: ha.ha_token,
    ha_token_configured: Boolean(ha.ha_token_configured),
  });

  const handleTest = async () => {
    setBusy(true);
    setTestResult(null);
    try {
      const res = await api.testHAConnection(buildHaPayload());
      setTestResult(res);
    } catch (e: unknown) {
      setTestResult({ ok: false, message: e instanceof Error ? e.message : '测试失败' });
    } finally {
      setBusy(false);
    }
  };

  const handleSaveHAAndScan = async () => {
    setBusy(true);
    setToast(null);
    try {
      const saved = await api.saveHAConfig(buildHaPayload());
      const normalized = normalizeHaForForm(saved.ha);
      serverHaJsonRef.current = JSON.stringify(normalized);
      setHa(normalized);
      const [scanned, notifyRes] = await Promise.all([
        api.scanEntities(),
        api.getNotifyServices().catch(() => ({ services: [] })),
      ]);
      setScanResult(scanned);
      if (notifyRes.services?.length) {
        setNotifyServices(notifyRes.services);
      }
      showToast(`扫描完成，共发现 ${scanned.total_states} 个 HA 实体。${scanned.driver_mode_reason}`, true);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '扫描失败', false);
    } finally {
      setBusy(false);
    }
  };

  const handleTestNotify = async () => {
    setBusy(true);
    setToast(null);
    try {
      const saved = await api.saveHAConfig(buildHaPayload());
      const normalized = normalizeHaForForm(saved.ha);
      serverHaJsonRef.current = JSON.stringify(normalized);
      setHa(normalized);
      const res = await api.sendTestNotification();
      showToast(res.message, res.ok);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '发送通知失败', false);
    } finally {
      setBusy(false);
    }
  };

  const applySuggestedBinding = () => {
    if (!scanResult) return;
    setConfirmModal({
      title: '确认一键覆盖当前全部实体绑定？',
      bullets: [
        '此操作会全量替换当前所有的威能锅炉绑定与全部房间名称/权重配置。',
        '若你只是在现有家庭基础上新增了玄关等个别温度计，建议点「取消」后使用下方绿色提示栏中的「+ 添加（仅观察）」。',
      ],
      confirmLabel: '确认全量覆盖',
      onConfirm: () => {
        setEntities(scanResult.suggested_binding);
        setConfirmModal(null);
        showToast('已填入自动推荐绑定，请核对后点击「保存实体绑定」。', true);
      },
    });
  };

  const executeSaveEntities = async () => {
    setBusy(true);
    setToast(null);
    try {
      const saved = await api.saveEntities(entities);
      serverEntitiesJsonRef.current = JSON.stringify(saved.entities);
      setEntities(saved.entities);
      showToast('威能与房间传感器绑定已保存并立即应用到控温引擎。', true);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '保存失败', false);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveEntities = async () => {
    const enabledRooms = entities.rooms.filter((r) => r.enabled);
    if (enabledRooms.length === 0) {
      showToast('保存失败：至少需要保留 1 个启用的房间温度传感器。', false);
      return;
    }
    if (entities.rooms.some((r) => !r.name.trim() || !r.temp_entity.trim())) {
      showToast('保存失败：请确保所有房间的名称与温度传感器实体 ID 均已填写。', false);
      return;
    }

    const warnings = analyzeRoomEntityImpact(config.entities.rooms, entities.rooms, config.schedules);
    if (warnings.length > 0) {
      setConfirmModal({
        title: '以下传感器变更将影响系统运行或历史记录，确认继续？',
        bullets: warnings,
        confirmLabel: '确认保存并生效',
        onConfirm: async () => {
          setConfirmModal(null);
          await executeSaveEntities();
        },
      });
      return;
    }
    await executeSaveEntities();
  };

  const handleSaveProfile = async () => {
    setBusy(true);
    setToast(null);
    try {
      const saved = await api.saveProfile(profile);
      serverProfileJsonRef.current = JSON.stringify(saved.profile);
      setProfile(saved.profile);
      showToast('锅炉物理画像、舒适预设与覆盖参数已保存并生效。', true);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '保存画像失败', false);
    } finally {
      setBusy(false);
    }
  };

  const handleResetOverrides = () => {
    setConfirmModal({
      title: '清空全部专家参数手动覆盖？',
      description: '将恢复当前锅炉物理画像与舒适预设的推荐值。',
      confirmLabel: '确认清空并恢复预设',
      tone: 'danger',
      onConfirm: async () => {
        setConfirmModal(null);
        setBusy(true);
        setToast(null);
        try {
          const updated = await api.resetExpertOverrides();
          serverProfileJsonRef.current = JSON.stringify(updated.profile);
          setProfile(updated.profile);
          showToast('已清空全部手动覆盖，恢复推荐预设值。', true);
          await onRefresh();
        } catch (e: unknown) {
          showToast(e instanceof Error ? e.message : '重置覆盖项失败', false);
        } finally {
          setBusy(false);
        }
      },
    });
  };

  const candidateOptions = (list: { entity_id: string; friendly_name: string; state: string }[]) =>
    list.map((c) => (
      <option key={c.entity_id} value={c.entity_id}>
        {c.friendly_name} ({c.entity_id} = {c.state})
      </option>
    ));

  return (
    <div className="space-y-6">
      {toast && (
        <div
          role="status"
          aria-live="polite"
          className={`flex items-center justify-between gap-2 rounded-2xl border px-4 py-3 text-xs ${
            toast.ok
              ? 'border-amber-300/30 bg-amber-500/10 text-amber-200'
              : 'border-rose-400/35 bg-rose-500/12 text-rose-300'
          }`}
        >
          <div className="flex items-center gap-2">
            {toast.ok ? (
              <CheckCircle2 className="h-4 w-4 shrink-0 text-amber-400" />
            ) : (
              <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
            )}
            <span>{toast.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setToast(null)}
            aria-label="关闭提示"
            className="shrink-0 rounded-lg p-1 text-current opacity-75 hover:bg-white/10 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Step 1: HA Connection */}
      <div className="glass-surface rounded-[28px] p-4 sm:p-5">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/15 text-amber-400">
            <Link2 className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">1. 连接 Home Assistant</h2>
            <p className="text-xs text-[#D8C2AA]/72">
              在 HA 左下角个人头像 →「安全」→「长期访问令牌」创建 Token；如已安装为 HAOS Add-on 则留空也可通过 Supervisor 自动鉴权。
            </p>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-xs text-[#D8C2AA]/72">运行数据源</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                onClick={() => setHa({ ...ha, connection_mode: 'demo' })}
                className={`glass-press rounded-xl border px-3 py-2 text-xs font-medium ${
                  ha.connection_mode === 'demo'
                    ? 'border-amber-500 bg-amber-400/15 text-[#FFD5A0]'
                    : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40 text-[#E6D2BA]/70 hover:text-[#FFF9F0]'
                }`}
              >
                本地演示沙盒 (Demo)
              </button>
              <button
                onClick={() => setHa({ ...ha, connection_mode: 'ha' })}
                className={`glass-press rounded-xl border px-3 py-2 text-xs font-medium ${
                  ha.connection_mode === 'ha'
                    ? 'border-amber-500 bg-amber-400/15 text-[#FFD5A0]'
                    : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40 text-[#E6D2BA]/70 hover:text-[#FFF9F0]'
                }`}
              >
                连接真实 HA (HAOS / 局域网)
              </button>
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-xs text-[#D8C2AA]/72">控制安全模式</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                onClick={() => setHa({ ...ha, control_mode: 'shadow' })}
                className={`glass-press rounded-xl border px-3 py-2 text-xs font-medium ${
                  ha.control_mode === 'shadow'
                    ? 'border-sky-500 bg-sky-400/15 text-[#BEE4F5]'
                    : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40 text-[#E6D2BA]/70 hover:text-[#FFF9F0]'
                }`}
              >
                观察模式 (只算不下发)
              </button>
              <button
                onClick={() => setHa({ ...ha, control_mode: 'active' })}
                className={`glass-press rounded-xl border px-3 py-2 text-xs font-medium ${
                  ha.control_mode === 'active'
                    ? 'border-amber-500 bg-amber-400/15 text-[#FFD5A0]'
                    : 'border-[#ffe8cc]/[0.10] bg-[#140d09]/40 text-[#E6D2BA]/70 hover:text-[#FFF9F0]'
                }`}
              >
                自动接管模式 (下发锅炉)
              </button>
            </div>
          </div>

          {ha.connection_mode === 'ha' && (
            <>
              <div>
                <label htmlFor="setup-ha-url" className="mb-1.5 block text-xs text-[#D8C2AA]/72">
                  Home Assistant URL
                </label>
                <input
                  id="setup-ha-url"
                  value={ha.ha_url}
                  onChange={(e) => setHa({ ...ha, ha_url: e.target.value })}
                  placeholder="例如 http://homeassistant.local:8123 或 http://192.168.1.100:8123"
                  className="w-full rounded-xl glass-input px-3 py-2 text-xs"
                />
              </div>
              <div>
                <div className="mb-1.5 flex items-center justify-between gap-2 text-xs">
                  <label htmlFor="setup-ha-token" className="text-[#D8C2AA]/72">
                    长期访问令牌 (Long-Lived Access Token)
                  </label>
                  {ha.ha_token_configured && (
                    <div className="flex items-center gap-2">
                      <span className="rounded-full border border-emerald-300/30 bg-emerald-400/15 px-2 py-0.5 text-[10px] font-medium text-[#A8E8CA]">
                        已配置
                      </span>
                      <button
                        type="button"
                        onClick={() => setHa({ ...ha, ha_token: '', ha_token_configured: false })}
                        className="text-[11px] text-rose-300 hover:underline"
                      >
                        清除令牌
                      </button>
                    </div>
                  )}
                </div>
                <input
                  id="setup-ha-token"
                  type="password"
                  autoComplete="new-password"
                  value={ha.ha_token}
                  onChange={(e) => setHa({ ...ha, ha_token: e.target.value })}
                  placeholder={
                    ha.ha_token_configured
                      ? '已配置（留空保持不变，输入新值将覆盖）'
                      : 'eyJhbGciOi...'
                  }
                  className="w-full rounded-xl glass-input px-3 py-2 text-xs"
                />
                {ha.ha_token_configured && (
                  <p className="mt-1 text-[11px] text-[#D8C2AA]/65">
                    已配置（留空保持不变，输入新值将覆盖）。若需移除请在上方点击「清除令牌」后保存。
                  </p>
                )}
              </div>
            </>
          )}

          {/* Mobile Push Notification Settings */}
          <div className="md:col-span-2 rounded-2xl glass-well p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-[#F5E8D8]">
                <input
                  type="checkbox"
                  checked={ha.notify_enabled ?? true}
                  onChange={(e) => setHa({ ...ha, notify_enabled: e.target.checked })}
                  className="h-4 w-4 accent-amber-500"
                />
                <Bell className="h-3.5 w-3.5 text-amber-400" />
                启用 HA 手机推送通知（传感器掉线接管、恢复在线、低电量、锅炉缺水与水路异常）
              </label>
              <button
                disabled={busy || !ha.notify_service}
                onClick={handleTestNotify}
                className="glass-button rounded-xl px-3 py-1.5 text-xs text-[#F5E8D8] disabled:opacity-40"
              >
                发送测试通知
              </button>
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <span className="text-xs text-[#D8C2AA]/72">推送目标服务：</span>
              {notifyServices.length > 0 ? (
                <select
                  value={ha.notify_service ?? ''}
                  onChange={(e) => setHa({ ...ha, notify_service: e.target.value })}
                  className="w-full flex-1 rounded-xl glass-input px-3 py-1.5 text-xs text-[#FFF9F0] sm:min-w-[260px]"
                >
                  <option value="">-- 不推送通知 --</option>
                  {notifyServices.map((svc) => (
                    <option key={svc} value={svc}>
                      {svc}
                    </option>
                  ))}
                  {ha.notify_service && !notifyServices.includes(ha.notify_service) && (
                    <option value={ha.notify_service}>{ha.notify_service}</option>
                  )}
                </select>
              ) : (
                <input
                  value={ha.notify_service ?? ''}
                  onChange={(e) => setHa({ ...ha, notify_service: e.target.value })}
                  placeholder="例如 notify.mobile_app_j_s_iphone"
                  className="w-full flex-1 rounded-xl glass-input px-3 py-1.5 text-xs text-[#FFF9F0] sm:min-w-[260px]"
                />
              )}
            </div>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2.5">
          <button
            disabled={busy}
            onClick={handleTest}
            className="glass-button rounded-xl px-3.5 py-2 text-xs font-medium text-[#F5E8D8]"
          >
            测试连通性
          </button>
          <button
            disabled={busy}
            onClick={handleSaveHAAndScan}
            className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-4 py-2 text-xs font-semibold"
          >
            <Radar className="h-4 w-4" /> 保存配置并一键扫描 HA 实体
          </button>
          {testResult && (
            <span className={`text-xs ${testResult.ok ? 'text-emerald-400' : 'text-rose-400'}`}>
              {testResult.message}
            </span>
          )}
        </div>
      </div>

      {/* Step 2: Entity Binding */}
      <div className="glass-surface rounded-[28px] p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/15 text-amber-400">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold tracking-[-0.015em] text-[#FFF9F0]">2. 威能驱动模式与实体绑定</h2>
              <p className="text-xs text-[#D8C2AA]/72">
                自动识别威能暴露的出水温度、补偿曲线或温控器实体，并绑定各房间小米 / Aqara 温湿度计。
              </p>
            </div>
          </div>

          <div className="flex gap-2">
            {scanResult && (
              <button
                onClick={applySuggestedBinding}
                className="glass-press inline-flex items-center gap-1.5 rounded-xl border border-amber-300/35 bg-amber-500/10 px-3.5 py-2 text-xs font-medium text-[#FFD5A0] transition-colors duration-150 hover:bg-amber-400/18"
              >
                <Sparkles className="h-3.5 w-3.5" /> 一键采用自动推荐绑定
              </button>
            )}
            <button
              disabled={busy}
              onClick={handleSaveEntities}
              className="inline-flex items-center gap-1.5 rounded-xl glass-button-primary px-4 py-2 text-xs font-semibold"
            >
              <Save className="h-4 w-4" /> 保存实体绑定
            </button>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">控制驱动模式</label>
            <select
              value={entities.driver_mode}
              onChange={(e) => setEntities({ ...entities, driver_mode: e.target.value as DriverModeChoice })}
              className="w-full rounded-xl glass-input px-3 py-2 text-xs"
            >
              <option value="auto">自动选择最优模式 (推荐)</option>
              <option value="flow_temp">Mode A：出水温度直控 (number.* 或 30~75°C climate.*)</option>
              <option value="heating_curve">Mode B：动态补偿曲线 (curve + climate)</option>
              <option value="setpoint_offset">Mode C：虚拟室温偏置 (通用室温 climate)</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">威能温控器 (climate)</label>
            {scanResult?.climates.length ? (
              <select
                value={entities.climate_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, climate_entity: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.climates)}
              </select>
            ) : (
              <input
                value={entities.climate_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, climate_entity: e.target.value || null })}
                placeholder="climate.vaillant_..."
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">采暖目标出水温度 (可选 number)</label>
            {scanResult?.flow_temp_numbers.length ? (
              <select
                value={entities.flow_temp_number ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_number: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 无 / 不使用 --</option>
                {candidateOptions(scanResult.flow_temp_numbers)}
              </select>
            ) : (
              <input
                value={entities.flow_temp_number ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_number: e.target.value || null })}
                placeholder="number.vaillant_flow_..."
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">实时出水温度传感器</label>
            {scanResult?.flow_temp_sensors.length ? (
              <select
                value={entities.flow_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.flow_temp_sensors)}
              </select>
            ) : (
              <input
                value={entities.flow_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">实时回水温度传感器</label>
            {scanResult?.return_temp_sensors.length ? (
              <select
                value={entities.return_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, return_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.return_temp_sensors)}
              </select>
            ) : (
              <input
                value={entities.return_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, return_temp_sensor: e.target.value || null })}
                placeholder="sensor.return_flow_temperature"
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">室外温度传感器 (可选，留空用天气预报)</label>
            {scanResult?.outdoor_temp_sensors.length ? (
              <select
                value={entities.outdoor_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, outdoor_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 留空：直接使用天气预报实时室外温度 (推荐) --</option>
                {candidateOptions(scanResult.outdoor_temp_sensors)}
              </select>
            ) : (
              <input
                value={entities.outdoor_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, outdoor_temp_sensor: e.target.value || null })}
                placeholder="留空则自动读取天气预报实体实时室外温度"
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">燃烧火焰状态传感器</label>
            {scanResult?.flame_sensors.length ? (
              <select
                value={entities.flame_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flame_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 自动从 climate.hvac_action 推断 --</option>
                {candidateOptions(scanResult.flame_sensors)}
              </select>
            ) : (
              <input
                value={entities.flame_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flame_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">天气预报实体 (2h前馈预测)</label>
            {scanResult?.weather_entities.length ? (
              <select
                value={entities.weather_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, weather_entity: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.weather_entities)}
              </select>
            ) : (
              <input
                value={entities.weather_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, weather_entity: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">今日采暖燃气传感器 (可选)</label>
            {scanResult?.gas_today_sensors?.length ? (
              <select
                value={entities.gas_today_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_today_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.gas_today_sensors)}
              </select>
            ) : (
              <input
                value={entities.gas_today_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_today_sensor: e.target.value || null })}
                placeholder="sensor.zhi_neng_wang_guan_central_heating_gas_consumption_today_raw"
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">昨日采暖燃气传感器 (可选)</label>
            {scanResult?.gas_yesterday_sensors?.length ? (
              <select
                value={entities.gas_yesterday_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_yesterday_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.gas_yesterday_sensors)}
              </select>
            ) : (
              <input
                value={entities.gas_yesterday_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_yesterday_sensor: e.target.value || null })}
                placeholder="sensor.zhi_neng_wang_guan_central_heating_gas_consumption_yesterday_raw"
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">本月采暖燃气传感器 (可选)</label>
            {scanResult?.gas_monthly_sensors?.length ? (
              <select
                value={entities.gas_monthly_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_monthly_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.gas_monthly_sensors)}
              </select>
            ) : (
              <input
                value={entities.gas_monthly_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_monthly_sensor: e.target.value || null })}
                placeholder="sensor.zhi_neng_wang_guan_central_heating_gas_consumption_monthly_raw"
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-[#D8C2AA]/72">锅炉缺水报警实体 (可选)</label>
            {scanResult?.boiler_refill_sensors?.length ? (
              <select
                value={entities.boiler_refill_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, boiler_refill_sensor: e.target.value || null })}
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.boiler_refill_sensors)}
              </select>
            ) : (
              <input
                value={entities.boiler_refill_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, boiler_refill_sensor: e.target.value || null })}
                placeholder="binary_sensor.boiler_need_refill_water"
                className="w-full rounded-xl glass-input px-3 py-2 text-xs"
              />
            )}
          </div>
        </div>

        <RoomSensorsSection
          rooms={entities.rooms}
          savedRooms={config.entities.rooms}
          scanResult={scanResult}
          onlyEnabledRooms={onlyEnabledRooms}
          busy={busy}
          onToggleOnlyEnabled={setOnlyEnabledRooms}
          onChangeRooms={(nextRooms) => setEntities((prev) => ({ ...prev, rooms: nextRooms }))}
          onTestFan={handleTestFan}
        />
      </div>

      {snapshot && (
        <ReliabilitySection
          config={
            config.reliability ?? {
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
            }
          }
          snapshot={snapshot}
          busy={busy}
          onSave={handleSaveReliability}
          onToast={(type, text) => showToast(text, type === 'ok')}
          onRefresh={onRefresh}
        />
      )}

      <SystemProfileSection
        profile={profile}
        snapshot={snapshot}
        busy={busy}
        onChange={setProfile}
        onSave={handleSaveProfile}
        onResetOverrides={handleResetOverrides}
        onToast={showToast}
      />

      <GlassConfirmModal
        open={confirmModal !== null}
        title={confirmModal?.title ?? ''}
        description={confirmModal?.description}
        bullets={confirmModal?.bullets}
        confirmLabel={confirmModal?.confirmLabel ?? '确认继续'}
        tone={confirmModal?.tone ?? 'amber'}
        busy={busy}
        onConfirm={() => confirmModal?.onConfirm()}
        onCancel={() => setConfirmModal(null)}
      />
    </div>
  );
};
