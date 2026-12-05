import React, { useCallback, useEffect, useState } from 'react';
import {
  Cloud,
  CloudDrizzle,
  CloudFog,
  CloudLightning,
  CloudRain,
  CloudSnow,
  CloudSun,
  Droplets,
  Moon,
  RefreshCw,
  Sun,
  Wind,
} from 'lucide-react';
import { api } from '../api';
import type { WeatherForecastResponse } from '../types';

const WEEKDAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function renderConditionIcon(condition?: string | null) {
  const cls = 'h-4 w-4 shrink-0';
  switch (condition) {
    case 'sunny':
      return <Sun className={`${cls} text-amber-400`} />;
    case 'clear-night':
      return <Moon className={`${cls} text-indigo-300`} />;
    case 'partlycloudy':
      return <CloudSun className={`${cls} text-amber-300`} />;
    case 'cloudy':
      return <Cloud className={`${cls} text-slate-300`} />;
    case 'rainy':
      return <CloudDrizzle className={`${cls} text-sky-400`} />;
    case 'pouring':
      return <CloudRain className={`${cls} text-sky-300`} />;
    case 'snowy':
    case 'snowy-rainy':
    case 'hail':
      return <CloudSnow className={`${cls} text-cyan-200`} />;
    case 'fog':
      return <CloudFog className={`${cls} text-slate-400`} />;
    case 'lightning':
    case 'lightning-rainy':
      return <CloudLightning className={`${cls} text-yellow-300`} />;
    case 'windy':
    case 'windy-variant':
      return <Wind className={`${cls} text-teal-300`} />;
    default:
      return <Cloud className={`${cls} text-slate-400`} />;
  }
}

export const WeatherWeekCard: React.FC = () => {
  const [data, setData] = useState<WeatherForecastResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async (force = false) => {
    if (force) setRefreshing(true);
    try {
      const resp = await api.getWeatherForecast(force);
      setData(resp);
    } catch {
      // Keep previous data or compact notice on transient failure
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    load(false);
    const timer = window.setInterval(() => {
      load(false);
    }, 30 * 60 * 1000);
    const onVis = () => {
      if (document.visibilityState === 'visible') {
        load(false);
      }
    };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [load]);

  if (loading && !data) {
    return (
      <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 text-xs text-slate-400 sm:p-5">
        正在获取未来一周天气与预计采暖用气...
      </div>
    );
  }

  if (!data || !data.available || data.days.length === 0) {
    return (
      <div className="flex items-center justify-between gap-2 rounded-3xl border border-slate-800 bg-slate-900/90 p-4 text-xs text-slate-400 sm:p-5">
        <span>{data?.message || '暂未获取到未来天气预报数据'}</span>
        <button
          type="button"
          disabled={refreshing}
          onClick={() => load(true)}
          className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] text-slate-300 transition hover:text-white disabled:opacity-50"
          title="重新获取天气预报"
        >
          <RefreshCw className={`h-3 w-3 ${refreshing ? 'animate-spin' : ''}`} />
          重试
        </button>
      </div>
    );
  }

  return (
    <div className="rounded-3xl border border-slate-800 bg-slate-900/90 p-4 sm:p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-sm font-semibold text-slate-200">
          <CloudSun className="h-4 w-4 text-amber-400" />
          未来 {data.days.length} 天天气 · 预计采暖用气
        </span>
        <div className="flex items-center gap-2">
          {data.week_total_m3 != null && (
            <span className="rounded-full border border-amber-500/30 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-300">
              合计 ≈ {data.week_total_m3.toFixed(1)} m³
            </span>
          )}
          <button
            type="button"
            disabled={refreshing}
            onClick={() => load(true)}
            className="flex h-6 w-6 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-400 transition hover:border-slate-700 hover:text-slate-200 disabled:opacity-50"
            title="刷新天气预报"
          >
            <RefreshCw className={`h-3 w-3 ${refreshing ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      <div className="overflow-x-auto pb-1">
        <div className="grid grid-flow-col auto-cols-[minmax(5.25rem,1fr)] gap-2 sm:gap-2.5">
          {data.days.map((d, idx) => {
            const dayTitle = d.is_today ? '今天' : idx === 1 ? '明天' : WEEKDAY_LABELS[d.weekday] ?? '--';
            const mmdd = d.date.slice(5).replace('-', '/');
            return (
              <div
                key={d.date}
                className={`flex flex-col items-center rounded-xl border px-2 py-2 text-center ${
                  d.is_today
                    ? 'border-amber-500/35 bg-amber-500/10'
                    : 'border-slate-800/80 bg-slate-950/60'
                }`}
              >
                <div className={`text-[11px] font-medium ${d.is_today ? 'text-amber-300' : 'text-slate-200'}`}>
                  {dayTitle}
                </div>
                <div className="text-[10px] text-slate-500">{mmdd}</div>

                <div className="my-1.5 flex flex-col items-center gap-0.5">
                  {renderConditionIcon(d.condition)}
                  <span className="text-[10px] text-slate-300">{d.condition_label}</span>
                </div>

                <div className="text-xs leading-tight">
                  <span className="font-semibold text-white">
                    {d.temp_high != null ? `${Math.round(d.temp_high)}°` : '--'}
                  </span>
                  <span className="mx-0.5 text-slate-600">/</span>
                  <span className="text-slate-400">
                    {d.temp_low != null ? `${Math.round(d.temp_low)}°` : '--'}
                  </span>
                </div>

                {d.precipitation_probability != null && d.precipitation_probability >= 20 ? (
                  <div className="mt-1 inline-flex items-center gap-0.5 text-[10px] text-sky-400">
                    <Droplets className="h-2.5 w-2.5" />
                    {Math.round(d.precipitation_probability)}%
                  </div>
                ) : d.precipitation != null && d.precipitation >= 0.1 ? (
                  <div className="mt-1 inline-flex items-center gap-0.5 text-[10px] text-sky-400">
                    <Droplets className="h-2.5 w-2.5" />
                    {d.precipitation.toFixed(1)}mm
                  </div>
                ) : (
                  <div className="mt-1 h-[14px]" />
                )}

                {d.est_gas_m3 != null && (
                  <div className="mt-1 w-full border-t border-slate-800/70 pt-1 text-[10px] leading-tight">
                    <div className="font-medium text-amber-300">≈{d.est_gas_m3.toFixed(1)}m³</div>
                    {d.is_today && d.actual_gas_m3 != null && (
                      <div className="mt-0.5 text-[9px] text-slate-400">已用 {d.actual_gas_m3.toFixed(1)}</div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div className="mt-2 text-[11px] text-slate-400">
        {data.gas_k_m3_per_cday != null ? (
          <>
            按排程平均目标温与预报均温估算 · 基于近 {data.gas_basis_days} 天实测（
            {data.gas_k_m3_per_cday.toFixed(2)} m³/°C·天）
          </>
        ) : (
          <>用气估算需积累至少 1 个完整自然日实测数据后自动启用</>
        )}
        {data.source === 'hourly' && ' · 当前天气源仅提供逐小时预报'}
      </div>
    </div>
  );
};
