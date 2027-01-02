import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  CalendarClock,
  Eye,
  Flame,
  LineChart,
  RefreshCw,
  Settings2,
  ShieldAlert,
  Wifi,
  WifiOff,
  Zap,
} from 'lucide-react';
import { api, connectStatusSocket } from './api';
import type { SocketConnectionState, SocketHandle } from './api';
import { GlassConfirmModal } from './components/GlassConfirmModal';
import { useBeijingClock } from './hooks/useBeijingClock';
import { Dashboard } from './pages/Dashboard';
import type { AppConfig, ControlMode, ControlSnapshot, GasBillingConfig, OccupancyConfig, ScheduleBlock } from './types';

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
  const [pendingControlMode, setPendingControlMode] = useState<ControlMode | null>(null);
  const [wsState, setWsState] = useState<SocketConnectionState>('connecting');
  const socketRef = useRef<SocketHandle | null>(null);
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
    const handle = connectStatusSocket(
      (snap) => {
        setSnapshot(snap);
      },
      (state) => {
        setWsState(state);
      }
    );
    socketRef.current = handle;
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
      handle.close();
      socketRef.current = null;
      document.removeEventListener('visibilitychange', handleVisibility);
      window.removeEventListener('pageshow', handlePageShow);
    };
  }, [loadInitial]);

  const handleReconnectWs = () => {
    socketRef.current?.reconnect();
    loadInitial();
  };

  const handleQuickOverride = async (target: number): Promise<boolean> => {
    setBusy(true);
    try {
      const updated = await api.setOverride(true, target, 120, '快捷调温');
      setConfig(updated);
      const st = await api.getStatus();
      setSnapshot(st);
      setError(null);
      return true;
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '操作失败');
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleClearOverride = async (): Promise<boolean> => {
    setBusy(true);
    try {
      const updated = await api.setOverride(false, 21.0, 60, '');
      setConfig(updated);
      const st = await api.getStatus();
      setSnapshot(st);
      setError(null);
      return true;
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '操作失败');
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleToggleControlMode = (nextMode: ControlMode) => {
    if (nextMode === snapshot?.control_mode) {
      return;
    }
    setPendingControlMode(nextMode);
  };

  const confirmToggleControlMode = async () => {
    if (!pendingControlMode) return;
    const nextMode = pendingControlMode;
    setPendingControlMode(null);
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

  const handleControlDHW = async (body: { operation_mode?: 'on' | 'off'; temperature?: number }): Promise<boolean> => {
    setBusy(true);
    try {
      const st = await api.controlDHW(body);
      setSnapshot(st);
      setError(null);
      return true;
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '生活热水控制失败');
      return false;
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

  const handleSaveOccupancy = async (occ: OccupancyConfig) => {
    const cfg = await api.saveOccupancy(occ);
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

  const thermalState = snapshot?.thermal?.state === 'standby_coast' ? 'standby' : 'burning';

  return (
    <div
      data-thermal={thermalState}
      className="relative min-h-screen bg-[#100B08] pb-28 text-[#FBF4EC] lg:pb-8"
    >
      {/* Static sculpted warm luminous optical field behind A1 Liquid Glass panes */}
      <div className="liquid-bg-aura" aria-hidden="true">
        <div className="lg-orb lg-ribbon-1" />
        <div className="lg-orb lg-orb-hero" />
        <div className="lg-orb lg-orb-boiler" />
        <div className="lg-orb lg-ribbon-2" />
        <div className="lg-orb lg-orb-bottom" />
        <div className="lg-orb lg-orb-bottom-right" />
        <div className="lg-arc-ring" />
        <div className="lg-arc-ring-2" />
      </div>

      <div className="relative z-10">
      {/* Top Bar */}
      <header className="glass-bar safe-top sticky top-0 z-30">
        <div className="safe-x header-safe-x mx-auto flex max-w-7xl items-center justify-between gap-2 px-3 py-2.5 sm:gap-3 sm:px-4 sm:py-3">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl border border-[#ffe8c8]/45 bg-gradient-to-br from-[#FFD398] via-[#EE943E] to-[#C45824] shadow-[inset_0_1.5px_0_rgba(255,252,244,0.68),0_8px_24px_-6px_rgba(244,152,58,0.56)] sm:h-10 sm:w-10">
              <Flame className="h-5 w-5 text-[#1E1006]" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-sm font-bold tracking-[-0.015em] text-[#FFF9F0] sm:text-base">
                威能智能供暖 <span className="hidden font-normal text-[#FFD5A0]/95 sm:inline">SmartHeat</span>
                <span className="glass-pill ml-1.5 rounded-full px-2 py-0.5 text-[10px] font-medium text-[#FFD5A0]">
                  V5.1.0
                </span>
              </h1>
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[#E6D2BA]/75">
                {snapshot?.connection_ok ? (
                  <span className="inline-flex items-center gap-1 truncate text-[#A8E8CA]">
                    <Wifi className="h-3 w-3 shrink-0" />
                    {snapshot.connection_mode === 'demo' ? '演示沙盒模式' : '已连接 HA'}
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 truncate text-rose-300">
                    <WifiOff className="h-3 w-3 shrink-0" />
                    {snapshot?.connection_message || '连接异常'}
                  </span>
                )}
                {wsState === 'closed' && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-amber-300/35 bg-amber-400/15 px-1.5 py-0.5 text-[10px] text-[#FFD5A0]">
                    <span>实时通道已断开</span>
                    <button
                      type="button"
                      onClick={handleReconnectWs}
                      className="inline-flex items-center gap-0.5 font-semibold underline decoration-[#FFD5A0]/60 underline-offset-2 hover:text-[#FFF9F0]"
                    >
                      <RefreshCw className="h-2.5 w-2.5" />
                      重连
                    </button>
                  </span>
                )}
                <span
                  aria-hidden={!showTopClock}
                  className={`inline-flex items-center gap-1 tabular-nums transition-[opacity,transform] duration-150 ease-[var(--ease-out)] ${
                    showTopClock ? 'opacity-100 translate-y-0' : 'pointer-events-none opacity-0 -translate-y-0.5'
                  }`}
                >
                  <span className="text-[#ffe8cc]/25">·</span>
                  <span className={clock.isStale ? 'text-amber-300' : 'text-[#F5E8D8]/90'}>{clock.label}</span>
                </span>
              </div>
            </div>
          </div>

          {/* Desktop Navigation (Liquid Glass Segmented Capsule — zero-animation instant switch) */}
          <nav aria-label="主导航" className="glass-segment hidden items-center gap-1 rounded-full p-1 lg:flex">
            {navItems.map((item) => (
              <button
                key={item.key}
                type="button"
                aria-current={tab === item.key ? 'page' : undefined}
                onClick={() => setTab(item.key)}
                className={`glass-press flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3.5 py-1.5 text-xs font-medium ${
                  tab === item.key
                    ? 'glass-button-primary font-semibold'
                    : 'text-[#E6D2BA]/75 hover:bg-white/[0.08] hover:text-[#FFF8EE]'
                }`}
              >
                {item.icon}
                {item.label}
              </button>
            ))}
          </nav>

          {/* Shadow / Active Toggle */}
          {snapshot && (
            <div className="glass-segment flex shrink-0 items-center rounded-full p-1 text-xs">
              <button
                disabled={busy}
                onClick={() => handleToggleControlMode('shadow')}
                className={`glass-press flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-1.5 ${
                  snapshot.control_mode === 'shadow'
                    ? 'border border-sky-200/38 bg-sky-400/20 text-[#BEE4F5] font-semibold shadow-[inset_0_1px_0_rgba(255,255,255,0.26)]'
                    : 'text-[#E6D2BA]/75 hover:bg-white/[0.06] hover:text-[#FFF8EE]'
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
                className={`glass-press flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-1.5 ${
                  snapshot.control_mode === 'active'
                    ? 'glass-button-primary font-semibold'
                    : 'text-[#E6D2BA]/75 hover:bg-white/[0.06] hover:text-[#FFF8EE]'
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
          <div
            role="alert"
            aria-live="assertive"
            className="glass-banner mb-4 flex items-center justify-between gap-2 rounded-2xl border border-rose-400/35 bg-rose-500/12 p-4 text-xs text-rose-200"
          >
            <div className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 shrink-0 text-rose-300" />
              <span>{error}</span>
            </div>
            <button
              type="button"
              onClick={() => setError(null)}
              aria-label="关闭错误提示"
              className="shrink-0 rounded-lg px-2 py-1 text-[11px] text-rose-200/80 hover:bg-rose-500/20 hover:text-rose-100"
            >
              关闭
            </button>
          </div>
        )}

        {!snapshot || !config ? (
          <div className="glass-surface mx-auto mt-10 flex h-44 max-w-md items-center justify-center rounded-3xl text-sm text-[#E6D2BA]">
            正在加载威能供暖引擎状态...
          </div>
        ) : (
          <Suspense
            fallback={
              <div className="glass-surface mx-auto mt-6 flex h-36 max-w-md items-center justify-center rounded-3xl text-xs text-[#E6D2BA]">
                正在按需加载页面模块...
              </div>
            }
          >
            {tab === 'dashboard' && (
              <Dashboard
                snapshot={snapshot}
                clock={clock}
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
                warmupRate={config.profile.estimated_warmup_rate_c_per_h ?? 1.2}
                outdoorTemp={snapshot.outdoor_temp}
                thermalModel={snapshot.thermal_model}
                gasBillingSummary={snapshot.gas_billing_summary}
                occupancy={config.occupancy}
                occupancyStatus={snapshot.occupancy_status}
                onSave={handleSaveSchedules}
                onSaveOccupancy={handleSaveOccupancy}
                onSyncWorkCalendar={handleSyncWorkCalendar}
              />
            )}
            {tab === 'analytics' && (
              <Analytics
                snapshot={snapshot}
                profile={config.profile}
                autoApplyLearning={config.profile.auto_apply_learning ?? false}
                gasBilling={config.gas_billing}
                onSaveGasBilling={handleSaveGasBilling}
                onRefresh={loadInitial}
              />
            )}
            {tab === 'setup' && <SetupWizard config={config} snapshot={snapshot} onRefresh={loadInitial} />}
          </Suspense>
        )}
      </main>

      {/* Mobile & Foldable Floating Liquid Glass Capsule Dock (iOS 26 Style — zero-animation instant switch) */}
      <div className="pointer-events-none fixed inset-x-0 bottom-0 z-30 flex justify-center px-3 pb-[max(0.6rem,env(safe-area-inset-bottom))] lg:hidden">
        <nav aria-label="底部导航" className="glass-dock pointer-events-auto flex w-full max-w-md items-center justify-around gap-1 rounded-full p-1.5">
          {navItems.map((item) => (
            <button
              key={item.key}
              type="button"
              aria-current={tab === item.key ? 'page' : undefined}
              onClick={() => setTab(item.key)}
              className={`glass-press flex min-h-[46px] flex-1 flex-col items-center justify-center gap-0.5 rounded-full px-2 py-1 text-[11px] ${
                tab === item.key
                  ? 'border border-[#ffe4be]/40 bg-gradient-to-b from-[#fff8ec]/22 to-amber-400/12 font-semibold text-[#FFD5A0] shadow-[inset_0_1px_0_rgba(255,252,245,0.42),0_6px_16px_-8px_rgba(244,163,74,0.48)]'
                  : 'border border-transparent text-[#E6D2BA]/72 hover:bg-white/[0.06] hover:text-[#FFF8EE]'
              }`}
            >
              {item.icon}
              <span className="truncate">{item.shortLabel}</span>
            </button>
          ))}
        </nav>
      </div>

      <GlassConfirmModal
        open={pendingControlMode !== null}
        title={
          pendingControlMode === 'active'
            ? '确定切换到「自动接管模式」吗？'
            : '确定切回「观察模式」吗？'
        }
        description={
          pendingControlMode === 'active'
            ? '切换后 SmartHeat 将按防频繁启停保护策略真实下发指令控制 Home Assistant 中的威能锅炉。建议先在观察模式核对 24 小时推荐曲线。'
            : '切换后将停止自动调节威能锅炉水温，仅保留推荐曲线记录。'
        }
        confirmLabel={pendingControlMode === 'active' ? '确认开启自动接管' : '确认切回观察模式'}
        tone={pendingControlMode === 'active' ? 'amber' : 'danger'}
        busy={busy}
        onConfirm={confirmToggleControlMode}
        onCancel={() => setPendingControlMode(null)}
      />
      </div>
    </div>
  );
}

export default App;
