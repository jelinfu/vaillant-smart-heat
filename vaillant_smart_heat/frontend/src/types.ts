export type DriverModeChoice = 'auto' | 'flow_temp' | 'heating_curve' | 'setpoint_offset';
export type ResolvedDriverMode = 'flow_temp' | 'heating_curve' | 'setpoint_offset';
export type ConnectionMode = 'demo' | 'ha';
export type ControlMode = 'shadow' | 'active';

export interface HAConfig {
  connection_mode: ConnectionMode;
  ha_url: string;
  ha_token: string;
  control_mode: ControlMode;
  notify_enabled?: boolean;
  notify_service?: string;
}

export interface RoomSensorConfig {
  id: string;
  name: string;
  temp_entity: string;
  backup_temp_entity?: string | null;
  humidity_entity?: string | null;
  battery_entity?: string | null;
  default_weight: number;
  enabled: boolean;
}

export interface EntityBinding {
  climate_entity?: string | null;
  flow_temp_number?: string | null;
  heating_curve_number?: string | null;
  flow_temp_sensor?: string | null;
  return_temp_sensor?: string | null;
  flame_sensor?: string | null;
  pressure_sensor?: string | null;
  outdoor_temp_sensor?: string | null;
  weather_entity?: string | null;
  gas_today_sensor?: string | null;
  gas_yesterday_sensor?: string | null;
  gas_monthly_sensor?: string | null;
  boiler_refill_sensor?: string | null;
  water_heater_entity?: string | null;
  driver_mode: DriverModeChoice;
  rooms: RoomSensorConfig[];
}

export interface ScheduleBlock {
  id: string;
  name: string;
  days: number[];
  start_time: string;
  end_time: string;
  target_temp: number;
  room_weights: Record<string, number>;
  preheat_enabled?: boolean;
  max_preheat_minutes?: number;
  ramp_down_minutes?: number;
  early_coast_minutes?: number;
}

export interface ControllerParams {
  kp: number;
  ki: number;
  kd: number;
  curve_slope: number;
  curve_intercept: number;
  forecast_weight: number;
  min_flow_temp: number;
  standby_flow_temp?: number;
  max_flow_temp: number;
  hysteresis_c: number;
  command_min_interval_sec: number;
  open_window_drop_c: number;
  open_window_window_min: number;
  max_step_jump_c?: number;
  trv_rise_rate_alert_c_per_min: number;
  estimated_warmup_rate_c_per_h?: number;
  retention_days?: number;
  sensor_stale_minutes?: number;
  gas_calibration_factor?: number;
  dhw_gas_calibration_factor?: number;
  dhw_recovery_min_duration_min?: number;
  dhw_recovery_session_gap_min?: number;
  dhw_recovery_window_min?: number;
  deficit_relax_c?: number;
  deficit_relax_minutes?: number;
  state_restore_window_minutes?: number;
  auto_apply_learning?: boolean;
}

export interface ManualOverride {
  active: boolean;
  target_temp: number;
  expires_at?: string | null;
  reason: string;
}

export interface WorkCalendarConfig {
  enabled: boolean;
  ics_url: string;
  work_keywords: string;
  leave_early_minutes?: number;
  commute_minutes: number;
  preheat_grace_minutes?: number;
  eco_target_temp: number;
  away_mode_scope: 'shift_only' | 'any_away';
  away_debounce_minutes?: number;
  home_occupancy_entity?: string | null;
  home_occupancy_entities?: string[];
  presence_sensor_entity?: string | null;
  illuminance_sensor_entity?: string | null;
  light_on_lux_threshold?: number;
  light_off_lux_threshold?: number;
  shift_departure_coast_enabled?: boolean;
  shift_away_check_before_min?: number;
  sync_homekit_occupancy_switch?: boolean;
  any_away_require_dark?: boolean;
  arrival_boost_minutes: number;
  arrival_boost_delta_c: number;
}

export interface ShiftEvent {
  summary: string;
  depart_home_iso?: string;
  start_iso: string;
  end_iso: string;
  arrival_home_iso: string;
}

export interface CommuteEcoStatus {
  enabled: boolean;
  state: 'disabled' | 'normal' | 'eco_active' | 'partner_home_hold' | 'preheating_home' | 'arrival_boost';
  home_occupied?: boolean | null;
  occupancy_entities?: string[];
  occupied_entities?: string[];
  away_debounce_remaining_sec?: number;
  presence_sensor_occupied?: boolean | null;
  current_illuminance_lux?: number | null;
  presence_lux_state?:
    | 'disabled'
    | 'departure_coasting'
    | 'shift_checked_home'
    | 'shift_missed_away_synced'
    | 'short_outing_light_hold'
    | 'confirmed_human'
    | 'pet_filtered'
    | 'sensor_idle';
  presence_lux_detail?: string;
  arrival_boost_active: boolean;
  arrival_boost_until?: string | null;
  coming_home_active: boolean;
  coming_home_until?: string | null;
  active_shift?: ShiftEvent | null;
  next_shift?: ShiftEvent | null;
  upcoming_shifts_count: number;
  upcoming_shifts: ShiftEvent[];
  last_sync_at?: string | null;
  calendar_warning?: string | null;
  detail: string;
}

