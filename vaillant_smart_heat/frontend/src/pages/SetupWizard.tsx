import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  Cpu,
  Link2,
  Radar,
  Save,
  Sliders,
  Sparkles,
} from 'lucide-react';
import { api } from '../api';
import type {
  AppConfig,
  ControllerParams,
  ControlSnapshot,
  DiscoveredEntities,
  DriverModeChoice,
  EntityBinding,
  HAConfig,
  RoomSensorConfig,
} from '../types';

interface SetupWizardProps {
  config: AppConfig;
  snapshot?: ControlSnapshot | null;
  onRefresh: () => Promise<void>;
}

export const SetupWizard: React.FC<SetupWizardProps> = ({ config, snapshot, onRefresh }) => {
  const [ha, setHa] = useState<HAConfig>(config.ha);
  const [entities, setEntities] = useState<EntityBinding>(config.entities);
  const [params, setParams] = useState<ControllerParams>(config.params);
  const [meterYesterdayM3, setMeterYesterdayM3] = useState<string>('');
  const [scanResult, setScanResult] = useState<DiscoveredEntities | null>(null);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);
  const [onlyEnabledRooms, setOnlyEnabledRooms] = useState(false);
  const [notifyServices, setNotifyServices] = useState<string[]>([]);
  const prevConfigJsonRef = useRef<string>(JSON.stringify(config));

  const showToast = (text: string, ok = true) => setToast({ ok, text });

  useEffect(() => {
    const incoming = JSON.stringify(config);
    if (incoming !== prevConfigJsonRef.current) {
      prevConfigJsonRef.current = incoming;
      setHa(config.ha);
      setEntities(config.entities);
      setParams(config.params);
    }
  }, [config]);

  useEffect(() => {
    api
      .getNotifyServices()
      .then((res) => setNotifyServices(res.services || []))
      .catch(() => {});
  }, []);

  const handleTest = async () => {
    setBusy(true);
    setTestResult(null);
    try {
      const res = await api.testHAConnection(ha);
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
      await api.saveHAConfig(ha);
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
      await api.saveHAConfig(ha);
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
    setEntities(scanResult.suggested_binding);
    showToast('已自动填入推荐的威能实体与全部小米/Aqara 温湿度计，请核对后点击「保存实体绑定」。', true);
  };

  const handleSaveEntities = async () => {
    setBusy(true);
    setToast(null);
    try {
      await api.saveEntities(entities);
      showToast('威能与房间传感器绑定已保存并立即应用到控温引擎。', true);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '保存失败', false);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveParams = async () => {
    setBusy(true);
    setToast(null);
    try {
      await api.saveParams(params);
      showToast('算法控制与防频繁启停保护参数已更新。', true);
      await onRefresh();
    } catch (e: unknown) {
      showToast(e instanceof Error ? e.message : '保存失败', false);
    } finally {
      setBusy(false);
    }
  };

  const toggleRoomEnabled = (roomId: string) => {
    setEntities((prev) => ({
      ...prev,
      rooms: prev.rooms.map((r) => (r.id === roomId ? { ...r, enabled: !r.enabled } : r)),
    }));
  };

  const updateRoomField = (roomId: string, patch: Partial<RoomSensorConfig>) => {
    setEntities((prev) => ({
      ...prev,
      rooms: prev.rooms.map((r) => (r.id === roomId ? { ...r, ...patch } : r)),
    }));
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
          className={`flex items-center gap-2 rounded-2xl border px-4 py-3 text-xs ${
            toast.ok
              ? 'border-amber-500/30 bg-amber-500/10 text-amber-200'
              : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
          }`}
        >
          {toast.ok ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-amber-400" />
          ) : (
            <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
          )}
          <span>{toast.text}</span>
        </div>
      )}

      {/* Step 1: HA Connection */}
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
            <Link2 className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-white">1. 连接 Home Assistant</h2>
            <p className="text-xs text-slate-400">
              在 HA 左下角个人头像 →「安全」→「长期访问令牌」创建 Token；如已安装为 HAOS Add-on 则留空也可通过 Supervisor 自动鉴权。
            </p>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-xs text-slate-400">运行数据源</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                onClick={() => setHa({ ...ha, connection_mode: 'demo' })}
                className={`rounded-xl border px-3 py-2 text-xs font-medium transition ${
                  ha.connection_mode === 'demo'
                    ? 'border-amber-500 bg-amber-500/15 text-amber-300'
                    : 'border-slate-800 bg-slate-950 text-slate-400'
                }`}
              >
                本地演示沙盒 (Demo)
              </button>
              <button
                onClick={() => setHa({ ...ha, connection_mode: 'ha' })}
                className={`rounded-xl border px-3 py-2 text-xs font-medium transition ${
                  ha.connection_mode === 'ha'
                    ? 'border-amber-500 bg-amber-500/15 text-amber-300'
                    : 'border-slate-800 bg-slate-950 text-slate-400'
                }`}
              >
                连接真实 HA (HAOS / 局域网)
              </button>
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-xs text-slate-400">控制安全模式</label>
            <div className="grid grid-cols-2 gap-2">
              <button
                onClick={() => setHa({ ...ha, control_mode: 'shadow' })}
                className={`rounded-xl border px-3 py-2 text-xs font-medium transition ${
                  ha.control_mode === 'shadow'
                    ? 'border-sky-500 bg-sky-500/15 text-sky-300'
                    : 'border-slate-800 bg-slate-950 text-slate-400'
                }`}
              >
                观察模式 (只算不下发)
              </button>
              <button
                onClick={() => setHa({ ...ha, control_mode: 'active' })}
                className={`rounded-xl border px-3 py-2 text-xs font-medium transition ${
                  ha.control_mode === 'active'
                    ? 'border-amber-500 bg-amber-500/15 text-amber-300'
                    : 'border-slate-800 bg-slate-950 text-slate-400'
                }`}
              >
                自动接管模式 (下发锅炉)
              </button>
            </div>
          </div>

          {ha.connection_mode === 'ha' && (
            <>
              <div>
                <label className="mb-1.5 block text-xs text-slate-400">Home Assistant URL</label>
                <input
                  value={ha.ha_url}
                  onChange={(e) => setHa({ ...ha, ha_url: e.target.value })}
                  placeholder="例如 http://homeassistant.local:8123 或 http://192.168.1.100:8123"
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-xs text-slate-400">长期访问令牌 (Long-Lived Access Token)</label>
                <input
                  type="password"
                  value={ha.ha_token}
                  onChange={(e) => setHa({ ...ha, ha_token: e.target.value })}
                  placeholder="eyJhbGciOi..."
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-500 focus:outline-none"
                />
              </div>
            </>
          )}

          {/* Mobile Push Notification Settings */}
          <div className="md:col-span-2 rounded-2xl border border-slate-800 bg-slate-950/60 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-200">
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
                className="rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs text-slate-200 transition hover:bg-slate-700 disabled:opacity-40"
              >
                发送测试通知
              </button>
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <span className="text-xs text-slate-400">推送目标服务：</span>
              {notifyServices.length > 0 ? (
                <select
                  value={ha.notify_service ?? ''}
                  onChange={(e) => setHa({ ...ha, notify_service: e.target.value })}
                  className="w-full flex-1 rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white sm:min-w-[260px]"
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
                  className="w-full flex-1 rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white sm:min-w-[260px]"
                />
              )}
            </div>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2.5">
          <button
            disabled={busy}
            onClick={handleTest}
            className="rounded-xl border border-slate-700 bg-slate-800 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-700"
          >
            测试连通性
          </button>
          <button
            disabled={busy}
            onClick={handleSaveHAAndScan}
            className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-400"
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
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-white">2. 威能驱动模式与实体绑定</h2>
              <p className="text-xs text-slate-400">
                自动识别威能暴露的出水温度、补偿曲线或温控器实体，并绑定各房间小米 / Aqara 温湿度计。
              </p>
            </div>
          </div>

          <div className="flex gap-2">
            {scanResult && (
              <button
                onClick={applySuggestedBinding}
                className="inline-flex items-center gap-1.5 rounded-xl border border-amber-500/40 bg-amber-500/10 px-3.5 py-2 text-xs font-medium text-amber-300 hover:bg-amber-500/20"
              >
                <Sparkles className="h-3.5 w-3.5" /> 一键采用自动推荐绑定
              </button>
            )}
            <button
              disabled={busy}
              onClick={handleSaveEntities}
              className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-amber-400"
            >
              <Save className="h-4 w-4" /> 保存实体绑定
            </button>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <label className="mb-1 block text-xs text-slate-400">控制驱动模式</label>
            <select
              value={entities.driver_mode}
              onChange={(e) => setEntities({ ...entities, driver_mode: e.target.value as DriverModeChoice })}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
            >
              <option value="auto">自动选择最优模式 (推荐)</option>
              <option value="flow_temp">Mode A：出水温度直控 (number.* 或 30~75°C climate.*)</option>
              <option value="heating_curve">Mode B：动态补偿曲线 (curve + climate)</option>
              <option value="setpoint_offset">Mode C：虚拟室温偏置 (通用室温 climate)</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">威能温控器 (climate)</label>
            {scanResult?.climates.length ? (
              <select
                value={entities.climate_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, climate_entity: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.climates)}
              </select>
            ) : (
              <input
                value={entities.climate_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, climate_entity: e.target.value || null })}
                placeholder="climate.vaillant_..."
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">采暖目标出水温度 (可选 number)</label>
            {scanResult?.flow_temp_numbers.length ? (
              <select
                value={entities.flow_temp_number ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_number: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 无 / 不使用 --</option>
                {candidateOptions(scanResult.flow_temp_numbers)}
              </select>
            ) : (
              <input
                value={entities.flow_temp_number ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_number: e.target.value || null })}
                placeholder="number.vaillant_flow_..."
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">实时出水温度传感器</label>
            {scanResult?.flow_temp_sensors.length ? (
              <select
                value={entities.flow_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.flow_temp_sensors)}
              </select>
            ) : (
              <input
                value={entities.flow_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flow_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">实时回水温度传感器</label>
            {scanResult?.return_temp_sensors.length ? (
              <select
                value={entities.return_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, return_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.return_temp_sensors)}
              </select>
            ) : (
              <input
                value={entities.return_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, return_temp_sensor: e.target.value || null })}
                placeholder="sensor.return_flow_temperature"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">室外温度传感器 (可选，留空用天气预报)</label>
            {scanResult?.outdoor_temp_sensors.length ? (
              <select
                value={entities.outdoor_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, outdoor_temp_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 留空：直接使用天气预报实时室外温度 (推荐) --</option>
                {candidateOptions(scanResult.outdoor_temp_sensors)}
              </select>
            ) : (
              <input
                value={entities.outdoor_temp_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, outdoor_temp_sensor: e.target.value || null })}
                placeholder="留空则自动读取天气预报实体实时室外温度"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">燃烧火焰状态传感器</label>
            {scanResult?.flame_sensors.length ? (
              <select
                value={entities.flame_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flame_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 自动从 climate.hvac_action 推断 --</option>
                {candidateOptions(scanResult.flame_sensors)}
              </select>
            ) : (
              <input
                value={entities.flame_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, flame_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">天气预报实体 (2h前馈预测)</label>
            {scanResult?.weather_entities.length ? (
              <select
                value={entities.weather_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, weather_entity: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.weather_entities)}
              </select>
            ) : (
              <input
                value={entities.weather_entity ?? ''}
                onChange={(e) => setEntities({ ...entities, weather_entity: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">今日采暖燃气传感器 (可选)</label>
            {scanResult?.gas_today_sensors?.length ? (
              <select
                value={entities.gas_today_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_today_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.gas_today_sensors)}
              </select>
            ) : (
              <input
                value={entities.gas_today_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_today_sensor: e.target.value || null })}
                placeholder="sensor.zhi_neng_wang_guan_central_heating_gas_consumption_today_raw"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">昨日采暖燃气传感器 (可选)</label>
            {scanResult?.gas_yesterday_sensors?.length ? (
              <select
                value={entities.gas_yesterday_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_yesterday_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.gas_yesterday_sensors)}
              </select>
            ) : (
              <input
                value={entities.gas_yesterday_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_yesterday_sensor: e.target.value || null })}
                placeholder="sensor.zhi_neng_wang_guan_central_heating_gas_consumption_yesterday_raw"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">本月采暖燃气传感器 (可选)</label>
            {scanResult?.gas_monthly_sensors?.length ? (
              <select
                value={entities.gas_monthly_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_monthly_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.gas_monthly_sensors)}
              </select>
            ) : (
              <input
                value={entities.gas_monthly_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, gas_monthly_sensor: e.target.value || null })}
                placeholder="sensor.zhi_neng_wang_guan_central_heating_gas_consumption_monthly_raw"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">锅炉缺水报警实体 (可选)</label>
            {scanResult?.boiler_refill_sensors?.length ? (
              <select
                value={entities.boiler_refill_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, boiler_refill_sensor: e.target.value || null })}
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              >
                <option value="">-- 未选择 --</option>
                {candidateOptions(scanResult.boiler_refill_sensors)}
              </select>
            ) : (
              <input
                value={entities.boiler_refill_sensor ?? ''}
                onChange={(e) => setEntities({ ...entities, boiler_refill_sensor: e.target.value || null })}
                placeholder="binary_sensor.boiler_need_refill_water"
                className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
            )}
          </div>
        </div>

        {/* Rooms Table */}
        <div className="mt-5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-medium text-slate-300">已绑定的房间传感器（小米 / Aqara）</div>
            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-400">
              <input
                type="checkbox"
                checked={onlyEnabledRooms}
                onChange={(e) => setOnlyEnabledRooms(e.target.checked)}
                className="h-3.5 w-3.5 accent-amber-500"
              />
              仅显示已启用房间
            </label>
          </div>
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            {entities.rooms
              .filter((r) => !onlyEnabledRooms || r.enabled)
              .map((r) => (
              <div
                key={r.id}
                className="flex items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs"
              >
                <div className="flex items-center gap-2.5 min-w-0">
                  <input
                    type="checkbox"
                    checked={r.enabled}
                    onChange={() => toggleRoomEnabled(r.id)}
                    className="h-4 w-4 accent-amber-500"
                  />
                  <div className="min-w-0">
                    <input
                      value={r.name}
                      onChange={(e) => updateRoomField(r.id, { name: e.target.value })}
                      className="w-28 rounded bg-transparent font-semibold text-white focus:bg-slate-900 focus:outline-none sm:w-36"
                    />
                    <div className="truncate text-[10px] text-slate-500">{r.temp_entity}</div>
                    {r.humidity_entity && (
                      <div className="truncate text-[10px] text-sky-400/70">{r.humidity_entity}</div>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <span className="text-[11px] text-slate-400">默认权重</span>
                  <input
                    type="number"
                    step="0.05"
                    min="0"
                    max="1"
                    value={r.default_weight}
                    onChange={(e) => updateRoomField(r.id, { default_weight: Number(e.target.value) })}
                    className="w-16 rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-right text-amber-300"
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Step 3: Controller & Anti-Short-Cycling Params */}
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
              <Sliders className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-white">3. 暖气片防频繁启停与算法参数微调</h2>
              <p className="text-xs text-slate-400">
                正常情况下由自学习模块自动渐进调优，这里可设置物理硬保护上下限。
              </p>
            </div>
          </div>
          <button
            disabled={busy}
            onClick={handleSaveParams}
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
              onChange={(e) => setParams({ ...params, auto_apply_learning: e.target.checked })}
              className="h-4 w-4 shrink-0 accent-amber-500"
            />
            <span>
              自动应用每日自学习结果（关闭时仅生成「待确认建议」，需你在复盘页手动采纳后才生效，推荐保持关闭）
            </span>
          </label>
        </div>

        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5 text-xs">
          {[
            { key: 'hysteresis_c', label: '控温死区 (±°C)', step: 0.05, min: 0.05, max: 2.0 },
            { key: 'command_min_interval_sec', label: '网关下发冷却 (秒)', step: 30, min: 30, max: 1800 },
            { key: 'open_window_drop_c', label: '开窗识别骤降 (°C)', step: 0.1, min: 0.4, max: 5.0 },
            { key: 'max_step_jump_c', label: '单步异常突变拦截 (°C)', step: 0.1, min: 0.5, max: 5.0 },
            { key: 'min_flow_temp', label: '运行最低水温 (°C)', step: 0.5, min: 25, max: 55 },
            { key: 'standby_flow_temp', label: '休眠/滑行水温 (°C)', step: 0.5, min: 20, max: 45 },
            { key: 'max_flow_temp', label: '最高安全水温 (°C)', step: 0.5, min: 40, max: 80 },
            { key: 'curve_slope', label: '补偿曲线斜率', step: 0.01, min: 0.2, max: 4.0 },
            { key: 'curve_intercept', label: '基础水温截距 (°C)', step: 0.5, min: 10, max: 45 },
            { key: 'kd', label: '升温斜率阻尼 Kd', step: 0.05, min: 0, max: 20 },
            { key: 'estimated_warmup_rate_c_per_h', label: '估算升温速率 (°C/h)', step: 0.05, min: 0.3, max: 4.0 },
            { key: 'retention_days', label: '历史数据保留天数', step: 1, min: 7, max: 365 },
            { key: 'sensor_stale_minutes', label: '传感器掉线判定 (分钟)', step: 10, min: 10, max: 720 },
            { key: 'gas_calibration_factor', label: '采暖燃气校准系数', step: 0.005, min: 0.005, max: 10.0 },
            { key: 'dhw_gas_calibration_factor', label: '生活热水燃气校准系数', step: 0.05, min: 0.05, max: 20.0 },
            { key: 'dhw_recovery_min_duration_min', label: '洗浴识别阈值 (分钟)', step: 1, min: 1, max: 60 },
            { key: 'dhw_recovery_session_gap_min', label: '连续洗浴合并间隔 (分钟)', step: 1, min: 0, max: 60 },
            { key: 'dhw_recovery_window_min', label: '浴后柔和恢复时长 (分钟)', step: 5, min: 0, max: 120 },
          ].map((field) => (
            <div key={field.key} className="rounded-xl border border-slate-800 bg-slate-950/60 p-3">
              <div className="text-[11px] text-slate-400">{field.label}</div>
              <input
                type="number"
                step={field.step}
                min={field.min}
                max={field.max}
                value={Number(params[field.key as keyof ControllerParams] ?? 1)}
                onChange={(e) =>
                  setParams({
                    ...params,
                    [field.key]: Number(e.target.value),
                  })
                }
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white focus:border-amber-500 focus:outline-none"
              />
            </div>
          ))}
        </div>

        {/* Gas meter reverse calibration helper */}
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
                  showToast('暂无 HA 昨日采暖原值，请等待数据同步或直接手动填写「燃气读数校准系数」。', false);
                  return;
                }
                if (!Number.isFinite(meterVal) || meterVal <= 0) {
                  showToast('请先输入昨日燃气表实测耗气立方数（m³），再点击反算。', false);
                  return;
                }
                const factor = Math.min(10, Math.max(0.005, Number(((meterVal * 10.0) / rawYest).toFixed(3))));
                setParams({ ...params, gas_calibration_factor: factor });
                showToast(`已反算校准系数为 ${factor}（按 1 m³ ≈ 10 kWh 折算），请点击上方「更新算法参数」保存生效。`, true);
              }}
              className="rounded-xl border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 font-medium text-amber-300 transition hover:bg-amber-500/25"
            >
              反算并填入系数
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
