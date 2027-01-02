"""Multi-room weighted temperature fusion, backup failover, and slope estimator."""

from __future__ import annotations

from collections import deque
import statistics
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Deque, Dict, List, Literal, Optional, Set, Tuple

import numpy as np

from .models import ResolvedControlProfile, RoomReading, RoomSensorConfig
from .numerics import safe_float as _safe_float


def _parse_iso_dt(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _extract_device_prefix(entity_id: str) -> Optional[str]:
    """Extract normalized device prefix from entity_id (e.g. zhimi_cn_78633534_v6)."""
    if not entity_id:
        return None
    obj = entity_id.split(".", 1)[-1].lower()
    prefix = re.sub(r"_(temperature|temp|wen_du)(?:_p_\d+_\d+)?$", "", obj)
    if prefix == obj or len(prefix) < 6:
        return None
    return prefix


def _valid_entity_ts(state: Optional[Dict[str, Any]]) -> Optional[datetime]:
    if state is None:
        return None
    if str(state.get("state", "")).lower() in ("", "unknown", "unavailable"):
        return None
    return _parse_iso_dt(state.get("last_reported") or state.get("last_updated"))


class SensorFusion:
    """Maintain rolling per-room history, curve-based offline simulation, and slope estimation."""

    def __init__(self) -> None:
        self._room_history: Dict[str, Deque[Tuple[datetime, float]]] = {}
        self._room_clean_window: Dict[str, Deque[Tuple[datetime, float]]] = {}
        self._weighted_history: Deque[Tuple[datetime, float]] = deque(maxlen=120)
        self._slope_weighted_history: Deque[Tuple[datetime, float]] = deque(maxlen=120)
        self._room_offsets: Dict[str, float] = {}
        self._pair_offsets: Dict[Tuple[str, str], float] = {}
        self._last_room_temp: Dict[str, float] = {}
        self._sim_room_temp: Dict[str, float] = {}
        self._recovery_streak: Dict[str, int] = {}
        self._reentry_blend: Dict[str, Tuple[datetime, float]] = {}
        self._raw_samples: Dict[str, Deque[float]] = {}
        self._spike_confirm: Dict[str, Tuple[int, float]] = {}
        self._last_temp_changed_at: Dict[str, datetime] = {}
        self._last_observed_raw_temp: Dict[str, float] = {}
        self._last_observed_humidity: Dict[str, float] = {}
        self._last_activity_at: Dict[str, datetime] = {}
        self._active_source: Dict[str, str] = {}

    def clear_room_cache(self, room_id: str) -> None:
        """Clear transient history/offset/despike caches when a room sensor is deleted or rebound."""
        for store in (
            self._room_history,
            self._room_clean_window,
            self._room_offsets,
            self._last_room_temp,
            self._sim_room_temp,
            self._recovery_streak,
            self._reentry_blend,
            self._raw_samples,
            self._spike_confirm,
            self._last_temp_changed_at,
            self._last_observed_raw_temp,
            self._last_observed_humidity,
            self._last_activity_at,
            self._active_source,
        ):
            store.pop(room_id, None)
        for pair_key in [k for k in self._pair_offsets if room_id in k]:
            self._pair_offsets.pop(pair_key, None)

    def get_weighted_sensor_lag_minutes(
        self,
        now: datetime,
        readings: List[RoomReading],
    ) -> float:
        """Return effective-weight averaged minutes since each online primary room temperature last changed."""
        weighted_lag = 0.0
        total_w = 0.0
        for rd in readings:
            if rd.effective_weight <= 0.0 or rd.stale or rd.simulated or rd.open_window:
                continue
            changed_at = self._last_temp_changed_at.get(rd.id)
            if changed_at is None:
                continue
            lag_min = max(0.0, (now - changed_at).total_seconds() / 60.0)
            weighted_lag += lag_min * rd.effective_weight
            total_w += rd.effective_weight
        if total_w <= 0.0:
            return 0.0
        return round(weighted_lag / total_w, 2)

    def seed_weighted_history(self, points: List[Tuple[datetime, float]]) -> None:
        """Preload recent weighted room temperatures so restarts preserve slope continuity."""
        for ts, val in sorted(points, key=lambda p: p[0]):
            self._weighted_history.append((ts, val))
            self._slope_weighted_history.append((ts, val))

    def seed_room_history(self, rows: List[Dict[str, Any]]) -> None:
        """Preload recent clean weighted temps and learned inter-room offsets from SQLite telemetry."""
        weighted_pts: List[Tuple[datetime, float]] = []
        for r in rows:
            dq = r.get("data_quality")
            if dq is not None and dq != "clean":
                continue
            ts = _parse_iso_dt(r.get("ts"))
            wt = _safe_float(r.get("weighted_temp"))
            if ts and wt is not None:
                weighted_pts.append((ts, wt))
            rtemps = r.get("room_temps") or {}
            clean_rtemps: Dict[str, float] = {}
            for rid, v in rtemps.items():
                fv = _safe_float(v)
                if fv is not None:
                    clean_rtemps[rid] = fv
            if not clean_rtemps:
                continue
            valid_vals = list(clean_rtemps.values())
            mean_t = sum(valid_vals) / len(valid_vals)
            for rid, fv in clean_rtemps.items():
                self._last_room_temp[rid] = fv
                if len(valid_vals) >= 2:
                    off = fv - mean_t
                    if rid in self._room_offsets:
                        self._room_offsets[rid] = 0.92 * self._room_offsets[rid] + 0.08 * off
                    else:
                        self._room_offsets[rid] = off
        if weighted_pts:
            # Keep last 1h for slope estimation
            latest_ts = weighted_pts[-1][0]
            cutoff = latest_ts - timedelta(hours=1)
            self.seed_weighted_history([(t, v) for t, v in weighted_pts if t >= cutoff])

    def _detect_open_window(
        self,
        room_id: str,
        temp: float,
        now: datetime,
        params: ResolvedControlProfile,
    ) -> bool:
        buf = self._room_history.setdefault(room_id, deque(maxlen=120))
        buf.append((now, temp))
        cutoff = now - timedelta(minutes=params.open_window_window_min)
        recent = [t for ts, t in buf if ts >= cutoff]
        if len(recent) < 2:
            return False
        peak = max(recent[:-1])
        return (peak - temp) >= params.open_window_drop_c

    def get_primary_cohort_status(
        self,
        now: datetime,
        readings: List[RoomReading],
    ) -> Tuple[int, bool, bool, List[str]]:
        """Return (min_silence_min, all_primary_unavail, all_primary_simulated, primary_temp_entities)."""
        primary = [rd for rd in readings if rd.raw_weight > 0.0]
        if not primary:
            return 0, False, False, []
        entities = [rd.temp_entity for rd in primary if rd.temp_entity]
        all_unavail = all(rd.stale and rd.active_source in ("simulated", "unavailable") for rd in primary)
        all_sim = all(rd.simulated for rd in primary)
        ages: List[float] = []
        for rd in primary:
            if rd.active_source == "backup":
                # Backup sensor is actively providing fresh readings; cohort is not blind
                return 0, False, False, entities
            act_ts = self._last_activity_at.get(rd.id) or self._last_temp_changed_at.get(rd.id)
            if act_ts is not None:
                ages.append(max(0.0, (now - act_ts).total_seconds() / 60.0))
        cohort_silence = int(min(ages)) if len(ages) == len(primary) and ages else 0
        return cohort_silence, all_unavail, all_sim, entities

    def _is_entity_stale(
        self,
        now: datetime,
        state: Optional[Dict[str, Any]],
        extra_states: Tuple[Optional[Dict[str, Any]], ...],
        prefix_latest_ts: Dict[str, datetime],
        entity_id: Optional[str],
        stale_minutes: int,
    ) -> Tuple[bool, Optional[datetime]]:
        if state is None:
            return True, None
        temp_dt = _valid_entity_ts(state)
        stale_sec = stale_minutes * 60
        max_sibling_mask_sec = stale_sec * 2

        if temp_dt is not None:
            temp_age_sec = max(0.0, (now - temp_dt).total_seconds())
            if temp_age_sec <= stale_sec:
                return False, temp_dt
            # Sibling humidity/battery/prefix heartbeats may only bridge a brief steady-state gap
            # and must NEVER indefinitely mask a stuck/dead temperature entity.
            if temp_age_sec <= max_sibling_mask_sec:
                sibling_candidates: List[datetime] = []
                for cand_state in extra_states:
                    cand_dt = _valid_entity_ts(cand_state)
                    if cand_dt is not None:
                        sibling_candidates.append(cand_dt)
                if entity_id:
                    dev_prefix = _extract_device_prefix(entity_id)
                    if dev_prefix and dev_prefix in prefix_latest_ts:
                        sibling_candidates.append(prefix_latest_ts[dev_prefix])
                if sibling_candidates and max(0.0, (now - max(sibling_candidates)).total_seconds()) <= stale_sec:
                    return False, temp_dt
            return True, temp_dt

        ts_candidates: List[datetime] = []
        for cand_state in extra_states:
            cand_dt = _valid_entity_ts(cand_state)
            if cand_dt is not None:
                ts_candidates.append(cand_dt)
        if entity_id:
            dev_prefix = _extract_device_prefix(entity_id)
            if dev_prefix and dev_prefix in prefix_latest_ts:
                ts_candidates.append(prefix_latest_ts[dev_prefix])
        if not ts_candidates:
            return False, None
        latest_upd = max(ts_candidates)
        is_stale = (now - latest_upd).total_seconds() > stale_sec
        return is_stale, latest_upd

    def compute(
        self,
        now: datetime,
        states_map: Dict[str, Dict[str, Any]],
        rooms_cfg: List[RoomSensorConfig],
        schedule_weights: Dict[str, float],
        params: ResolvedControlProfile,
        boiler_burning: bool = False,
        flow_temp: Optional[float] = None,
        outdoor_temp: Optional[float] = None,
        heat_gain: float = 0.042,
        loss_u: float = 0.028,
        dt_seconds: float = 30.0,
        frozen_room_ids: Optional[Set[str]] = None,
    ) -> Tuple[Optional[float], float, List[RoomReading]]:
        """Fuse multi-room sensors with backup failover, pairwise baseline, and bounded RC fallback."""
        readings: List[RoomReading] = []
        valid_candidates: List[Tuple[RoomReading, float]] = []
        raw_items: List[Tuple[RoomSensorConfig, RoomReading, bool, bool, bool]] = []
        frozen_set = frozen_room_ids or set()

        # Pre-index sibling timestamps once per cycle in O(N) instead of O(R*N)
        watched_prefixes: Set[str] = set()
        for r in rooms_cfg:
            if not r.enabled:
                continue
            p1 = _extract_device_prefix(r.temp_entity)
            if p1:
                watched_prefixes.add(p1)
            if r.backup_temp_entity:
                p2 = _extract_device_prefix(r.backup_temp_entity)
                if p2:
                    watched_prefixes.add(p2)
        prefix_latest_ts: Dict[str, datetime] = {}
        if watched_prefixes:
            for eid, sib_state in states_map.items():
                obj_low = eid.split(".", 1)[-1].lower()
                for pref in watched_prefixes:
                    if obj_low.startswith(f"{pref}_"):
                        sib_dt = _valid_entity_ts(sib_state)
                        if sib_dt is not None:
                            prev_dt = prefix_latest_ts.get(pref)
                            if prev_dt is None or sib_dt > prev_dt:
                                prefix_latest_ts[pref] = sib_dt
                        break

        for r in rooms_cfg:
            if not r.enabled:
                continue
            t_state = states_map.get(r.temp_entity)
            h_state = states_map.get(r.humidity_entity) if r.humidity_entity else None
            temp = _safe_float(t_state.get("state")) if t_state else None
            if temp is not None and (temp < 5.0 or temp > 40.0):
                temp = None
            hum = _safe_float(h_state.get("state")) if h_state else None
            b_state = states_map.get(r.battery_entity) if r.battery_entity else None
            battery_pct = _safe_float(b_state.get("state")) if b_state else None
            if battery_pct is None and t_state:
                t_attrs = t_state.get("attributes") or {}
                battery_pct = _safe_float(t_attrs.get("battery") if "battery" in t_attrs else t_attrs.get("battery_level"))
            raw_w = float(schedule_weights.get(r.id, r.default_weight))

            is_frozen = r.id in frozen_set
            primary_stale = temp is None or is_frozen
            latest_upd: Optional[datetime] = None
            if not primary_stale and t_state is not None:
                primary_stale, latest_upd = self._is_entity_stale(
                    now,
                    t_state,
                    (h_state, b_state),
                    prefix_latest_ts,
                    r.temp_entity,
                    params.sensor_stale_minutes,
                )

            # Track humidity / sibling activity only when temp entity itself is not already past stale threshold
            temp_own_dt = _valid_entity_ts(t_state)
            temp_own_fresh = (
                temp_own_dt is None
                or max(0.0, (now - temp_own_dt).total_seconds()) <= params.sensor_stale_minutes * 60
            )
            if not primary_stale and temp_own_fresh:
                if hum is not None:
                    prev_h = self._last_observed_humidity.get(r.id)
                    if prev_h is None or abs(hum - prev_h) >= 0.1:
                        self._last_observed_humidity[r.id] = hum
                        self._last_activity_at[r.id] = now
                if latest_upd is not None:
                    prev_act = self._last_activity_at.get(r.id)
                    if prev_act is None or latest_upd > prev_act:
                        self._last_activity_at[r.id] = latest_upd
            elif not primary_stale and latest_upd is not None:
                prev_act = self._last_activity_at.get(r.id)
                if prev_act is None or latest_upd > prev_act:
                    self._last_activity_at[r.id] = latest_upd

            # Seamless failover to room backup_temp_entity when primary is stale/unavailable/frozen
            active_source: Literal["primary", "backup", "simulated", "unavailable"] = "primary"
            is_stale = primary_stale
            if primary_stale and r.backup_temp_entity:
                bk_state = states_map.get(r.backup_temp_entity)
                bk_temp = _safe_float(bk_state.get("state")) if bk_state else None
                if bk_temp is not None and (bk_temp < 5.0 or bk_temp > 40.0):
                    bk_temp = None
                if bk_temp is not None:
                    bk_stale, bk_upd = self._is_entity_stale(
                        now,
                        bk_state,
                        (),
                        prefix_latest_ts,
                        r.backup_temp_entity,
                        params.sensor_stale_minutes,
                    )
                    if not bk_stale:
                        prev_src = self._active_source.get(r.id, "primary")
                        if prev_src != "backup":
                            anchor_t = self._sim_room_temp.pop(r.id, self._last_room_temp.get(r.id))
                            if anchor_t is not None and abs(bk_temp - anchor_t) >= 0.15:
                                self._reentry_blend[r.id] = (now, anchor_t)
                            self._room_history.pop(r.id, None)
                            self._raw_samples.pop(r.id, None)
                        temp = bk_temp
                        is_stale = False
                        active_source = "backup"
                        if bk_upd is not None:
                            latest_upd = bk_upd
            elif not primary_stale and self._active_source.get(r.id) == "backup":
                # 2-sample debounce before switching back from backup to primary
                streak = self._recovery_streak.get(r.id, 0) + 1
                self._recovery_streak[r.id] = streak
                if streak < 2 and r.backup_temp_entity:
                    bk_state = states_map.get(r.backup_temp_entity)
                    bk_temp = _safe_float(bk_state.get("state")) if bk_state else None
                    if bk_temp is not None and 5.0 <= bk_temp <= 40.0:
                        temp = bk_temp
                        active_source = "backup"
                else:
                    self._recovery_streak.pop(r.id, None)
                    anchor_t = self._last_room_temp.get(r.id)
                    if anchor_t is not None and temp is not None and abs(temp - anchor_t) >= 0.15:
                        self._reentry_blend[r.id] = (now, anchor_t)
                    self._room_history.pop(r.id, None)
                    self._raw_samples.pop(r.id, None)
                    active_source = "primary"

            # 2-sample reconnect debounce + smooth 3-minute re-entry blend (from simulated -> online)
            if active_source == "primary" and r.id in self._sim_room_temp:
                if not is_stale:
                    streak = self._recovery_streak.get(r.id, 0) + 1
                    self._recovery_streak[r.id] = streak
                    if streak < 2:
                        is_stale = True
                    else:
                        sim_val = self._sim_room_temp.pop(r.id)
                        self._recovery_streak.pop(r.id, None)
                        self._room_history.pop(r.id, None)
                        self._raw_samples.pop(r.id, None)
                        self._reentry_blend[r.id] = (now, sim_val)
                else:
                    self._recovery_streak[r.id] = 0
            elif is_stale:
                self._recovery_streak[r.id] = 0

            spike_rej = False
            if not is_stale and temp is not None:
                if r.id in self._reentry_blend:
                    self._spike_confirm.pop(r.id, None)
                    re_ts, sim_start_t = self._reentry_blend[r.id]
                    elapsed = max(0.0, (now - re_ts).total_seconds())
                    if elapsed >= 180.0:
                        self._reentry_blend.pop(r.id, None)
                    else:
                        alpha = elapsed / 180.0
                        temp = round(sim_start_t + (temp - sim_start_t) * alpha, 2)
                else:
                    last_clean = self._last_room_temp.get(r.id)
                    if last_clean is not None and (temp - last_clean) >= params.max_step_jump_c:
                        prev_cnt, prev_val = self._spike_confirm.get(r.id, (0, temp))
                        cnt = prev_cnt + 1 if abs(temp - prev_val) <= 0.4 else 1
                        if cnt < 5:
                            self._spike_confirm[r.id] = (cnt, temp)
                            spike_rej = True
                            temp = last_clean
                        else:
                            self._spike_confirm.pop(r.id, None)
                            self._raw_samples.pop(r.id, None)
                            self._reentry_blend[r.id] = (now, last_clean)
                            temp = last_clean
                    else:
                        self._spike_confirm.pop(r.id, None)
                        # Conditional 3-point median despiker for single-sample glitches
                        sbuf = self._raw_samples.setdefault(r.id, deque(maxlen=3))
                        sbuf.append(temp)
                        if len(sbuf) == 3 and abs(temp - sbuf[-2]) >= 0.4 and abs(temp - sbuf[-3]) >= 0.4:
                            temp = round(sorted(sbuf)[1], 2)

            open_win = False
            if temp is not None and not is_stale and not spike_rej:
                open_win = self._detect_open_window(r.id, temp, now, params)

            if not is_stale:
                self._active_source[r.id] = active_source

            act_ref = self._last_activity_at.get(r.id) or self._last_temp_changed_at.get(r.id) or latest_upd
            age_min = max(0, int((now - act_ref).total_seconds() // 60)) if act_ref is not None else None

            reading = RoomReading(
                id=r.id,
                name=r.name,
                temp_entity=r.temp_entity,
                backup_temp_entity=r.backup_temp_entity,
                humidity_entity=r.humidity_entity,
                temperature=temp if not is_stale else None,
                humidity=hum,
                battery_pct=battery_pct,
                raw_weight=raw_w,
                effective_weight=0.0,
                open_window=open_win,
                stale=is_stale,
                simulated=False,
                spike_rejected=spike_rej,
                active_source="unavailable" if is_stale else active_source,
                frozen=is_frozen and active_source != "backup",
                last_update_age_min=age_min,
            )
            readings.append(reading)
            raw_items.append((r, reading, is_stale, open_win, spike_rej))

        # Isolate weighted primary rooms from 0-weight observation devices (fresh air / purifier / dehumidifier)
        has_weighted_rooms = any(rd.raw_weight > 0.0 for _, rd, _, _, _ in raw_items)
        primary_online_by_id: Dict[str, float] = {}
        all_online_vals: List[float] = []
        for _, rd, stale_flag, open_win, spike_flag in raw_items:
            if not stale_flag and not open_win and not spike_flag and rd.temperature is not None:
                val_f = float(rd.temperature)
                all_online_vals.append(val_f)
                if rd.raw_weight > 0.0 or not has_weighted_rooms:
                    primary_online_by_id[rd.id] = val_f

        primary_online_vals = list(primary_online_by_id.values())
        primary_online_avg = (
            (sum(primary_online_vals) / len(primary_online_vals)) if primary_online_vals else None
        )

        # Learn pairwise temperature offsets strictly among online primary rooms
        if len(primary_online_by_id) >= 2:
            pids = list(primary_online_by_id.keys())
            for i in range(len(pids)):
                for j in range(i + 1, len(pids)):
                    a, b = pids[i], pids[j]
                    diff_ab = primary_online_by_id[a] - primary_online_by_id[b]
                    prev_ab = self._pair_offsets.get((a, b))
                    ema_ab = (0.92 * prev_ab + 0.08 * diff_ab) if prev_ab is not None else diff_ab
                    self._pair_offsets[(a, b)] = ema_ab
                    self._pair_offsets[(b, a)] = -ema_ab

        dt_h = max(0.001, min(0.25, dt_seconds / 3600.0))
        eff_flow = flow_temp if flow_temp is not None else 40.0
        t_out = outdoor_temp if outdoor_temp is not None else 5.0
        b_eff = 1.0 if boiler_burning else 0.15

        for r, rd, is_stale, open_win, spike_rej in raw_items:
            if spike_rej:
                # Isolated upward spike: keep last clean display temp, 0% weight in fusion
                continue
            if not is_stale and rd.temperature is not None:
                val = float(rd.temperature)
                prev_obs = self._last_observed_raw_temp.get(r.id)
                if prev_obs is None or abs(val - prev_obs) >= 0.01:
                    self._last_observed_raw_temp[r.id] = val
                    self._last_temp_changed_at[r.id] = now
                    self._last_activity_at[r.id] = now
                if not open_win:
                    self._last_room_temp[r.id] = val
                self._sim_room_temp.pop(r.id, None)
                if (
                    not open_win
                    and (rd.raw_weight > 0.0 or not has_weighted_rooms)
                    and primary_online_avg is not None
                    and len(primary_online_vals) >= 2
                ):
                    off = val - primary_online_avg
                    if r.id in self._room_offsets:
                        self._room_offsets[r.id] = 0.92 * self._room_offsets[r.id] + 0.08 * off
                    else:
                        self._room_offsets[r.id] = off
                if not open_win and rd.raw_weight > 0:
                    valid_candidates.append((rd, rd.raw_weight))
            else:
                # Bounded curve-based virtual simulation for offline/stale/frozen room sensor.
                # NEVER borrow 0-weight cold/hot observation devices to inflate weighted primary rooms.
                peer_estimates: List[float] = []
                if rd.raw_weight > 0.0 or not has_weighted_rooms:
                    for peer_id, peer_t in primary_online_by_id.items():
                        if peer_id == r.id:
                            continue
                        pair_off = self._pair_offsets.get((r.id, peer_id))
                        if pair_off is not None:
                            peer_estimates.append(peer_t + pair_off)

                fallback_base = 20.0
                if peer_estimates:
                    fallback_base = sum(peer_estimates) / len(peer_estimates)
                elif primary_online_avg is not None and r.id in self._room_offsets:
                    fallback_base = primary_online_avg + self._room_offsets[r.id]
                prev_sim = self._sim_room_temp.get(r.id, self._last_room_temp.get(r.id, fallback_base))
                rc_slope = heat_gain * b_eff * max(0.0, eff_flow - prev_sim) - loss_u * (prev_sim - t_out)
                rc_slope = max(-2.5, min(2.5, rc_slope))
                t_rc = max(12.0, min(28.0, prev_sim + rc_slope * dt_h))

                if peer_estimates:
                    peer_ref = sum(peer_estimates) / len(peer_estimates)
                    t_sim = 0.6 * peer_ref + 0.4 * t_rc
                    conf_w = rd.raw_weight * 0.5
                elif primary_online_avg is not None and (rd.raw_weight > 0.0 or not has_weighted_rooms):
                    if r.id in self._room_offsets:
                        t_sim = 0.6 * (primary_online_avg + self._room_offsets[r.id]) + 0.4 * t_rc
                    else:
                        t_sim = t_rc
                    conf_w = rd.raw_weight * 0.5
                else:
                    # All weighted primary rooms are offline: strictly use RC thermodynamic model
                    t_sim = t_rc
                    conf_w = rd.raw_weight

                # Physical rate clamp: prevent sudden upward phantom jumps (e.g. +0.64°C) on sensor drop
                max_step_up = 0.25 if boiler_burning else 0.05
                max_step_down = 0.25
                t_sim = max(prev_sim - max_step_down, min(prev_sim + max_step_up, t_sim))
                t_sim = max(12.0, min(28.0, t_sim))
                self._sim_room_temp[r.id] = t_sim
                self._active_source[r.id] = "simulated"
                rd.temperature = round(t_sim, 2)
                rd.stale = True
                rd.simulated = True
                rd.active_source = "simulated"
                if conf_w > 0:
                    valid_candidates.append((rd, conf_w))

        if not valid_candidates:
            for rd in readings:
                if rd.temperature is not None and not rd.open_window:
                    valid_candidates.append((rd, max(0.1, rd.raw_weight)))
        if not valid_candidates:
            for rd in readings:
                if rd.temperature is not None:
                    valid_candidates.append((rd, max(0.1, rd.raw_weight)))

        if not valid_candidates:
            return None, 0.0, readings

        total_w = sum(w for _, w in valid_candidates)
        weighted_temp = 0.0
        for rd, w in valid_candidates:
            norm_w = w / total_w
            rd.effective_weight = round(norm_w, 3)
            weighted_temp += (rd.temperature or 0.0) * norm_w

        # Isolated single-sensor relocation / hand-touch derivative damping (slope tracker only)
        online_real = [
            rd for rd, _ in valid_candidates
            if not rd.simulated and not rd.open_window and not rd.spike_rejected and rd.temperature is not None
        ]
        room_deltas: Dict[str, Tuple[float, float]] = {}
        win_cutoff = now - timedelta(minutes=15)
        for rd in online_real:
            assert rd.temperature is not None
            buf = self._room_clean_window.setdefault(rd.id, deque(maxlen=60))
            buf.append((now, float(rd.temperature)))
            while buf and buf[0][0] < win_cutoff:
                buf.popleft()
            if len(buf) >= 2 and (now - buf[0][0]).total_seconds() >= 90.0:
                anchor = buf[0][1]
                room_deltas[rd.id] = (anchor, float(rd.temperature) - anchor)

        slope_temp_overrides: Dict[str, float] = {}
        if len(room_deltas) >= 2:
            for rid, (anchor, delta_i) in room_deltas.items():
                peers = [d for pid, (_, d) in room_deltas.items() if pid != rid]
                if not peers:
                    continue
                peer_med = float(statistics.median(peers))
                if abs(peer_med) <= 0.10 and abs(delta_i - peer_med) >= 0.35:
                    clamped_delta = peer_med + max(-0.15, min(0.15, delta_i - peer_med))
                    slope_temp_overrides[rid] = anchor + clamped_delta

        slope_weighted_temp = 0.0
        for rd, w in valid_candidates:
            norm_w = w / total_w
            t_val = slope_temp_overrides.get(rd.id, rd.temperature or 0.0)
            slope_weighted_temp += t_val * norm_w

        weighted_temp = round(weighted_temp, 3)
        self._weighted_history.append((now, weighted_temp))
        self._slope_weighted_history.append((now, round(slope_weighted_temp, 3)))
        slope_c_per_h = self._estimate_slope(now)
        return round(weighted_temp, 2), round(slope_c_per_h, 3), readings

    def _estimate_slope(self, now: datetime) -> float:
        cutoff = now - timedelta(minutes=25)
        history = self._slope_weighted_history if self._slope_weighted_history else self._weighted_history
        pts = [(ts, val) for ts, val in history if ts >= cutoff]
        if len(pts) < 3:
            return 0.0
        t0 = pts[0][0]
        xs = np.array([(ts - t0).total_seconds() / 3600.0 for ts, _ in pts], dtype=float)
        ys = np.array([val for _, val in pts], dtype=float)
        span = float(xs[-1] - xs[0])
        if span < 0.03:
            return 0.0
        slope, _ = np.polyfit(xs, ys, 1)
        return float(max(-6.0, min(6.0, slope)))