export interface GasBillingConfig {
  tier1_price: number;
  tier2_price: number;
  tier3_price: number;
  tier1_limit_m3: number;
  tier2_limit_m3: number;
  cycle_used_manual_m3?: number | null;
  cycle_anchor_boiler_yearly_m3?: number;
  cycle_anchor_year?: number | null;
  cycle_anchor_updated_at?: string | null;
  month_total_manual_m3?: number | null;
  month_anchor_boiler_monthly_m3?: number;
  month_anchor_ym?: string | null;
  month_bill_manual_yuan?: number | null;
  month_bill_anchor_boiler_monthly_m3?: number;
}

export interface GasBillingSummary {
  active_tier: number;
  active_price_per_m3: number;
  next_tier_remaining_m3?: number | null;
  cycle_used_m3: number;
  today_ch_cost_yuan?: number | null;
  yesterday_ch_cost_yuan?: number | null;
  month_ch_cost_yuan?: number | null;
  today_total_m3?: number | null;
  today_total_cost_yuan?: number | null;
  yesterday_total_cost_yuan?: number | null;
  month_total_m3?: number | null;
  month_total_cost_yuan?: number | null;
  manual_calibrated: boolean;
}

export interface HydronicRoomMetric {
  room_id: string;
  name: string;
  weight_pct: number;
  mean_temp?: number | null;
  spread_from_avg_c?: number | null;
  heating_rate_c_per_h?: number | null;
  rate_ratio_pct?: number | null;
}

export interface HydronicBalanceReport {
  status: 'balanced' | 'tune_recommended' | 'insufficient_firing';
  firing_episodes: number;
  firing_minutes: number;
  clean_samples: number;
  headline: string;
  advice: string;
  rooms: HydronicRoomMetric[];
}

export interface ReliabilityConfig {
  auto_reload_sensors: boolean;
  auto_reload_boiler: boolean;
  sensor_freeze_minutes: number;
  boiler_offline_reload_minutes: number;
  reload_cooldown_minutes: number;
  reload_max_per_24h: number;
  failsafe_max_flow_temp: number;
  failsafe_standby_temp: number;
  command_reconcile_enabled: boolean;
  heartbeat_enabled: boolean;
}

export interface ReliabilityEvent {
  ts: string;
  kind:
    | 'sensor_reload'
    | 'boiler_reload'
    | 'reload_verified'
    | 'reload_failed'
    | 'circuit_breaker'
    | 'backup_failover'
    | 'open_loop_failsafe'
    | 'reconcile_retry'
    | 'reconcile_external'
    | 'reconcile_failed';
  target: string;
  ok: boolean;
  message: string;
}

export interface ReliabilityStatus {
  degraded_mode: 'normal' | 'backup_sensor' | 'sensor_reloading' | 'open_loop_failsafe' | 'gateway_offline';
  headline: string;
  cohort_silence_min: number;
  sensor_reloads_24h: number;
  boiler_reloads_24h: number;
  circuit_breaker_open: boolean;
  reconcile_pending: boolean;
  reconcile_retries_today: number;
  heartbeat_last_sent_at?: string | null;
  recent_events: ReliabilityEvent[];
}

export interface BetaBoosterConfig {
  enabled: boolean;
  pulse_burst_enabled: boolean;
  pulse_deficit_c: number;
  pulse_flow_boost_c: number;
  suppress_early_lag_hold_when_fan_on: boolean;
  fan_enabled: boolean;
  fan_entity?: string | null;
  target_room_id: string;
  fan_on_flow_temp: number;
  fan_off_flow_temp: number;
  fan_low_flow_confirm_sec?: number;
  normal_speed_pct: number;
  boost_speed_pct: number;
  preheat_unoccupied_speed_pct: number;
  allow_in_eco: boolean;
  quiet_hours_enabled: boolean;
  quiet_start: string;
  quiet_end: string;
  daytime_soft_maintain_enabled?: boolean;
  daytime_overshoot_cut_c?: number;
  daytime_maintain_flow_drop_c?: number;
  daytime_maintain_min_flow_c?: number;
  daytime_maintain_max_flow_c?: number;
  fan_assist_flow_offset_c?: number;
  ramp_down_fan_flow_offset_c?: number;
  allow_occupied_high_speed?: boolean;
  high_speed_deficit_c?: number;
  gear_downshift_dwell_sec?: number;
  gear_change_cooldown_sec?: number;
}

