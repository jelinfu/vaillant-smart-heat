import React, { Suspense, lazy, useCallback, useEffect, useState } from 'react';
import {
  Activity,
  CalendarClock,
  Eye,
  Flame,
  LineChart,
  Settings2,
  ShieldAlert,
  Wifi,
  WifiOff,
  Zap,
} from 'lucide-react';
import { api, connectStatusSocket } from './api';
import { useBeijingClock } from './hooks/useBeijingClock';
import { Dashboard } from './pages/Dashboard';
import type { AppConfig, ControlMode, ControlSnapshot, GasBillingConfig, ScheduleBlock, WorkCalendarConfig } from './types';

const Schedule = lazy(() => import('./pages/Schedule').then((m) => ({ default: m.Schedule })));
const Analytics = lazy(() => import('./pages/Analytics').then((m) => ({ default: m.Analytics })));
const SetupWizard = lazy(() => import('./pages/SetupWizard').then((m) => ({ default: m.SetupWizard })));

type TabKey = 'dashboard' | 'schedule' | 'analytics' | 'setup';

export function App() {
  const [tab, setTab] = useState<TabKey>('dashboard');
  const [snapshot, setSnapshot] = useState<ControlSnapshot | null>(null);
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [heroClockVisible, setHeroClockVisible] = useState(true);
  const clock = useBeijingClock(snapshot?.timestamp);
  const showTopClock = Boolean(snapshot) && (tab !== 'dashboard' || !heroClockVisible);

  const loadInitial = useCallback(async () => {
    try {
      const [st, cfg] = await Promise.all([api.getStatus(), api.getConfig()]);
      setSnapshot(st);
      setConfig(cfg);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '无法连接后端服务');
    }
  }, []);

  useEffect(() => {
    loadInitial();
    const unsub = connectStatusSocket((snap) => {
      setSnapshot(snap);
    });
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        loadInitial();
      }
    };
    const handlePageShow = () => {
      loadInitial();
    };
    document.addEventListener('visibilitychange', handleVisibility);
    window.addEventListener('pageshow', handlePageShow);
    return () => {
      unsub();
      document.removeEventListener('visibilitychange', handleVisibility);
      window.removeEventListener('pageshow', handlePageShow);
    };
  }, [loadInitial]);

  const handleQuickOverride = async (target: number) => {
    setBusy(true);
    try {
      const updated = await api.setOverride(true, target, 120, '快捷调温');
      setConfig(updated);
      const st = await api.getStatus();
      setSnapshot(st);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '操作失败');
    } finally {
      setBusy(false);
    }
  };

  const handleClearOverride = async () => {
    setBusy(true);
    try {
      const updated = await api.setOverride(false, 21.0, 60, '');
      setConfig(updated);
      const st = await api.getStatus();
      setSnapshot(st);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '操作失败');
    } finally {
      setBusy(false);
    }
  };

  const handleToggleControlMode = async (nextMode: ControlMode) => {
    if (nextMode === snapshot?.control_mode) {
      return;
    }
    if (
      nextMode === 'active' &&
      !window.confirm(
        '确定要切换到「自动接管模式」吗？切换后 SmartHeat 将按防频繁启停保护策略真实下发指令控制 Home Assistant 中的威能锅炉。建议先在观察模式核对 24 小时推荐曲线。'
      )
    ) {
      return;
    }
    if (
      nextMode === 'shadow' &&
      !window.confirm('确定切回「观察模式」吗？切换后将停止自动调节威能锅炉水温。')
    ) {
      return;
    }
    setBusy(true);
    try {
      const cfg = await api.switchControlMode(nextMode);
      setConfig(cfg);
      const st = await api.getStatus();
      setSnapshot(st);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '操作失败');
    } finally {
      setBusy(false);
    }
  };

  const handleSaveSchedules = async (schedules: ScheduleBlock[]) => {
    const cfg = await api.saveSchedules(schedules);
    setConfig(cfg);
    const st = await api.getStatus();
    setSnapshot(st);
  };

  const handleControlDHW = async (body: { operation_mode?: 'on' | 'off'; temperature?: number }) => {
    setBusy(true);
    try {
      const st = await api.controlDHW(body);
      setSnapshot(st);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '生活热水控制失败');
    } finally {
      setBusy(false);
    }
  };

  const handleComingHome = async () => {
    setBusy(true);
    try {
      const st = await api.triggerComingHome();
      setSnapshot(st);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '触发回家预热失败');
    } finally {
      setBusy(false);
    }
  };

  const handleCancelBoost = async () => {
    setBusy(true);
    try {
      const st = await api.cancelArrivalBoost();
      setSnapshot(st);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '取消速暖失败');
    } finally {
      setBusy(false);
    }
  };

  const handleSaveWorkCalendar = async (wc: WorkCalendarConfig) => {
    const cfg = await api.saveWorkCalendar(wc);
    setConfig(cfg);
    const st = await api.getStatus();
    setSnapshot(st);
  };

  const handleSyncWorkCalendar = async () => {
    const st = await api.syncWorkCalendar();
    setSnapshot(st);
  };

  const handleSaveGasBilling = async (gb: GasBillingConfig) => {
    const cfg = await api.saveGasBilling(gb);
    setConfig(cfg);
    const st = await api.getStatus();
    setSnapshot(st);
  };

  const navItems: { key: TabKey; label: string; shortLabel: string; icon: React.ReactNode }[] = [
    { key: 'dashboard', label: '供暖驾驶舱', shortLabel: '驾驶舱', icon: <Activity className="h-4 w-4" /> },
    { key: 'schedule', label: '排程与权重', shortLabel: '排程', icon: <CalendarClock className="h-4 w-4" /> },
    { key: 'analytics', label: '趋势与自学习', shortLabel: '复盘', icon: <LineChart className="h-4 w-4" /> },
    { key: 'setup', label: '连接与实体向导', shortLabel: '设置', icon: <Settings2 className="h-4 w-4" /> },
  ];

  return (
    <div className="min-h-screen bg-slate-950 pb-24 text-slate-100 lg:pb-6">
      {/* Top Bar */}
      <header className="safe-top sticky top-0 z-30 border-b border-slate-800/80 bg-slate-950/85 backdrop-blur-md">
        <div className="safe-x header-safe-x mx-auto flex max-w-7xl items-center justify-between gap-2 px-3 py-2.5 sm:gap-3 sm:px-4 sm:py-3">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-amber-500 to-orange-600 shadow-lg shadow-amber-500/20 sm:h-10 sm:w-10">
              <Flame className="h-5 w-5 text-slate-950" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-sm font-bold tracking-wide text-white sm:text-base">
                威能智能供暖 <span className="hidden font-normal text-amber-400 sm:inline">SmartHeat</span>
                <span className="ml-1.5 rounded-md bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
                  V3.0.4
                </span>
              </h1>
              <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                {snapshot?.connection_ok ? (
                  <span className="inline-flex items-center gap-1 truncate text-emerald-400">
                    <Wifi className="h-3 w-3 shrink-0" />
                    {snapshot.connection_mode === 'demo' ? '演示沙盒模式' : '已连接 HA'}
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 truncate text-rose-400">
                    <WifiOff className="h-3 w-3 shrink-0" />
                    {snapshot?.connection_message || '连接异常'}
                  </span>
                )}
                <span
                  aria-hidden={!showTopClock}
                  className={`inline-flex items-center gap-1 tabular-nums transition-all duration-200 ${
                    showTopClock ? 'opacity-100 translate-y-0' : 'pointer-events-none opacity-0 -translate-y-0.5'
                  }`}
                >
                  <span className="text-slate-600">·</span>
                  <span className={clock.isStale ? 'text-amber-300' : 'text-slate-300'}>{clock.label}</span>
                </span>
              </div>
            </div>
          </div>

          {/* Desktop Navigation */}
          <nav className="hidden items-center gap-1 rounded-2xl border border-slate-800 bg-slate-900 p-1 lg:flex">
            {navItems.map((item) => (
              <button
                key={item.key}
                onClick={() => setTab(item.key)}
                className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl px-3.5 py-1.5 text-xs font-medium transition ${
                  tab === item.key
                    ? 'bg-amber-500 text-slate-950 font-semibold shadow'
                    : 'text-slate-300 hover:bg-slate-800 hover:text-white'
                }`}
              >
                {item.icon}
                {item.label}
              </button>
            ))}
          </nav>

          {/* Shadow / Active Toggle */}
          {snapshot && (
            <div className="flex shrink-0 items-center rounded-xl border border-slate-800 bg-slate-900 p-1 text-xs">
              <button
                disabled={busy}
                onClick={() => handleToggleControlMode('shadow')}
                className={`flex shrink-0 items-center gap-1 whitespace-nowrap rounded-lg px-2.5 py-1.5 transition ${
                  snapshot.control_mode === 'shadow'
                    ? 'bg-sky-500/20 text-sky-300 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
                title="仅计算并记录推荐曲线，不下发到锅炉"
              >
                <Eye className="h-3.5 w-3.5" />
                <span className="sm:hidden">观察</span>
                <span className="hidden sm:inline">观察模式</span>
              </button>
              <button
                disabled={busy}
                onClick={() => handleToggleControlMode('active')}
                className={`flex shrink-0 items-center gap-1 whitespace-nowrap rounded-lg px-2.5 py-1.5 transition ${
                  snapshot.control_mode === 'active'
                    ? 'bg-amber-500 text-slate-950 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
                title="真实下发指令控制 Home Assistant 中的威能实体"
              >
                <Zap className="h-3.5 w-3.5" />
                <span className="sm:hidden">接管</span>
                <span className="hidden sm:inline">自动接管</span>
              </button>
            </div>
          )}
        </div>
      </header>

      {/* Main Content */}
      <main className="safe-x mx-auto max-w-7xl px-3 pt-4 sm:px-4 sm:pt-5">
        {error && (
          <div className="mb-4 flex items-center gap-2 rounded-2xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-300">
            <ShieldAlert className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {!snapshot || !config ? (
          <div className="flex h-64 items-center justify-center text-sm text-slate-400">
            正在加载威能供暖引擎状态...
          </div>
        ) : (
          <Suspense
            fallback={
              <div className="flex h-48 items-center justify-center text-xs text-slate-400">
                正在按需加载页面模块...
              </div>
            }
          >
            {tab === 'dashboard' && (
              <Dashboard
                snapshot={snapshot}
                onQuickOverride={handleQuickOverride}
                onClearOverride={handleClearOverride}
                onControlDHW={handleControlDHW}
                onComingHome={handleComingHome}
                onCancelBoost={handleCancelBoost}
                onHeroClockVisibilityChange={setHeroClockVisible}
                busy={busy}
              />
            )}
            {tab === 'schedule' && (
              <Schedule
                schedules={config.schedules}
                rooms={config.entities.rooms}
                warmupRate={config.params.estimated_warmup_rate_c_per_h ?? 1.2}
                outdoorTemp={snapshot.outdoor_temp}
                params={config.params}
                thermalModel={snapshot.thermal_model}
                gasBillingSummary={snapshot.gas_billing_summary}
                workCalendar={config.work_calendar}
                commuteStatus={snapshot.commute_status}
                onSave={handleSaveSchedules}
                onSaveWorkCalendar={handleSaveWorkCalendar}
                onSyncWorkCalendar={handleSyncWorkCalendar}
              />
            )}
            {tab === 'analytics' && (
              <Analytics
                snapshot={snapshot}
                autoApplyLearning={config.params.auto_apply_learning ?? false}
                gasBilling={config.gas_billing}
                onSaveGasBilling={handleSaveGasBilling}
                onRefresh={loadInitial}
              />
            )}
            {tab === 'setup' && <SetupWizard config={config} snapshot={snapshot} onRefresh={loadInitial} />}
          </Suspense>
        )}
      </main>

      {/* Mobile & Foldable Bottom Navigation */}
      <nav className="safe-bottom fixed inset-x-0 bottom-0 z-30 flex items-center justify-around border-t border-slate-800 bg-slate-950/95 px-1 pt-1.5 backdrop-blur-md lg:hidden">
        {navItems.map((item) => (
          <button
            key={item.key}
            onClick={() => setTab(item.key)}
            className={`flex min-h-[44px] flex-1 flex-col items-center justify-center gap-1 rounded-xl px-2 py-1 text-[11px] transition ${
              tab === item.key ? 'text-amber-400 font-semibold' : 'text-slate-400'
            }`}
          >
            {item.icon}
            <span className="truncate">{item.shortLabel}</span>
          </button>
        ))}
      </nav>
    </div>
  );
}

export default App;
