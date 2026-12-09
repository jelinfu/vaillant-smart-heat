import { useEffect, useState } from 'react';

const WEEKDAY_CN = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const;

function toBeijingShiftedDate(ms: number): Date {
  return new Date(ms + 8 * 3600 * 1000);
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

export function useBeijingClock(snapshotTimestamp?: string | null) {
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  useEffect(() => {
    const id = setInterval(() => {
      setNowMs(Date.now());
    }, 10000);
    return () => clearInterval(id);
  }, []);

  const { dateWeekTime, hm } = formatBeijingClock(nowMs);

  let isStale = false;
  let snapshotHm = hm;
  if (snapshotTimestamp) {
    const snapMs = Date.parse(snapshotTimestamp);
    if (Number.isFinite(snapMs)) {
      snapshotHm = formatBeijingClock(snapMs).hm;
      isStale = nowMs - snapMs > 90000;
    }
  }

  return {
    label: dateWeekTime,
    hm,
    isStale,
    snapshotHm,
  };
}