export interface BetaBoosterStatus {
  active: boolean;
  state: 'disabled' | 'idle_silent' | 'pulse_boost' | 'scavenge' | 'deep_sleep' | 'test';
  fan_entity?: string | null;
  fan_on: boolean;
  target_speed_pct: number;
  gear_label?: string | null;
  percentage_step?: number | null;
  pulse_boost_active: boolean;
  pulse_boost_c: number;
  suppress_lag_hold_active: boolean;
  soft_maintain_active?: boolean;
  soft_maintain_flow_temp?: number | null;
  flow_offset_c?: number;
  reason: string;
  last_command_at?: string | null;
  last_action_summary?: string | null;
  test_remaining_sec: number;
}

export interface AppConfig {
  ha: HAConfig;
  entities: EntityBinding;
  schedules: ScheduleBlock[];
  params: ControllerParams;
  override: ManualOverride;
  work_calendar?: WorkCalendarConfig;
  gas_billing?: GasBillingConfig;
  reliability?: ReliabilityConfig;
  beta_booster?: BetaBoosterConfig;
}

export interface RoomReading {
  id: string;
  name: string;
  temp_entity: string;
  backup_temp_entity?: string | null;
  humidity_entity?: string | null;
  temperature?: number | null;
  humidity?: number | null;
  battery_pct?: number | null;
  raw_weight: number;
  effective_weight: number;
  open_window: boolean;
  stale: boolean;
  simulated?: boolean;
  spike_rejected?: boolean;
  active_source?: 'primary' | 'backup' | 'simulated' | 'unavailable';
  frozen?: boolean;
  last_update_age_min?: number | null;
}

export interface GuardStatus {
  state: 'idle' | 'burning' | 'deadband_hold';
  burning: boolean;
  lock_remaining_sec: number;
  cycles_last_hour: number;
  cycle_count_source?: 'hardware' | 'software';
  command_throttled: boolean;
  command_cooldown_sec: number;
  post_dhw_recovery_remaining_sec?: number;
  deficit_relaxed?: boolean;
  deficit_duration_min?: number;
  soft_maintain_active?: boolean;
  soft_maintain_flow_temp?: number | null;
  trv_choking_alert: boolean;
  trv_alert_message?: string | null;
  reason: string;
}

export interface ControllerBreakdown {
  active_driver_mode: ResolvedDriverMode;
  feedforward_flow_temp: number;
  p_term: number;
  i_term: number;
  d_term: number;
  desired_flow_temp: number;
  recommended_command_value: number;
  recommended_command_unit: string;
  recommended_service: string;
  recommended_entity?: string | null;
  trend_prediction_30m: number;
  effective_outdoor_temp: number;
}

export interface BoilerStatus {
  burning: boolean;
  dhw_active?: boolean;
  s08_lockout?: boolean;
  burn_status_code?: number | null;
  burn_status_text?: string | null;
  cloud_connected?: boolean | null;
  cloud_last_update?: string | null;
  cloud_reconnect_count?: number | null;
  gateway_offline?: boolean;
  ch_start_count?: number | null;
  ch_work_time?: number | null;
  modulation_pct?: number | null;
  flow_temp?: number | null;
  return_temp?: number | null;
  pressure_bar?: number | null;
  need_refill_water?: boolean;
  gas_today_kwh?: number | null;
  gas_yesterday_kwh?: number | null;
  gas_monthly_kwh?: number | null;
  gas_raw_yesterday_kwh?: number | null;
  gas_calibration_factor?: number;
  climate_current_temp?: number | null;
  climate_target_temp?: number | null;
  climate_hvac_action?: string | null;
  flow_setpoint?: number | null;
  heating_curve?: number | null;
  pump_running?: boolean | null;
  fan_running?: boolean | null;
  fan_speed?: number | null;
  ebus_ok?: boolean | null;
  wifi_rssi?: number | null;
  boiler_faults?: string[];
  gateway_faults?: string[];
  water_heater_entity?: string | null;
  dhw_mode?: string | null;
  dhw_setpoint?: number | null;
  dhw_min_temp?: number;
  dhw_max_temp?: number;
  gas_yearly_kwh?: number | null;
  dhw_gas_today_kwh?: number | null;
  dhw_gas_yesterday_kwh?: number | null;
  dhw_gas_monthly_kwh?: number | null;
  dhw_gas_yearly_kwh?: number | null;
  dhw_gas_calibration_factor?: number;
}

