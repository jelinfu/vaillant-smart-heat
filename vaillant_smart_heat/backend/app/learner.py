"""Self-Learning 3.0: structured-state RC identification & bounded curve calibration.

Strictly refuses to mutate deadbands or Kp/Kd so learning can never induce short-cycling.
Zero Chinese string matching on guard_reason.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .clock import Clock, SystemClock
from .database import Database
from .models import HeatingSystemProfile, LearningSnapshot
from .numerics import safe_float


def _parse_utc_ts(raw: Any) -> Optional[datetime]:
    """Parse an ISO timestamp string into a timezone-aware UTC datetime."""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class SelfLearningEngine:
    """Identifies 1R1C house parameters and proposes approval-based curve & warmup calibration."""

    def __init__(self, db: Database, clock: Optional[Clock] = None) -> None:
        self.db = db
        self.clock: Clock = clock or SystemClock()

    @staticmethod
    def _extract_tunable_dict(profile: HeatingSystemProfile) -> Dict[str, float]:
        return {
            "curve_slope": round(profile.curve_slope, 3),
            "curve_intercept": round(profile.curve_intercept, 2),
            "estimated_warmup_rate_c_per_h": round(profile.estimated_warmup_rate_c_per_h, 2),
        }

    @staticmethod
    def _estimate_thermal_rc(rows: List[Dict[str, Any]]) -> Tuple[float, float]:
        xs: List[List[float]] = []
        ys: List[float] = []
        for i in range(1, len(rows)):
            prev = rows[i - 1]
            curr = rows[i]
            t_in_prev = safe_float(prev.get("weighted_temp"))
            t_in_curr = safe_float(curr.get("weighted_temp"))
            t_out = safe_float(curr.get("outdoor_temp"))
            flow = safe_float(curr.get("flow_temp"))
            if flow is None:
                flow = safe_float(curr.get("recommended_output"))
            if None in (t_in_prev, t_in_curr, t_out, flow):
                continue
            prev_dt = _parse_utc_ts(prev.get("ts"))
            curr_dt = _parse_utc_ts(curr.get("ts"))
            if prev_dt is None or curr_dt is None:
                continue
            dt_h = (curr_dt - prev_dt).total_seconds() / 3600.0
            if dt_h <= 0.01 or dt_h > 0.5:
                continue
            assert t_in_prev is not None and t_in_curr is not None and t_out is not None and flow is not None
            dtemp_dt = (t_in_curr - t_in_prev) / dt_h
            if abs(dtemp_dt) > 3.0 or abs(t_in_curr - t_in_prev) > 1.2:
                continue
            burning = 1.0 if curr.get("boiler_burning") else 0.15
            drive = burning * max(0.0, flow - t_in_curr)
            loss_term = -(t_in_curr - t_out)
            xs.append([drive, loss_term, 1.0])
            ys.append(dtemp_dt)

        if len(xs) < 12:
            return 0.042, 0.028

        x_mat = np.array(xs, dtype=float)
        y_vec = np.array(ys, dtype=float)
        lam = 1e-2
        w = np.linalg.solve(x_mat.T @ x_mat + lam * np.eye(3), x_mat.T @ y_vec)
        residuals = np.abs(y_vec - x_mat @ w)
        inliers = residuals <= 1.5
        if 12 <= int(np.sum(inliers)) < len(ys):
            x_in = x_mat[inliers]
            y_in = y_vec[inliers]
            w = np.linalg.solve(x_in.T @ x_in + lam * np.eye(3), x_in.T @ y_in)

        return round(float(max(0.005, min(0.25, w[0]))), 4), round(float(max(0.005, min(0.20, w[1]))), 4)

    @staticmethod
    def _extract_steady_metrics(
        rows: List[Dict[str, Any]],
    ) -> Tuple[List[float], List[float], int, float, List[Tuple[float, float]]]:
        errors: List[float] = []
        overshoots: List[float] = []
        ignitions = 0
        regime_points: List[Tuple[float, float]] = []
        prev_burn: Optional[bool] = None
        prev_target: Optional[float] = None
        ramp_peak_target: Optional[float] = None
        cooldown_until: Optional[datetime] = None
        span_hours = 1.0

        for r in rows:
            wt = safe_float(r.get("weighted_temp"))
            tg = safe_float(r.get("target_temp"))
            out_t = safe_float(r.get("outdoor_temp"))
            t_state = str(r.get("thermal_state") or "active_burn")
            s_phase = str(r.get("schedule_phase") or "steady")
            o_mode = str(r.get("occupancy_mode") or r.get("commute_state") or "disabled")

            row_ts = _parse_utc_ts(r.get("ts"))

            if prev_target is not None and tg is not None:
                if tg >= prev_target + 0.15:
                    cooldown_until = None
                    ramp_peak_target = tg
                elif tg >= prev_target + 0.05:
                    ramp_peak_target = tg
                elif tg <= prev_target - 0.15 and row_ts is not None:
                    cooldown_until = row_ts + timedelta(minutes=120)
                    ramp_peak_target = max(ramp_peak_target, prev_target) if ramp_peak_target is not None else prev_target
                elif tg < prev_target - 0.005:
                    if ramp_peak_target is None:
                        ramp_peak_target = prev_target
                    if (ramp_peak_target - tg) >= 0.15 and row_ts is not None:
                        cooldown_until = row_ts + timedelta(minutes=120)

            in_step_cooldown = False
            if cooldown_until is not None and row_ts is not None:
                if row_ts > cooldown_until or (wt is not None and tg is not None and wt <= tg + 0.15):
                    cooldown_until = None
                    ramp_peak_target = tg
                else:
                    in_step_cooldown = True

            # Strictly structured enum filtering — zero text matching on guard_reason
            is_excluded = (
                t_state in ("dhw_recover", "open_loop_failsafe", "preheat_boost")
                or s_phase in ("early_coast", "ramp_down", "preheat")
                or o_mode in ("away_eco", "eco_active", "arrival_boost", "commute_preheat")
                or in_step_cooldown
                or (prev_target is not None and tg is not None and tg < prev_target - 0.01)
            )
            if wt is not None and tg is not None and not is_excluded:
                diff = wt - tg
                errors.append(diff)
                overshoots.append(max(0.0, diff))
                if out_t is not None and not r.get("dhw_active"):
                    regime_points.append((out_t, diff))

            if tg is not None:
                prev_target = tg
            b = bool(r.get("boiler_burning"))
            if prev_burn is False and b is True:
                ignitions += 1
            prev_burn = b

        if len(rows) >= 2:
            t0 = _parse_utc_ts(rows[0].get("ts"))
            t1 = _parse_utc_ts(rows[-1].get("ts"))
            if t0 is not None and t1 is not None:
                span_hours = max(1.0, (t1 - t0).total_seconds() / 3600.0)
            else:
                span_hours = max(1.0, len(rows) / 12.0)

        return errors, overshoots, ignitions, span_hours, regime_points

    @staticmethod
    def _analyze_outdoor_regime_bias(
        regime_points: List[Tuple[float, float]],
    ) -> Tuple[bool, float, float]:
        if len(regime_points) < 48:
            return False, 0.0, 0.0
        cold_8 = [pt for pt in regime_points if pt[0] < 8.0]
        mild_8 = [pt for pt in regime_points if pt[0] >= 8.0]
        if len(cold_8) >= 18 and len(mild_8) >= 18:
            cold_pts, mild_pts = cold_8, mild_8
        else:
            med_out = float(np.median([p[0] for p in regime_points]))
            cold_pts = [pt for pt in regime_points if pt[0] < med_out]
            mild_pts = [pt for pt in regime_points if pt[0] >= med_out]
        if len(cold_pts) < 18 or len(mild_pts) < 18:
            return False, 0.0, 0.0

        span_out = float(np.mean([p[0] for p in mild_pts])) - float(np.mean([p[0] for p in cold_pts]))
        if span_out < 4.0:
            return False, 0.0, round(span_out, 2)
        slope_diff = float(np.mean([p[1] for p in cold_pts])) - float(np.mean([p[1] for p in mild_pts]))
        return abs(slope_diff) >= 0.25, round(slope_diff, 3), round(span_out, 2)

    def _filter_clean_window(
        self,
        all_rows: List[Dict[str, Any]],
        since_ts: Optional[str],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
        rows = [r for r in all_rows if (r.get("data_quality") or "clean") == "clean"]
        used_post = False
        since_dt = _parse_utc_ts(since_ts) if since_ts else None
        if since_dt is not None:
            def _is_after_since(row: Dict[str, Any]) -> bool:
                rt = _parse_utc_ts(row.get("ts"))
                return rt is not None and rt >= since_dt

            post_rows = [r for r in rows if _is_after_since(r)]
            if len(post_rows) >= 12:
                pt0 = _parse_utc_ts(post_rows[0].get("ts"))
                pt1 = _parse_utc_ts(post_rows[-1].get("ts"))
                if pt0 is not None and pt1 is not None:
                    post_span_h = (pt1 - pt0).total_seconds() / 3600.0
                else:
                    post_span_h = len(post_rows) / 12.0
                if post_span_h >= 6.0:
                    rows = post_rows
                    all_rows = [r for r in all_rows if _is_after_since(r)]
                    used_post = True
        return rows, all_rows, used_post

    def run_review(
        self,
        profile: HeatingSystemProfile,
        hours: int = 24,
        apply_changes: bool = False,
        since_ts: Optional[str] = None,
    ) -> Tuple[LearningSnapshot, HeatingSystemProfile]:
        all_rows = self.db.query_telemetry(hours=hours)
        rows, all_rows, used_post = self._filter_clean_window(all_rows, since_ts)
        excluded_count = max(0, len(all_rows) - len(rows))
        old_dict = self._extract_tunable_dict(profile)

        errors, overshoots, ignitions, span_hours, regime_24 = self._extract_steady_metrics(rows)
        multi_all = self.db.query_telemetry(hours=max(hours, 168))
        multi_rows, _, _ = self._filter_clean_window(multi_all, since_ts)
        _, _, _, _, regime_multi = self._extract_steady_metrics(multi_rows)
        regime_pts = regime_multi if len(regime_multi) >= len(regime_24) else regime_24
        can_tune_slope, slope_diff, out_span = self._analyze_outdoor_regime_bias(regime_pts)

        rmse = float(np.sqrt(np.mean(np.square(errors)))) if errors else 0.0
        mean_bias = float(np.mean(errors)) if errors else 0.0
        max_overshoot = float(max(overshoots)) if overshoots else 0.0
        cycles_per_hour = round(ignitions / span_hours, 2)
        heat_gain, loss_u = self._estimate_thermal_rc(rows)

        comfort_score = max(0.0, min(100.0, round(100.0 - rmse * 45.0 - max_overshoot * 18.0, 1)))
        efficiency_score = max(0.0, min(100.0, round(100.0 - cycles_per_hour * 12.0 - max_overshoot * 15.0, 1)))

        new_profile = profile.model_copy(deep=True)
        notes: List[str] = []
        win_label = f"上次调参后的 {span_hours:.1f} 小时" if used_post else f"过去 {span_hours:.1f} 小时"

        if len(errors) < 12:
            notes.append("有效稳态温度记录不足 1 小时，本次仅作体检，曲线参数保持不变。")
        else:
            if mean_bias < -0.25:
                delta_int = min(1.2, max(0.3, abs(mean_bias) * 1.5))
                new_profile.curve_intercept = min(46.0, round(profile.curve_intercept + delta_int, 2))
                if can_tune_slope and slope_diff <= -0.25:
                    new_profile.curve_slope = min(3.5, round(profile.curve_slope * 1.04, 3))
                    notes.append(
                        f"{win_label}室温平均偏低 {abs(mean_bias):.2f}°C 且跨温区（{out_span:.1f}°C）显示天冷更明显，"
                        f"建议上调曲线截距 +{delta_int:.2f}°C 并微增斜率。"
                    )
                else:
                    notes.append(
                        f"{win_label}室温平均偏低 {abs(mean_bias):.2f}°C，建议仅平移曲线截距 +{delta_int:.2f}°C"
                        f"（保持斜率 {profile.curve_slope:.3f} 不变）。"
                    )
            elif mean_bias > 0.30:
                delta_int = min(1.2, max(0.3, mean_bias * 1.5))
                new_profile.curve_intercept = max(18.0, round(profile.curve_intercept - delta_int, 2))
                if can_tune_slope and slope_diff >= 0.25:
                    new_profile.curve_slope = max(0.3, round(profile.curve_slope * 0.96, 3))
                    notes.append(
                        f"{win_label}室温平均偏高 +{mean_bias:.2f}°C 且跨温区（{out_span:.1f}°C）显示天冷偏热更明显，"
                        f"建议下调曲线截距 -{delta_int:.2f}°C 并微降斜率。"
                    )
                else:
                    notes.append(
                        f"{win_label}室温平均偏高 +{mean_bias:.2f}°C，建议仅平移曲线截距 -{delta_int:.2f}°C"
                        f"（保持斜率 {profile.curve_slope:.3f} 不变）。"
                    )
            elif can_tune_slope and abs(slope_diff) >= 0.28:
                if slope_diff <= -0.28:
                    new_profile.curve_slope = min(3.5, round(profile.curve_slope * 1.04, 3))
                    notes.append(
                        f"多日跨温区对比（室外温差 {out_span:.1f}°C）显示天冷偏低 {abs(slope_diff):.2f}°C，"
                        f"建议微调斜率至 {new_profile.curve_slope:.3f}。"
                    )
                else:
                    new_profile.curve_slope = max(0.3, round(profile.curve_slope * 0.96, 3))
                    notes.append(
                        f"多日跨温区对比（室外温差 {out_span:.1f}°C）显示天冷偏高 +{slope_diff:.2f}°C，"
                        f"建议微降斜率至 {new_profile.curve_slope:.3f}。"
                    )

            # Calibrate positive warm-up rate for Optimal Start
            warmup_rates = [
                sl
                for r in rows
                if r.get("boiler_burning")
                and (sl := safe_float(r.get("indoor_slope_c_per_h"))) is not None
                and 0.15 < sl <= 3.0
            ]
            if len(warmup_rates) >= 6:
                obs_rate = float(np.median(warmup_rates))
                blended = max(0.3, min(3.0, round(0.8 * profile.estimated_warmup_rate_c_per_h + 0.2 * obs_rate, 2)))
                if abs(blended - profile.estimated_warmup_rate_c_per_h) >= 0.05:
                    new_profile.estimated_warmup_rate_c_per_h = blended
                    notes.append(f"按实测升温斜率，校准「预热升温速率」为 {blended:.2f}°C/h。")

            # Diagnostic-only alert for high cycling (NEVER auto-widen deadband or soften Kp)
            if cycles_per_hour > 3.8:
                if profile.boiler_type == "standard_radiator":
                    notes.append(
                        f"诊断提示：点火频次达 {cycles_per_hour:.2f} 次/h 偏高；建议核查壁挂炉诊断菜单 d.02（推荐 35–38 min）"
                        "及远端暖气片 TRV 是否全开，自学习已锁定死区与增益防止恶化。"
                    )
                else:
                    notes.append(
                        f"诊断提示：点火频次达 {cycles_per_hour:.2f} 次/h 偏高；建议检查水路循环或适当下调补偿曲线基准。"
                    )

            if not notes:
                notes.append(
                    f"{win_label}控温平稳（RMSE {rmse:.2f}°C，最大过冲 {max_overshoot:.2f}°C），当前画像与曲线无需调整。"
                )

        if excluded_count > 0:
            notes.append(f"（已依据结构化状态剔除 {excluded_count} 条洗浴/开窗/异常采样）")

        new_dict = self._extract_tunable_dict(new_profile)
        has_diff = any(old_dict.get(k) != new_dict.get(k) for k in new_dict)
        status = "no_change" if not has_diff else ("applied" if apply_changes else "pending")

        snap = LearningSnapshot(
            ts=self.clock.now_utc().isoformat(),
            rmse=round(rmse, 3),
            max_overshoot=round(max_overshoot, 3),
            cycles_per_hour=cycles_per_hour,
            comfort_score=comfort_score,
            efficiency_score=efficiency_score,
            estimated_loss_u=loss_u,
            estimated_heat_gain=heat_gain,
            old_params=old_dict,
            new_params=new_dict,
            summary=" ".join(notes),
            applied=bool(apply_changes and has_diff),
            status=status,  # type: ignore[arg-type]
        )

        latest_list = self.db.query_learning_history(limit=1)
        prev = latest_list[0] if latest_list else None
        is_dup = (
            prev is not None
            and prev.id is not None
            and prev.status == status
            and status in ("pending", "no_change")
            and prev.old_params == old_dict
            and prev.new_params == new_dict
        )
        if is_dup:
            assert prev is not None and prev.id is not None
            self.db.update_learning_snapshot(prev.id, snap)
            snap.id = prev.id
        else:
            snap.id = self.db.insert_learning_snapshot(snap)

        return snap, (new_profile if (apply_changes and has_diff) else profile)

    @staticmethod
    def apply_param_dict(
        profile: HeatingSystemProfile,
        values: Dict[str, float],
    ) -> HeatingSystemProfile:
        """Apply ONLY approved curve/warmup fields with safe bounds; ignore deadband/Kp/Kd keys."""
        bounds = {
            "curve_slope": (0.2, 4.0),
            "curve_intercept": (15.0, 48.0),
            "estimated_warmup_rate_c_per_h": (0.3, 4.0),
        }
        updated = profile.model_copy(deep=True)
        for key, (lo, hi) in bounds.items():
            if key in values:
                parsed = safe_float(values[key])
                if parsed is not None:
                    setattr(updated, key, max(lo, min(hi, parsed)))
        return updated
