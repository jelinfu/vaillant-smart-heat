"""Self-learning historical thermal model identification & bounded parameter tuning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .database import Database
from .models import ControllerParams, LearningSnapshot


class SelfLearningEngine:
    """Fits a 1st-order RC thermal model from historical telemetry and nudges controller params."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _extract_tunable_dict(params: ControllerParams) -> Dict[str, float]:
        return {
            "curve_slope": round(params.curve_slope, 3),
            "curve_intercept": round(params.curve_intercept, 3),
            "kd": round(params.kd, 3),
            "kp": round(params.kp, 3),
            "hysteresis_c": round(params.hysteresis_c, 3),
            "estimated_warmup_rate_c_per_h": round(params.estimated_warmup_rate_c_per_h, 2),
            "ki": round(params.ki, 2),
            "max_flow_temp": round(params.max_flow_temp, 1),
        }

    @staticmethod
    def _estimate_thermal_rc(rows: List[Dict[str, Any]]) -> Tuple[float, float]:
        """Identify (heat_gain_coeff, heat_loss_u) via ridge-regularized least squares."""
        xs: List[List[float]] = []
        ys: List[float] = []

        for i in range(1, len(rows)):
            prev = rows[i - 1]
            curr = rows[i]
            t_in_prev = prev.get("weighted_temp")
            t_in_curr = curr.get("weighted_temp")
            t_out = curr.get("outdoor_temp")
            flow = curr.get("flow_temp") or curr.get("recommended_output")
            if None in (t_in_prev, t_in_curr, t_out, flow):
                continue
            try:
                dt_h = (
                    datetime.fromisoformat(curr["ts"]) - datetime.fromisoformat(prev["ts"])
                ).total_seconds() / 3600.0
            except ValueError:
                continue
            if dt_h <= 0.01 or dt_h > 0.5:
                continue

            dtemp_dt = (float(t_in_curr) - float(t_in_prev)) / dt_h
            if abs(dtemp_dt) > 3.0 or abs(float(t_in_curr) - float(t_in_prev)) > 1.2:
                continue
            burning = 1.0 if curr.get("boiler_burning") else 0.15
            drive = burning * max(0.0, float(flow) - float(t_in_curr))
            loss_term = -(float(t_in_curr) - float(t_out))
            xs.append([drive, loss_term, 1.0])
            ys.append(dtemp_dt)

        if len(xs) < 12:
            return 0.042, 0.028

        x_mat = np.array(xs, dtype=float)
        y_vec = np.array(ys, dtype=float)
        # Ridge regularization (X^T X + lambda I) w = X^T y
        lam = 1e-2
        xtx = x_mat.T @ x_mat + lam * np.eye(3)
        w = np.linalg.solve(xtx, x_mat.T @ y_vec)

        # Second-pass robust outlier trimming on residuals
        residuals = np.abs(y_vec - x_mat @ w)
        inliers = residuals <= 1.5
        if int(np.sum(inliers)) >= 12 and int(np.sum(inliers)) < len(ys):
            x_in = x_mat[inliers]
            y_in = y_vec[inliers]
            w = np.linalg.solve(x_in.T @ x_in + lam * np.eye(3), x_in.T @ y_in)

        heat_gain = float(max(0.005, min(0.25, w[0])))
        loss_u = float(max(0.005, min(0.20, w[1])))
        return round(heat_gain, 4), round(loss_u, 4)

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
            wt = r.get("weighted_temp")
            tg = r.get("target_temp")
            out_t = r.get("outdoor_temp")
            guard_txt = str(r.get("guard_reason") or "")
            row_ts: Optional[datetime] = None
            raw_ts = r.get("ts")
            if raw_ts:
                try:
                    row_ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                    if row_ts.tzinfo is None:
                        row_ts = row_ts.replace(tzinfo=timezone.utc)
                except ValueError:
                    row_ts = None

            if prev_target is not None and tg is not None:
                tg_val = float(tg)
                if tg_val >= prev_target + 0.15:
                    cooldown_until = None
                    ramp_peak_target = tg_val
                elif tg_val >= prev_target + 0.05:
                    ramp_peak_target = tg_val
                elif tg_val <= prev_target - 0.15 and row_ts is not None:
                    cooldown_until = row_ts + timedelta(minutes=120)
                    ramp_peak_target = (
                        max(ramp_peak_target, prev_target)
                        if ramp_peak_target is not None
                        else prev_target
                    )
                elif tg_val < prev_target - 0.005:
                    if ramp_peak_target is None:
                        ramp_peak_target = prev_target
                    if (ramp_peak_target - tg_val) >= 0.15 and row_ts is not None:
                        cooldown_until = row_ts + timedelta(minutes=120)

            in_step_cooldown = False
            if cooldown_until is not None and row_ts is not None:
                if row_ts > cooldown_until or (
                    wt is not None and tg is not None and float(wt) <= float(tg) + 0.15
                ):
                    cooldown_until = None
                    ramp_peak_target = float(tg) if tg is not None else None
                else:
                    in_step_cooldown = True

            is_eco_away = str(r.get("commute_state") or "") == "eco_active"
            is_cooldown_coast = (
                "滑行降温" in guard_txt
                or in_step_cooldown
                or is_eco_away
                or (prev_target is not None and tg is not None and float(tg) < prev_target - 0.01)
            )
            if wt is not None and tg is not None and not is_cooldown_coast:
                diff = float(wt) - float(tg)
                errors.append(diff)
                overshoots.append(max(0.0, diff))
                if out_t is not None and not r.get("dhw_active"):
                    regime_points.append((float(out_t), diff))
            if tg is not None:
                prev_target = float(tg)
            b = bool(r.get("boiler_burning"))
            if prev_burn is False and b is True:
                ignitions += 1
            prev_burn = b

        if len(rows) >= 2:
            try:
                t0 = datetime.fromisoformat(rows[0]["ts"])
                t1 = datetime.fromisoformat(rows[-1]["ts"])
                span_hours = max(1.0, (t1 - t0).total_seconds() / 3600.0)
            except ValueError:
                span_hours = max(1.0, len(rows) / 12.0)

        return errors, overshoots, ignitions, span_hours, regime_points

    @staticmethod
    def _analyze_outdoor_regime_bias(
        regime_points: List[Tuple[float, float]],
    ) -> Tuple[bool, float, float]:
        """Determine whether outdoor span (>=4°C) justifies decoupled curve_slope tuning."""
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

        mean_cold_out = float(np.mean([p[0] for p in cold_pts]))
        mean_mild_out = float(np.mean([p[0] for p in mild_pts]))
        span_out = mean_mild_out - mean_cold_out
        if span_out < 4.0:
            return False, 0.0, round(span_out, 2)

        mean_err_cold = float(np.mean([p[1] for p in cold_pts]))
        mean_err_mild = float(np.mean([p[1] for p in mild_pts]))
        slope_diff = mean_err_cold - mean_err_mild
        return abs(slope_diff) >= 0.25, round(slope_diff, 3), round(span_out, 2)

    def _filter_clean_window(
        self,
        all_rows: List[Dict[str, Any]],
        since_ts: Optional[str],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
        rows = [r for r in all_rows if (r.get("data_quality") or "clean") == "clean"]
        used_post_change_window = False
        if since_ts:
            post_rows = [r for r in rows if str(r.get("ts") or "") >= since_ts]
            if len(post_rows) >= 12:
                try:
                    pt0 = datetime.fromisoformat(post_rows[0]["ts"])
                    pt1 = datetime.fromisoformat(post_rows[-1]["ts"])
                    post_span_h = (pt1 - pt0).total_seconds() / 3600.0
                except ValueError:
                    post_span_h = len(post_rows) / 12.0
                if post_span_h >= 6.0:
                    rows = post_rows
                    all_rows = [r for r in all_rows if str(r.get("ts") or "") >= since_ts]
                    used_post_change_window = True
        return rows, all_rows, used_post_change_window

    def run_review(
        self,
        params: ControllerParams,
        hours: int = 24,
        apply_changes: bool = True,
        since_ts: Optional[str] = None,
    ) -> Tuple[LearningSnapshot, ControllerParams]:
        """Evaluate historical comfort & efficiency and propose bounded iterative updates."""
        all_rows = self.db.query_telemetry(hours=hours)
        rows, all_rows, used_post_change_window = self._filter_clean_window(all_rows, since_ts)
        excluded_count = max(0, len(all_rows) - len(rows))
        old_dict = self._extract_tunable_dict(params)

        errors, overshoots, ignitions, span_hours, regime_points_24 = self._extract_steady_metrics(rows)
        multi_all = self.db.query_telemetry(hours=max(hours, 168))
        multi_rows, _, _ = self._filter_clean_window(multi_all, since_ts)
        _, _, _, _, regime_points_multi = self._extract_steady_metrics(multi_rows)
        regime_points = regime_points_multi if len(regime_points_multi) >= len(regime_points_24) else regime_points_24
        can_tune_slope, slope_diff, out_span = self._analyze_outdoor_regime_bias(regime_points)

        rmse = float(np.sqrt(np.mean(np.square(errors)))) if errors else 0.0
        mean_bias = float(np.mean(errors)) if errors else 0.0
        max_overshoot = float(max(overshoots)) if overshoots else 0.0
        cycles_per_hour = round(ignitions / span_hours, 2)

        heat_gain, loss_u = self._estimate_thermal_rc(rows)

        comfort_score = max(0.0, min(100.0, round(100.0 - rmse * 45.0 - max_overshoot * 18.0, 1)))
        efficiency_score = max(0.0, min(100.0, round(100.0 - cycles_per_hour * 12.0 - max_overshoot * 15.0, 1)))

        new_params = params.model_copy()
        notes: List[str] = []
        window_label = f"上次调参后的 {span_hours:.1f} 小时" if used_post_change_window else f"过去 {span_hours:.1f} 小时"

        if len(errors) < 12:
            notes.append("有效温度记录还不够多（不足 1 小时），本次先做体检，参数保持不变。")
        else:
            # 1. Steady-state bias -> adjust curve_intercept; decouple curve_slope unless outdoor regimes diverge
            if mean_bias < -0.25:
                delta_int = min(1.2, max(0.3, abs(mean_bias) * 1.5))
                new_params.curve_intercept = min(42.5, round(params.curve_intercept + delta_int, 2))
                if can_tune_slope and slope_diff <= -0.25:
                    new_params.curve_slope = min(3.5, round(params.curve_slope * 1.04, 3))
                    notes.append(
                        f"{window_label}室温平均比目标低 {abs(mean_bias):.2f}°C，"
                        f"且跨温区样本（温差 {out_span:.1f}°C）显示天冷时偏低更明显，"
                        f"建议将基础起步水温调高 {delta_int:.2f}°C 并同步加大天冷补温斜率。"
                    )
                else:
                    notes.append(
                        f"{window_label}室温平均比目标低 {abs(mean_bias):.2f}°C，"
                        f"仅平移基础起步水温 +{delta_int:.2f}°C（保持天冷斜率 {params.curve_slope:.3f} 不变以避免窄温区误改斜率）。"
                    )
            elif mean_bias > 0.30:
                delta_int = min(1.2, max(0.3, mean_bias * 1.5))
                new_params.curve_intercept = max(14.0, round(params.curve_intercept - delta_int, 2))
                if can_tune_slope and slope_diff >= 0.25:
                    new_params.curve_slope = max(0.3, round(params.curve_slope * 0.96, 3))
                    notes.append(
                        f"{window_label}室温平均比目标高 +{mean_bias:.2f}°C，"
                        f"且跨温区样本（温差 {out_span:.1f}°C）显示天冷时偏热更明显，"
                        f"建议将基础起步水温调低 {delta_int:.2f}°C 并同步调温和天冷补温斜率。"
                    )
                else:
                    notes.append(
                        f"{window_label}室温平均比目标高 +{mean_bias:.2f}°C，"
                        f"仅平移基础起步水温 -{delta_int:.2f}°C（保持天冷斜率 {params.curve_slope:.3f} 不变）。"
                    )
            elif can_tune_slope and abs(slope_diff) >= 0.28:
                if slope_diff <= -0.28:
                    new_params.curve_slope = min(3.5, round(params.curve_slope * 1.04, 3))
                    notes.append(
                        f"多日跨温区对比（室外温差 {out_span:.1f}°C）显示天冷时比温和天低 {abs(slope_diff):.2f}°C，"
                        f"建议微调天冷补温斜率至 {new_params.curve_slope:.3f}（基准截距保持 {params.curve_intercept:.1f}°C 不变）。"
                    )
                else:
                    new_params.curve_slope = max(0.3, round(params.curve_slope * 0.96, 3))
                    notes.append(
                        f"多日跨温区对比（室外温差 {out_span:.1f}°C）显示天冷时比温和天偏高 +{slope_diff:.2f}°C，"
                        f"建议微降天冷补温斜率至 {new_params.curve_slope:.3f}（基准截距保持 {params.curve_intercept:.1f}°C 不变）。"
                    )

            # 2. Overshoot suppression -> adjust Kd damping
            if max_overshoot > 0.45:
                new_params.kd = min(15.0, round(params.kd * 1.05 + 0.1, 2))
                notes.append(
                    f"期间出现过比目标高出 {max_overshoot:.2f}°C 的冲高情况，"
                    "建议加强「提前收火刹车」力度，减少暖气余热冲过头。"
                )
            elif rmse < 0.22 and max_overshoot < 0.20 and mean_bias < -0.1:
                new_params.kd = max(0.5, round(params.kd * 0.96, 2))
                notes.append("控温很稳且几乎没有冲过头，建议稍微放松一点收火刹车力度，让升温更干脆。")

            # 3. Frequent short-cycling -> soften Kp and widen hysteresis slightly (radiator healthy <= 3.8/h)
            if cycles_per_hour > 3.8:
                new_params.kp = max(1.0, round(params.kp * 0.95, 2))
                new_params.hysteresis_c = min(0.8, round(params.hysteresis_c + 0.05, 2))
                notes.append(
                    f"锅炉每小时点火 {cycles_per_hour:.2f} 次略频繁，"
                    f"建议把调节力度调柔和一点，并把保温死区放宽到 ±{new_params.hysteresis_c}°C。"
                )

            # 4. Calibrate observed positive indoor warm-up rate for Optimal Start pre-heating
            warmup_rates = [
                float(r["indoor_slope_c_per_h"])
                for r in rows
                if r.get("boiler_burning")
                and r.get("indoor_slope_c_per_h") is not None
                and 0.15 < float(r["indoor_slope_c_per_h"]) <= 3.0
            ]
            if len(warmup_rates) >= 6:
                obs_rate = float(np.median(warmup_rates))
                blended_rate = max(0.3, min(3.0, round(0.8 * params.estimated_warmup_rate_c_per_h + 0.2 * obs_rate, 2)))
                if abs(blended_rate - params.estimated_warmup_rate_c_per_h) >= 0.05:
                    new_params.estimated_warmup_rate_c_per_h = blended_rate
                    notes.append(f"按实际升温速度，把「晨间预热速度估算」校准为 {blended_rate:.2f}°C/h（决定早上提前多久开始预热）。")

            if not notes:
                notes.append(
                    f"{window_label}控温很稳（平均误差仅 {rmse:.2f}°C，最高仅冲高 {max_overshoot:.2f}°C），当前参数已经很合适，无需调整。"
                )

        if excluded_count > 0:
            notes.append(f"（已自动剔除 {excluded_count} 条开窗/突变/离线采样，确保复盘不受干扰）")

        new_dict = self._extract_tunable_dict(new_params)
        has_diff = any(old_dict.get(k) != new_dict.get(k) for k in new_dict)
        if not has_diff:
            status = "no_change"
        elif apply_changes:
            status = "applied"
        else:
            status = "pending"
        snap = LearningSnapshot(
            ts=datetime.now(timezone.utc).isoformat(),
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
            applied=bool(apply_changes),
            status=status,  # type: ignore[arg-type]
        )
        latest_list = self.db.query_learning_history(limit=1)
        prev = latest_list[0] if latest_list else None
        is_duplicate = (
            prev is not None
            and prev.id is not None
            and prev.status == status
            and status in ("pending", "no_change")
            and prev.old_params == old_dict
            and prev.new_params == new_dict
        )
        if is_duplicate:
            assert prev is not None and prev.id is not None
            self.db.update_learning_snapshot(prev.id, snap)
            snap.id = prev.id
        else:
            snap_id = self.db.insert_learning_snapshot(snap)
            snap.id = snap_id
        return snap, (new_params if apply_changes else params)

    def apply_param_dict(self, params: ControllerParams, values: Dict[str, float]) -> ControllerParams:
        """Apply a saved parameter dictionary back onto ControllerParams."""
        updated = params.model_copy()
        for key in (
            "curve_slope",
            "curve_intercept",
            "kd",
            "kp",
            "hysteresis_c",
            "estimated_warmup_rate_c_per_h",
            "ki",
            "max_flow_temp",
        ):
            if key in values:
                setattr(updated, key, float(values[key]))
        return updated
