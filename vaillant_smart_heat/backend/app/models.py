"""Pydantic data models for Vaillant SmartHeat."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator


DriverModeChoice = Literal["auto", "flow_temp", "heating_curve", "setpoint_offset"]
ResolvedDriverMode = Literal["flow_temp", "heating_curve", "setpoint_offset"]
ConnectionMode = Literal["demo", "ha"]
ControlMode = Literal["shadow", "active"]


class HAConfig(BaseModel):
    """Home Assistant connection and control safety configuration."""

    connection_mode: ConnectionMode = "demo"
    ha_url: str = "http://homeassistant.local:8123"
    ha_token: str = ""
    control_mode: ControlMode = "shadow"
    notify_enabled: bool = True
    notify_service: str = ""


class RoomSensorConfig(BaseModel):
    """Room temperature/humidity sensor binding, optional backup sensor, and default weighting."""

    id: str
    name: str
    temp_entity: str
    backup_temp_entity: Optional[str] = None
    humidity_entity: Optional[str] = None
    battery_entity: Optional[str] = None
    default_weight: float = Field(default=1.0, ge=0.0, le=10.0)
    enabled: bool = True


class EntityBinding(BaseModel):
    """Entity mapping for Vaillant boiler, outdoor weather, and room sensors."""

    climate_entity: Optional[str] = None
    flow_temp_number: Optional[str] = None
    heating_curve_number: Optional[str] = None
    flow_temp_sensor: Optional[str] = None
    return_temp_sensor: Optional[str] = None
    flame_sensor: Optional[str] = None
    pressure_sensor: Optional[str] = None
    outdoor_temp_sensor: Optional[str] = None
    weather_entity: Optional[str] = None
    gas_today_sensor: Optional[str] = None
    gas_yesterday_sensor: Optional[str] = None
    gas_monthly_sensor: Optional[str] = None
    boiler_refill_sensor: Optional[str] = None
    water_heater_entity: Optional[str] = None
    driver_mode: DriverModeChoice = "auto"
    rooms: List[RoomSensorConfig] = Field(default_factory=list)


class ScheduleBlock(BaseModel):
    """Time-of-day heating schedule and per-room weights."""

    id: str
    name: str
    days: List[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    start_time: str = "08:00"
    end_time: str = "22:00"
    target_temp: float = Field(default=21.0, ge=12.0, le=28.0)
    room_weights: Dict[str, float] = Field(default_factory=dict)
    preheat_enabled: bool = False
    max_preheat_minutes: int = Field(default=120, ge=0, le=240)
    ramp_down_minutes: int = Field(default=0, ge=0, le=240)
    early_coast_minutes: int = Field(default=25, ge=0, le=90)


class ControllerParams(BaseModel):
    """Dual-loop controller, anti-short-cycling, and protection parameters."""

    kp: float = Field(default=3.2, ge=0.1, le=20.0)
    ki: float = Field(default=0.45, ge=0.0, le=5.0)
    kd: float = Field(default=2.8, ge=0.0, le=20.0)
    curve_slope: float = Field(default=1.15, ge=0.2, le=4.0)
    curve_intercept: float = Field(default=24.0, ge=10.0, le=45.0)
    forecast_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    min_flow_temp: float = Field(default=34.0, ge=25.0, le=55.0)
    standby_flow_temp: float = Field(default=30.0, ge=20.0, le=45.0)
    max_flow_temp: float = Field(default=62.0, ge=40.0, le=80.0)
    hysteresis_c: float = Field(default=0.2, ge=0.05, le=2.0)
    command_min_interval_sec: int = Field(default=300, ge=30, le=1800)
    open_window_drop_c: float = Field(default=1.5, ge=0.4, le=5.0)
    open_window_window_min: int = Field(default=10, ge=3, le=30)
    max_step_jump_c: float = Field(default=1.5, ge=0.5, le=5.0)
    trv_rise_rate_alert_c_per_min: float = Field(default=2.5, ge=0.5, le=10.0)
    estimated_warmup_rate_c_per_h: float = Field(default=1.2, ge=0.3, le=4.0)
    retention_days: int = Field(default=90, ge=7, le=365)
    sensor_stale_minutes: int = Field(default=120, ge=10, le=720)
    gas_calibration_factor: float = Field(default=1.0, ge=0.005, le=10.0)
    dhw_gas_calibration_factor: float = Field(default=1.0, ge=0.05, le=20.0)
    dhw_recovery_min_duration_min: int = Field(default=6, ge=1, le=60)
    dhw_recovery_session_gap_min: int = Field(default=15, ge=0, le=60)
    dhw_recovery_window_min: int = Field(default=30, ge=0, le=120)
    deficit_relax_c: float = Field(default=0.3, ge=0.1, le=1.5)
    deficit_relax_minutes: int = Field(default=30, ge=0, le=180)
    state_restore_window_minutes: int = Field(default=120, ge=0, le=720)
    auto_apply_learning: bool = False


class ManualOverride(BaseModel):
    """Temporary manual target temperature override."""

    active: bool = False
    target_temp: float = 21.5
    expires_at: Optional[str] = None
    reason: str = ""


class WorkCalendarConfig(BaseModel):
    """Calendar subscription shift sync and multi-entity home presence eco settings."""

    enabled: bool = False
    ics_url: str = ""
    work_keywords: str = "班,值班"
    leave_early_minutes: int = Field(default=60, ge=0, le=180)
    commute_minutes: int = Field(default=35, ge=0, le=180)
    preheat_grace_minutes: int = Field(default=45, ge=0, le=180)
    eco_target_temp: float = Field(default=20.0, ge=15.0, le=25.0)
    away_mode_scope: Literal["shift_only", "any_away"] = "shift_only"
    away_debounce_minutes: int = Field(default=15, ge=0, le=60)
    home_occupancy_entity: Optional[str] = None
    home_occupancy_entities: List[str] = Field(default_factory=list)
    presence_sensor_entity: Optional[str] = None
    illuminance_sensor_entity: Optional[str] = None
    light_on_lux_threshold: float = Field(default=25.0, ge=1.0, le=5000.0)
    light_off_lux_threshold: float = Field(default=15.0, ge=0.0, le=2000.0)
    shift_departure_coast_enabled: bool = False
    shift_away_check_before_min: int = Field(default=30, ge=0, le=120)
    sync_homekit_occupancy_switch: bool = True
    any_away_require_dark: bool = True
    arrival_boost_minutes: int = Field(default=20, ge=5, le=60)
    arrival_boost_delta_c: float = Field(default=4.0, ge=1.0, le=10.0)

    @model_validator(mode="after")
    def _sync_occupancy_entities(self) -> "WorkCalendarConfig":
        raw_list = [e.strip() for e in (self.home_occupancy_entities or []) if isinstance(e, str) and e.strip()]
        seen = set()
        deduped: List[str] = []
        for eid in raw_list:
            if eid not in seen:
                seen.add(eid)
                deduped.append(eid)
        single = self.home_occupancy_entity.strip() if isinstance(self.home_occupancy_entity, str) and self.home_occupancy_entity.strip() else None

        if "home_occupancy_entities" not in self.model_fields_set and single:
            self.home_occupancy_entities = [single]
            self.home_occupancy_entity = single
        elif deduped:
            self.home_occupancy_entities = deduped
            self.home_occupancy_entity = deduped[0]
        elif single:
            self.home_occupancy_entities = [single]
            self.home_occupancy_entity = single
        else:
            self.home_occupancy_entities = []
            self.home_occupancy_entity = None
        return self


class ShiftEvent(BaseModel):
    """Parsed work shift event from Apple Calendar ICS."""

    summary: str
    depart_home_iso: str = ""
    start_iso: str
    end_iso: str
    arrival_home_iso: str


class CommuteEcoStatus(BaseModel):
    """Live commute eco, partner occupancy hold, and arrival boost state."""

    enabled: bool = False
    state: Literal[
        "disabled",
        "normal",
        "eco_active",
        "partner_home_hold",
        "preheating_home",
        "arrival_boost",
    ] = "disabled"
    home_occupied: Optional[bool] = None
    occupancy_entities: List[str] = Field(default_factory=list)
    occupied_entities: List[str] = Field(default_factory=list)
    away_debounce_remaining_sec: int = 0
    presence_sensor_occupied: Optional[bool] = None
    current_illuminance_lux: Optional[float] = None
    presence_lux_state: Literal[
        "disabled",
        "departure_coasting",
        "shift_checked_home",
        "shift_missed_away_synced",
        "short_outing_light_hold",
        "confirmed_human",
        "pet_filtered",
        "sensor_idle",
    ] = "disabled"
    presence_lux_detail: str = ""
    arrival_boost_active: bool = False
    arrival_boost_until: Optional[str] = None
    coming_home_active: bool = False
    coming_home_until: Optional[str] = None
    active_shift: Optional[ShiftEvent] = None
    next_shift: Optional[ShiftEvent] = None
    upcoming_shifts_count: int = 0
    upcoming_shifts: List[ShiftEvent] = Field(default_factory=list)
    last_sync_at: Optional[str] = None
    calendar_warning: Optional[str] = None
    detail: str = ""


class GasBillingConfig(BaseModel):
    """Tiered gas pricing (RMB/m³) and optional manual meter/bill corrections."""

    tier1_price: float = Field(default=3.30, ge=0.1, le=30.0)
    tier2_price: float = Field(default=3.95, ge=0.1, le=30.0)
    tier3_price: float = Field(default=4.95, ge=0.1, le=30.0)
    tier1_limit_m3: float = Field(default=400.0, ge=10.0, le=50000.0)
    tier2_limit_m3: float = Field(default=1000.0, ge=20.0, le=100000.0)
    cycle_used_manual_m3: Optional[float] = Field(default=None, ge=0.0)
    cycle_anchor_boiler_yearly_m3: float = 0.0
    cycle_anchor_year: Optional[int] = None
    cycle_anchor_updated_at: Optional[str] = None
    month_total_manual_m3: Optional[float] = Field(default=None, ge=0.0)
    month_anchor_boiler_monthly_m3: float = 0.0
    month_anchor_ym: Optional[str] = None
    month_bill_manual_yuan: Optional[float] = Field(default=None, ge=0.0)
    month_bill_anchor_boiler_monthly_m3: float = 0.0


class GasBillingSummary(BaseModel):
    """Live computed tiered gas prices and RMB cost summary."""

    active_tier: int = 1
    active_price_per_m3: float = 3.30
    next_tier_remaining_m3: Optional[float] = None
    cycle_used_m3: float = 0.0
    today_ch_cost_yuan: Optional[float] = None
    yesterday_ch_cost_yuan: Optional[float] = None
    month_ch_cost_yuan: Optional[float] = None
    today_total_m3: Optional[float] = None
    today_total_cost_yuan: Optional[float] = None
    yesterday_total_cost_yuan: Optional[float] = None
    month_total_m3: Optional[float] = None
    month_total_cost_yuan: Optional[float] = None
    manual_calibrated: bool = False


class HydronicRoomMetric(BaseModel):
    """Per-room radiator heating speed and steady-state balance metric."""

    room_id: str
    name: str
    weight_pct: int = 0
    mean_temp: Optional[float] = None
    spread_from_avg_c: Optional[float] = None
    heating_rate_c_per_h: Optional[float] = None
    rate_ratio_pct: Optional[int] = None


class HydronicBalanceReport(BaseModel):
    """Multi-room hydronic balancing diagnostic report."""

    status: Literal["balanced", "tune_recommended", "insufficient_firing"] = "insufficient_firing"
    firing_episodes: int = 0
    firing_minutes: int = 0
    clean_samples: int = 0
    headline: str = ""
    advice: str = ""
    rooms: List[HydronicRoomMetric] = Field(default_factory=list)


class ReliabilityConfig(BaseModel):
    """Self-healing watchdog, fail-safe open-loop, reconciliation, and heartbeat settings."""

    auto_reload_sensors: bool = True
    auto_reload_boiler: bool = True
    sensor_freeze_minutes: int = Field(default=45, ge=15, le=180)
    boiler_offline_reload_minutes: int = Field(default=10, ge=3, le=60)
    reload_cooldown_minutes: int = Field(default=30, ge=10, le=240)
    reload_max_per_24h: int = Field(default=3, ge=1, le=10)
    failsafe_max_flow_temp: float = Field(default=55.0, ge=40.0, le=65.0)
    failsafe_standby_temp: float = Field(default=50.0, ge=40.0, le=58.0)
    command_reconcile_enabled: bool = True
    heartbeat_enabled: bool = True


class ReliabilityEvent(BaseModel):
    """Single self-healing, failover, or command reconciliation audit record."""

    ts: str
    kind: Literal[
        "sensor_reload",
        "boiler_reload",
        "reload_verified",
        "reload_failed",
        "circuit_breaker",
        "backup_failover",
        "open_loop_failsafe",
        "reconcile_retry",
        "reconcile_external",
        "reconcile_failed",
    ]
    target: str = ""
    ok: bool = True
    message: str = ""


class ReliabilityStatus(BaseModel):
    """Live reliability, self-healing, and fail-safe telemetry."""

    degraded_mode: Literal[
        "normal",
        "backup_sensor",
        "sensor_reloading",
        "open_loop_failsafe",
        "gateway_offline",
    ] = "normal"
    headline: str = ""
    cohort_silence_min: int = 0
    sensor_reloads_24h: int = 0
    boiler_reloads_24h: int = 0
    circuit_breaker_open: bool = False
    reconcile_pending: bool = False
    reconcile_retries_today: int = 0
    heartbeat_last_sent_at: Optional[str] = None
    recent_events: List[ReliabilityEvent] = Field(default_factory=list)


_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class BetaBoosterConfig(BaseModel):
    """Beta pulse-heating and radiator-fan synergy configuration (default disabled)."""

    enabled: bool = False
    pulse_burst_enabled: bool = True
    pulse_deficit_c: float = Field(default=0.35, ge=0.05, le=1.5)
    pulse_flow_boost_c: float = Field(default=3.5, ge=0.0, le=10.0)
    suppress_early_lag_hold_when_fan_on: bool = True
    fan_enabled: bool = True
    fan_entity: Optional[str] = None
    target_room_id: str = "entryway"
    fan_on_flow_temp: float = Field(default=46.0, ge=35.0, le=65.0)
    fan_off_flow_temp: float = Field(default=38.0, ge=30.0, le=60.0)
    fan_low_flow_confirm_sec: int = Field(default=150, ge=0, le=300)
    normal_speed_pct: int = Field(default=25, ge=1, le=100)
    boost_speed_pct: int = Field(default=50, ge=1, le=100)
    preheat_unoccupied_speed_pct: int = Field(default=75, ge=1, le=100)
    allow_in_eco: bool = True
    quiet_hours_enabled: bool = True
    quiet_start: str = "22:00"
    quiet_end: str = "07:00"
    daytime_soft_maintain_enabled: bool = False
    daytime_overshoot_cut_c: float = Field(default=0.30, ge=0.15, le=0.80)
    daytime_maintain_flow_drop_c: float = Field(default=10.0, ge=4.0, le=20.0)
    daytime_maintain_min_flow_c: float = Field(default=48.0, ge=40.0, le=58.0)
    daytime_maintain_max_flow_c: float = Field(default=56.0, ge=46.0, le=64.0)
    fan_assist_flow_offset_c: float = Field(default=0.0, ge=-10.0, le=0.0)
    ramp_down_fan_flow_offset_c: float = Field(default=-5.0, ge=-12.0, le=0.0)
    allow_occupied_high_speed: bool = True
    high_speed_deficit_c: float = Field(default=0.28, ge=0.25, le=1.20)
    gear_downshift_dwell_sec: int = Field(default=240, ge=0, le=900)
    gear_change_cooldown_sec: int = Field(default=180, ge=45, le=600)

    @model_validator(mode="after")
    def _validate_thresholds_and_hours(self) -> "BetaBoosterConfig":
        if self.fan_off_flow_temp >= self.fan_on_flow_temp:
            raise ValueError("风扇停机水温阈值 (fan_off_flow_temp) 必须小于启动水温阈值 (fan_on_flow_temp)")
        if self.daytime_maintain_min_flow_c >= self.daytime_maintain_max_flow_c:
            raise ValueError("白天保温水温下限必须小于上限（如 48.0°C < 56.0°C）")
        if not _HHMM_RE.match(self.quiet_start):
            raise ValueError("静音开始时间 (quiet_start) 须为 HH:MM 格式（00:00–23:59）")
        if not _HHMM_RE.match(self.quiet_end):
            raise ValueError("静音结束时间 (quiet_end) 须为 HH:MM 格式（00:00–23:59）")
        return self


class BetaBoosterTestRequest(BaseModel):
    """Manual 15s test spin or immediate stop request for the radiator fan."""

    action: Literal["start", "stop"] = "start"
    fan_entity: Optional[str] = None
    speed_pct: Optional[int] = Field(default=None, ge=1, le=100)
    duration_sec: int = Field(default=15, ge=5, le=60)


class BetaBoosterStatus(BaseModel):
    """Live runtime status of the Beta pulse + radiator fan synergy engine."""

    active: bool = False
    state: Literal["disabled", "idle_silent", "pulse_boost", "scavenge", "deep_sleep", "test"] = "disabled"
    fan_entity: Optional[str] = None
    fan_on: bool = False
    target_speed_pct: int = 0
    gear_label: Optional[str] = None
    percentage_step: Optional[float] = None
    pulse_boost_active: bool = False
    pulse_boost_c: float = 0.0
    suppress_lag_hold_active: bool = False
    soft_maintain_active: bool = False
    soft_maintain_flow_temp: Optional[float] = None
    flow_offset_c: float = 0.0
    reason: str = ""
    last_command_at: Optional[str] = None
    last_action_summary: Optional[str] = None
    test_remaining_sec: int = 0


class AppConfig(BaseModel):
    """Full persisted application configuration."""

    ha: HAConfig = Field(default_factory=HAConfig)
    entities: EntityBinding = Field(default_factory=EntityBinding)
    schedules: List[ScheduleBlock] = Field(default_factory=list)
    params: ControllerParams = Field(default_factory=ControllerParams)
    override: ManualOverride = Field(default_factory=ManualOverride)
    work_calendar: WorkCalendarConfig = Field(default_factory=WorkCalendarConfig)
    gas_billing: GasBillingConfig = Field(default_factory=GasBillingConfig)
    reliability: ReliabilityConfig = Field(default_factory=ReliabilityConfig)
    beta_booster: BetaBoosterConfig = Field(default_factory=BetaBoosterConfig)


class RoomReading(BaseModel):
    """Real-time reading and weighting for an individual room."""

    id: str
    name: str
    temp_entity: str
    backup_temp_entity: Optional[str] = None
    humidity_entity: Optional[str] = None
    temperature: Optional[float] = None
    humidity: Optional[float] = None
    battery_pct: Optional[float] = None
    raw_weight: float = 0.0
    effective_weight: float = 0.0
    open_window: bool = False
    stale: bool = False
    simulated: bool = False
    spike_rejected: bool = False
    active_source: Literal["primary", "backup", "simulated", "unavailable"] = "primary"
    frozen: bool = False
    last_update_age_min: Optional[int] = None


class GuardStatus(BaseModel):
    """Anti-short-cycling and TRV flow-restriction state."""

    state: Literal["idle", "burning", "deadband_hold"] = "idle"
    burning: bool = False
    lock_remaining_sec: int = 0
    cycles_last_hour: int = 0
    cycle_count_source: Literal["hardware", "software"] = "software"
    command_throttled: bool = False
    command_cooldown_sec: int = 0
    post_dhw_recovery_remaining_sec: int = 0
    deficit_relaxed: bool = False
    deficit_duration_min: int = 0
    sensor_lag_guard_active: bool = False
    sensor_lag_minutes: int = 0
    soft_maintain_active: bool = False
    soft_maintain_flow_temp: Optional[float] = None
    trv_choking_alert: bool = False
    trv_alert_message: Optional[str] = None
    reason: str = ""


class ControllerBreakdown(BaseModel):
    """Detailed breakdown of the dual-loop predictive control calculation."""

    active_driver_mode: ResolvedDriverMode = "flow_temp"
    feedforward_flow_temp: float = 42.0
    p_term: float = 0.0
    i_term: float = 0.0
    d_term: float = 0.0
    desired_flow_temp: float = 42.0
    recommended_command_value: float = 42.0
    recommended_command_unit: str = "°C"
    recommended_service: str = "number.set_value"
    recommended_entity: Optional[str] = None
    trend_prediction_30m: float = 21.0
    effective_outdoor_temp: float = 5.0


class BoilerStatus(BaseModel):
    """Current Vaillant boiler telemetry snapshot."""

    burning: bool = False
    dhw_active: bool = False
    s08_lockout: bool = False
    burn_status_code: Optional[int] = None
    modulation_pct: Optional[float] = None
    flow_temp: Optional[float] = None
    return_temp: Optional[float] = None
    pressure_bar: Optional[float] = None
    need_refill_water: bool = False
    gas_today_kwh: Optional[float] = None
    gas_yesterday_kwh: Optional[float] = None
    gas_monthly_kwh: Optional[float] = None
    gas_raw_yesterday_kwh: Optional[float] = None
    gas_calibration_factor: float = 1.0
    climate_current_temp: Optional[float] = None
    climate_target_temp: Optional[float] = None
    climate_hvac_action: Optional[str] = None
    flow_setpoint: Optional[float] = None
    heating_curve: Optional[float] = None
    pump_running: Optional[bool] = None
    fan_running: Optional[bool] = None
    fan_speed: Optional[int] = None
    ebus_ok: Optional[bool] = None
    wifi_rssi: Optional[int] = None
    boiler_faults: List[str] = Field(default_factory=list)
    gateway_faults: List[str] = Field(default_factory=list)
    water_heater_entity: Optional[str] = None
    dhw_mode: Optional[str] = None
    dhw_setpoint: Optional[float] = None
    dhw_min_temp: float = 35.0
    dhw_max_temp: float = 65.0
    gas_yearly_kwh: Optional[float] = None
    dhw_gas_today_kwh: Optional[float] = None
    dhw_gas_yesterday_kwh: Optional[float] = None
    dhw_gas_monthly_kwh: Optional[float] = None
    dhw_gas_yearly_kwh: Optional[float] = None
    dhw_gas_calibration_factor: float = 1.0
    burn_status_text: Optional[str] = None
    cloud_connected: Optional[bool] = None
    cloud_last_update: Optional[str] = None
    cloud_reconnect_count: Optional[int] = None
    gateway_offline: bool = False
    ch_start_count: Optional[int] = None
    ch_work_time: Optional[int] = None


class ControlSnapshot(BaseModel):
    """Complete live status snapshot pushed to UI and REST /api/status."""

    timestamp: str
    connection_mode: ConnectionMode
    connection_ok: bool
    connection_message: str
    control_mode: ControlMode
    supervisor_detected: bool = False
    active_schedule_name: str
    schedule_phase: Literal["steady", "preheat", "ramp_down", "early_coast", "override"] = "steady"
    schedule_phase_detail: str = ""
    manual_override: ManualOverride
    weighted_temp: Optional[float] = None
    target_temp: float
    indoor_slope_c_per_h: float = 0.0
    outdoor_temp: Optional[float] = None
    forecast_temp_2h: Optional[float] = None
    rooms: List[RoomReading] = Field(default_factory=list)
    boiler: BoilerStatus = Field(default_factory=BoilerStatus)
    controller: ControllerBreakdown = Field(default_factory=ControllerBreakdown)
    guard: GuardStatus = Field(default_factory=GuardStatus)
    last_applied_output: Optional[float] = None
    last_applied_at: Optional[str] = None
    sensor_fallback_active: bool = False
    sensor_fallback_message: str = ""
    commute_status: CommuteEcoStatus = Field(default_factory=CommuteEcoStatus)
    gas_billing_summary: GasBillingSummary = Field(default_factory=GasBillingSummary)
    reliability: ReliabilityStatus = Field(default_factory=ReliabilityStatus)
    beta_booster_status: Optional[BetaBoosterStatus] = None
    thermal_model: Dict[str, float] = Field(default_factory=lambda: {"heat_gain": 0.042, "loss_u": 0.028})


class EntityCandidate(BaseModel):
    """Single Home Assistant entity candidate returned by discovery."""

    entity_id: str
    friendly_name: str
    state: str
    unit: Optional[str] = None
    device_class: Optional[str] = None
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    step: Optional[float] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)
    score: int = 0


class DiscoveredRoomCandidate(BaseModel):
    """Auto-paired room temperature and optional humidity candidate."""

    id: str
    name: str
    temp_entity: str
    humidity_entity: Optional[str] = None
    battery_entity: Optional[str] = None
    current_temp: Optional[float] = None
    current_humidity: Optional[float] = None
    battery_pct: Optional[float] = None


class DiscoveredEntities(BaseModel):
    """Categorized scan result of HA / Demo entities."""

    total_states: int = 0
    resolved_driver_mode: ResolvedDriverMode = "setpoint_offset"
    driver_mode_reason: str = ""
    climates: List[EntityCandidate] = Field(default_factory=list)
    flow_temp_numbers: List[EntityCandidate] = Field(default_factory=list)
    heating_curve_numbers: List[EntityCandidate] = Field(default_factory=list)
    flow_temp_sensors: List[EntityCandidate] = Field(default_factory=list)
    return_temp_sensors: List[EntityCandidate] = Field(default_factory=list)
    flame_sensors: List[EntityCandidate] = Field(default_factory=list)
    pressure_sensors: List[EntityCandidate] = Field(default_factory=list)
    outdoor_temp_sensors: List[EntityCandidate] = Field(default_factory=list)
    weather_entities: List[EntityCandidate] = Field(default_factory=list)
    gas_today_sensors: List[EntityCandidate] = Field(default_factory=list)
    gas_yesterday_sensors: List[EntityCandidate] = Field(default_factory=list)
    gas_monthly_sensors: List[EntityCandidate] = Field(default_factory=list)
    boiler_refill_sensors: List[EntityCandidate] = Field(default_factory=list)
    room_temp_sensors: List[EntityCandidate] = Field(default_factory=list)
    room_humidity_sensors: List[EntityCandidate] = Field(default_factory=list)
    occupancy_candidates: List[EntityCandidate] = Field(default_factory=list)
    illuminance_candidates: List[EntityCandidate] = Field(default_factory=list)
    fan_candidates: List[EntityCandidate] = Field(default_factory=list)
    suggested_binding: EntityBinding = Field(default_factory=EntityBinding)
    suggested_rooms: List[DiscoveredRoomCandidate] = Field(default_factory=list)


class LearningSnapshot(BaseModel):
    """Result of a historical thermal fitting and parameter tuning cycle."""

    id: Optional[int] = None
    ts: str
    rmse: float
    max_overshoot: float
    cycles_per_hour: float
    comfort_score: float
    efficiency_score: float
    estimated_loss_u: float
    estimated_heat_gain: float
    old_params: Dict[str, float]
    new_params: Dict[str, float]
    summary: str
    applied: bool = False
    status: Literal["pending", "applied", "dismissed", "rolled_back", "no_change"] = "applied"


class OverrideRequest(BaseModel):
    """Request to set or clear a temporary target override."""

    active: bool = True
    target_temp: float = Field(default=21.5, ge=12.0, le=28.0)
    duration_minutes: int = Field(default=120, ge=10, le=720)
    reason: str = "临时手动调温"


class ControlModeRequest(BaseModel):
    """Switch between shadow and active control mode."""

    control_mode: ControlMode


class DHWControlRequest(BaseModel):
    """Control domestic hot water (DHW) mode and target temperature."""

    operation_mode: Optional[Literal["on", "off"]] = None
    temperature: Optional[float] = Field(default=None, ge=35.0, le=65.0)


class WeatherForecastDay(BaseModel):
    """One day of the 7-day forecast with estimated heating gas usage."""

    date: str
    weekday: int
    condition: Optional[str] = None
    condition_label: str = "--"
    temp_high: Optional[float] = None
    temp_low: Optional[float] = None
    temp_mean: Optional[float] = None
    precipitation_probability: Optional[float] = None
    precipitation: Optional[float] = None
    target_avg: float = 20.0
    est_gas_m3: Optional[float] = None
    is_today: bool = False
    actual_gas_m3: Optional[float] = None


class WeatherForecastResponse(BaseModel):
    """7-day weather forecast + degree-day heating gas estimate."""

    available: bool = False
    message: Optional[str] = None
    source: Optional[str] = None
    weather_entity: Optional[str] = None
    days: List[WeatherForecastDay] = Field(default_factory=list)
    gas_k_m3_per_cday: Optional[float] = None
    gas_basis_days: int = 0
    week_total_m3: Optional[float] = None
    updated_at: str = ""
