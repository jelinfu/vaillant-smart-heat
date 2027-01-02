export const WEEKDAY_CN = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const;

const BEIJING_OFFSET_MS = 8 * 3600 * 1000;

function toBeijingShiftedDate(ms: number): Date {
  return new Date(ms + BEIJING_OFFSET_MS);
}

function parseTimestampMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : null;
}

export function formatBeijingClock(ms: number): { dateWeekTime: string; hm: string } {
  const d = toBeijingShiftedDate(ms);
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const wk = WEEKDAY_CN[d.getUTCDay()];
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const min = String(d.getUTCMinutes()).padStart(2, '0');
  return {
    dateWeekTime: `${mm}/${dd} ${wk} ${hh}:${min}`,
    hm: `${hh}:${min}`,
  };
}

export function formatBeijingHM(iso: string | null | undefined): string | null {
  const ms = parseTimestampMs(iso);
  if (ms === null) return null;
  return formatBeijingClock(ms).hm;
}

export function formatBeijingMMDD(iso: string | null | undefined): string {
  const ms = parseTimestampMs(iso);
  if (ms === null) return '--/--';
  const d = toBeijingShiftedDate(ms);
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  return `${mm}/${dd}`;
}

export function formatBeijingMMDDHM(iso: string | null | undefined): string {
  const ms = parseTimestampMs(iso);
  if (ms === null) return '--';
  const d = toBeijingShiftedDate(ms);
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const min = String(d.getUTCMinutes()).padStart(2, '0');
  return `${mm}/${dd} ${hh}:${min}`;
}

export function formatBeijingTime(iso: string | null | undefined): string {
  const ms = parseTimestampMs(iso);
  if (ms === null) return '--:--:--';
  const d = toBeijingShiftedDate(ms);
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const min = String(d.getUTCMinutes()).padStart(2, '0');
  const sec = String(d.getUTCSeconds()).padStart(2, '0');
  return `${hh}:${min}:${sec}`;
}

export function formatBeijingDateTime(iso: string | null | undefined): string {
  const ms = parseTimestampMs(iso);
  if (ms === null) return '--';
  const d = toBeijingShiftedDate(ms);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const min = String(d.getUTCMinutes()).padStart(2, '0');
  return `${yyyy}/${mm}/${dd} ${hh}:${min}`;
}

/**
 * 返回北京时间星期索引（0=周一 ... 6=周日），与后端/排程 blocks.days 保持一致。
 */
export function getBeijingWeekday(ms: number = Date.now()): number {
  const d = toBeijingShiftedDate(ms);
  const utcDay = d.getUTCDay(); // 0=周日 .. 6=周六
  return (utcDay + 6) % 7;
}

export function getBeijingTomorrowWeekday(ms: number = Date.now()): number {
  return (getBeijingWeekday(ms) + 1) % 7;
}
