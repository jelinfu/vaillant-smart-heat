import { useEffect, useState } from 'react';
import { formatBeijingClock } from '../utils/time';

export interface BeijingClockValue {
  label: string;
  hm: string;
  isStale: boolean;
  snapshotHm: string;
}

export { formatBeijingClock };

export function useBeijingClock(
  snapshotTimestamp?: string | null,
  enabled = true
): BeijingClockValue {
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  useEffect(() => {
    if (!enabled) return;
    const id = setInterval(() => {
      setNowMs(Date.now());
    }, 10000);
    return () => clearInterval(id);
  }, [enabled]);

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