export interface ControlSnapshot {
  timestamp: string;
  connection_mode: ConnectionMode;
  connection_ok: boolean;
  connection_message: string;
  control_mode: ControlMode;
  supervisor_detected: boolean;
  active_schedule_name: string;
  schedule_phase?: 'steady' | 'preheat' | 'ramp_down' | 'early_coast' | 'override';
  schedule_phase_detail?: string;
  manual_override: ManualOverride;
  weighted_temp?: number | null;
  target_temp: number;
  indoor_slope_c_per_h: number;
  outdoor_temp?: number | null;
  forecast_temp_2h?: number | null;
  rooms: RoomReading[];
  boiler: BoilerStatus;
  controller: ControllerBreakdown;
  guard: GuardStatus;
  last_applied_output?: number | null;
  last_applied_at?: string | null;
  sensor_fallback_active?: boolean;
  sensor_fallback_message?: string;
  commute_status?: CommuteEcoStatus;
  gas_billing_summary?: GasBillingSummary;
  reliability?: ReliabilityStatus;
  beta_booster_status?: BetaBoosterStatus | null;
  thermal_model?: { heat_gain: number; loss_u: number };
}

export interface EntityCandidate {
  entity_id: string;
  friendly_name: string;
  state: string;
  unit?: string | null;
  device_class?: string | null;
  min_value?: number | null;
  max_value?: number | null;
  step?: number | null;
  attributes?: Record<string, unknown>;
  score: number;
}

export interface DiscoveredRoomCandidate {
  id: string;
  name: string;
  temp_entity: string;
  humidity_entity?: string | null;
  battery_entity?: string | null;
  current_temp?: number | null;
  current_humidity?: number | null;
  battery_pct?: number | null;
}

export interface DiscoveredEntities {
  total_states: number;
  resolved_driver_mode: ResolvedDriverMode;
  driver_mode_reason: string;
  climates: EntityCandidate[];
  flow_temp_numbers: EntityCandidate[];
  heating_curve_numbers: EntityCandidate[];
  flow_temp_sensors: EntityCandidate[];
  return_temp_sensors: EntityCandidate[];
  flame_sensors: EntityCandidate[];
  pressure_sensors: EntityCandidate[];
  outdoor_temp_sensors: EntityCandidate[];
  weather_entities: EntityCandidate[];
  gas_today_sensors?: EntityCandidate[];
  gas_yesterday_sensors?: EntityCandidate[];
  gas_monthly_sensors?: EntityCandidate[];
  boiler_refill_sensors?: EntityCandidate[];
  room_temp_sensors: EntityCandidate[];
  room_humidity_sensors: EntityCandidate[];
  occupancy_candidates?: EntityCandidate[];
  illuminance_candidates?: EntityCandidate[];
  fan_candidates?: EntityCandidate[];
  suggested_binding: EntityBinding;
  suggested_rooms: DiscoveredRoomCandidate[];
}

export interface TelemetryPoint {
  id: number;
  ts: string;
  outdoor_temp: number | null;
  forecast_temp_2h: number | null;
  weighted_temp: number | null;
  target_temp: number | null;
  indoor_slope_c_per_h: number | null;
  flow_temp: number | null;
  return_temp: number | null;
  boiler_burning: boolean;
  active_driver_mode: string;
  recommended_output: number | null;
  applied_output: number | null;
  control_mode: string;
  room_temps: Record<string, number | null>;
  guard_reason: string;
  gas_today_kwh?: number | null;
  dhw_active?: boolean;
  commute_state?: string;
}

export interface ControlActionLog {
  id: number;
  ts: string;
  mode: string;
  driver_mode: string;
  entity_id: string | null;
  service: string;
  payload: Record<string, unknown>;
  applied: boolean;
  reason: string;
}

export interface LearningSnapshot {
  id: number;
  ts: string;
  rmse: number;
  max_overshoot: number;
  cycles_per_hour: number;
  comfort_score: number;
  efficiency_score: number;
  estimated_loss_u: number;
  estimated_heat_gain: number;
  old_params: Record<string, number>;
  new_params: Record<string, number>;
  summary: string;
  applied: boolean;
  status?: 'pending' | 'applied' | 'dismissed' | 'rolled_back' | 'no_change';
}

export interface WeatherForecastDay {
  date: string;
  weekday: number;
  condition?: string | null;
  condition_label: string;
  temp_high?: number | null;
  temp_low?: number | null;
  temp_mean?: number | null;
  precipitation_probability?: number | null;
  precipitation?: number | null;
  target_avg: number;
  est_gas_m3?: number | null;
  is_today: boolean;
  actual_gas_m3?: number | null;
}

export interface WeatherForecastResponse {
  available: boolean;
  message?: string | null;
  source?: string | null;
  weather_entity?: string | null;
  days: WeatherForecastDay[];
  gas_k_m3_per_cday?: number | null;
  gas_basis_days: number;
  week_total_m3?: number | null;
  updated_at: string;
}
