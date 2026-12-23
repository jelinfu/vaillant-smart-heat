import type {
  AppConfig,
  ControlActionLog,
  ControlMode,
  ControlSnapshot,
  DiscoveredEntities,
  EntityBinding,
  GasBillingConfig,
  HAConfig,
  HeatingSystemProfile,
  HydronicBalanceReport,
  LearningSnapshot,
  OccupancyConfig,
  ReliabilityConfig,
  ReplayReport,
  ScheduleBlock,
  TelemetryPoint,
  WeatherForecastResponse,
} from './types';

function getAppBaseHref(): string {
  const { origin, pathname } = window.location;
  const normalizedPath = pathname.endsWith('/') ? pathname : `${pathname}/`;
  return `${origin}${normalizedPath}`;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const relPath = path.replace(/^\.?\//, '');
  const targetUrl = new URL(relPath, getAppBaseHref()).toString();
  const resp = await fetch(targetUrl, {
    headers: {
      'Content-Type': 'application/json',
      ...(options?.headers ?? {}),
    },
    ...options,
  });
  if (!resp.ok) {
    let msg = `请求失败 (${resp.status})`;
    try {
      const err = await resp.json();
      if (err?.detail) msg = String(err.detail);
    } catch {
      // ignore json parse error
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export const api = {
  getStatus: () => request<ControlSnapshot>('./api/status'),
  getConfig: () => request<AppConfig>('./api/config'),
  saveHAConfig: (body: HAConfig) =>
    request<AppConfig>('./api/config/ha', { method: 'PUT', body: JSON.stringify(body) }),
  testHAConnection: (body: HAConfig) =>
    request<{ ok: boolean; message: string }>('./api/config/ha/test', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  switchControlMode: (control_mode: ControlMode) =>
    request<AppConfig>('./api/config/control-mode', {
      method: 'POST',
      body: JSON.stringify({ control_mode }),
    }),
  saveEntities: (body: EntityBinding) =>
    request<AppConfig>('./api/config/entities', { method: 'PUT', body: JSON.stringify(body) }),
  saveProfile: (body: HeatingSystemProfile) =>
    request<AppConfig>('./api/config/profile', { method: 'PUT', body: JSON.stringify(body) }),
  resetExpertOverrides: () =>
    request<AppConfig>('./api/config/profile/reset-overrides', { method: 'POST' }),
  setOverride: (active: boolean, target_temp: number, duration_minutes = 120, reason = '手动快速调温') =>
    request<AppConfig>('./api/override', {
      method: 'POST',
      body: JSON.stringify({ active, target_temp, duration_minutes, reason }),
    }),
  controlDHW: (body: { operation_mode?: 'on' | 'off'; temperature?: number }) =>
    request<ControlSnapshot>('./api/dhw', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  scanEntities: () => request<DiscoveredEntities>('./api/discovery/scan'),
  getNotifyServices: () => request<{ services: string[] }>('./api/discovery/notify-services'),
  sendTestNotification: () =>
    request<{ ok: boolean; message: string }>('./api/notify/test', { method: 'POST' }),
  saveSchedules: (schedules: ScheduleBlock[]) =>
    request<AppConfig>('./api/schedules', { method: 'PUT', body: JSON.stringify(schedules) }),
  saveOccupancy: (body: OccupancyConfig) =>
    request<AppConfig>('./api/config/occupancy', { method: 'PUT', body: JSON.stringify(body) }),
  syncWorkCalendar: () => request<ControlSnapshot>('./api/commute/sync', { method: 'POST' }),
  triggerComingHome: () => request<ControlSnapshot>('./api/commute/coming-home', { method: 'POST' }),
  cancelArrivalBoost: () => request<ControlSnapshot>('./api/commute/cancel-boost', { method: 'POST' }),
  saveGasBilling: (body: GasBillingConfig) =>
    request<AppConfig>('./api/config/gas-billing', { method: 'PUT', body: JSON.stringify(body) }),
  saveReliabilityConfig: (body: ReliabilityConfig) =>
    request<AppConfig>('./api/config/reliability', { method: 'PUT', body: JSON.stringify(body) }),
  testRoomFan: (body: {
    room_id?: string | null;
    fan_entity?: string | null;
    action: 'start' | 'stop';
    speed_pct?: number | null;
    duration_sec?: number;
  }) =>
    request<{
      ok: boolean;
      action?: string;
      entity_id?: string;
      speed_pct?: number;
      gear_label?: string;
      percentage_step?: number | null;
      duration_sec?: number;
      message: string;
    }>('./api/fans/test', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  runReplay: (hours: number, candidate_profile: HeatingSystemProfile) =>
    request<ReplayReport>('./api/replay', {
      method: 'POST',
      body: JSON.stringify({ hours, candidate_profile }),
    }),
  triggerReliabilityReload: (target: 'sensors' | 'boiler') =>
    request<{ ok: boolean; entity_id?: string; message: string }>(
      `./api/reliability/reload?target=${target}`,
      { method: 'POST' }
    ),
  getReliabilityBlueprint: () =>
    request<{ entity_id: string; control_entity?: string | null; safe_flow_temp: number; yaml: string }>(
      './api/reliability/blueprint'
    ),
  getHydronicBalance: (hours = 72) =>
    request<HydronicBalanceReport>(`./api/analytics/hydronic-balance?hours=${hours}`),
  getTelemetry: (hours = 24, scope: 'today' | 'rolling' = 'rolling') =>
    request<{ hours: number; scope?: string; count: number; items: TelemetryPoint[] }>(
      `./api/telemetry?hours=${hours}&scope=${scope}`
    ),
  clearTelemetry: () =>
    request<{ ok: boolean; message: string }>('./api/telemetry/clear', { method: 'POST' }),
  getActions: (limit = 50) =>
    request<{ count: number; items: ControlActionLog[] }>(`./api/actions?limit=${limit}`),
  getLearningHistory: () => request<LearningSnapshot[]>('./api/learning/history'),
  runLearning: (apply?: boolean) =>
    request<LearningSnapshot>(
      apply === undefined ? './api/learning/run' : `./api/learning/run?apply_changes=${apply}`,
      { method: 'POST' }
    ),
  applyLearning: (id: number) =>
    request<HeatingSystemProfile>(`./api/learning/apply/${id}`, { method: 'POST' }),
  dismissLearning: (id: number) =>
    request<{ ok: boolean }>(`./api/learning/dismiss/${id}`, { method: 'POST' }),
  rollbackLearning: (id: number) =>
    request<HeatingSystemProfile>(`./api/learning/rollback/${id}`, { method: 'POST' }),
  getWeatherForecast: (refresh = false) =>
    request<WeatherForecastResponse>(
      refresh ? './api/weather/forecast?refresh=true' : './api/weather/forecast'
    ),
};

export function connectStatusSocket(onMessage: (snap: ControlSnapshot) => void): () => void {
  let ws: WebSocket | null = null;
  let closed = false;
  let retryTimer: number | null = null;

  const connect = () => {
    if (closed) return;
    if (retryTimer !== null) {
      window.clearTimeout(retryTimer);
      retryTimer = null;
    }
    const wsUrlObj = new URL('api/ws', getAppBaseHref());
    wsUrlObj.protocol = wsUrlObj.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(wsUrlObj.toString());
    ws = socket;

    socket.onmessage = (ev) => {
      try {
        onMessage(JSON.parse(ev.data) as ControlSnapshot);
      } catch {
        // ignore invalid frame
      }
    };

    socket.onclose = () => {
      if (ws === socket) ws = null;
      if (!closed) retryTimer = window.setTimeout(connect, 3000);
    };

    socket.onerror = () => socket.close();
  };

  const reconnectNow = () => {
    if (closed) return;
    if (retryTimer !== null) {
      window.clearTimeout(retryTimer);
      retryTimer = null;
    }
    if (ws) {
      const prev = ws;
      ws = null;
      prev.onclose = null;
      prev.onerror = null;
      prev.close();
    }
    connect();
  };

  const onVis = () => {
    if (document.visibilityState === 'visible') reconnectNow();
  };
  document.addEventListener('visibilitychange', onVis);
  window.addEventListener('online', reconnectNow);
  connect();

  return () => {
    closed = true;
    document.removeEventListener('visibilitychange', onVis);
    window.removeEventListener('online', reconnectNow);
    if (retryTimer !== null) window.clearTimeout(retryTimer);
    ws?.close();
  };
}
