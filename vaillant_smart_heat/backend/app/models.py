"""Clean-slate V5 Pydantic data models for Vaillant SmartHeat."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = 5

DriverModeChoice = Literal["auto", "flow_temp", "heating_curve", "setpoint_offset"]
ResolvedDriverMode = Literal["flow_temp", "heating_curve", "setpoint_offset"]
ConnectionMode = Literal["demo", "ha"]
ControlMode = Literal["shadow", "active"]

BoilerType = Literal["standard_radiator", "condensing_modulating"]
ComfortPreset = Literal["eco_gentle", "balanced", "fast_penetrate"]
ThermalState = Literal[
    "standby_coast",
    "preheat_boost",
    "active_burn",
    "dhw_recover",
    "open_loop_failsafe",
]
SchedulePhase = Literal["steady", "preheat", "ramp_down", "early_coast", "override"]
OccupancyMode = Literal[
    "disabled",
    "occupied_comfort",
    "away_eco",
    "partner_home_hold",
    "commute_preheat",
    "arrival_boost",
]
RoomFanState = Literal[
    "disabled",
    "idle_silent",
    "active_assist",
    "scavenge",
    "emergency_stop",
    "test",
]

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class HAConfig(BaseModel):
    """Home Assistant connection and control safety configuration."""

    connection_mode: ConnectionMode = "demo"
    ha_url: str = "http://homeassistant.local:8123"
    ha_token: str = ""
    ha_token_configured: bool = False
    control_mode: ControlMode = "shadow"
    notify_enabled: bool = True
    notify_service: str = ""


class RoomFanConfig(BaseModel):
    """Unidirectional radiator-fan synergy configuration attached to a single room."""

    enabled: bool = False
    fan_entity: Optional[str] = None
    normal_speed_pct: int = Field(default=25, ge=1, le=100)
    boost_speed_pct: int = Field(default=50, ge=1, le=100)
    high_speed_pct: int = Field(default=75, ge=1, le=100)
    allow_occupied_high_speed: bool = True
    quiet_hours_enabled: bool = True
    quiet_start: str = "22:00"
    quiet_end: str = "07:00"

    @model_validator(mode="after")
    def _validate_quiet_hours_and_speeds(self) -> "RoomFanConfig":
        if not _HHMM_RE.match(self.quiet_start):
            raise ValueError("静音开始时间 (quiet_start) 须为 HH:MM 格式（00:00–23:59）")
        if not _HHMM_RE.match(self.quiet_end):
            raise ValueError("静音结束时间 (quiet_end) 须为 HH:MM 格式（00:00–23:59）")
        if not (self.normal_speed_pct <= self.boost_speed_pct <= self.high_speed_pct):
            raise ValueError(
                "风扇档位须满足常规档 ≤ 增强档 ≤ 高速档（normal_speed_pct <= boost_speed_pct <= high_speed_pct）"
            )
        return self


class RoomFanStatus(BaseModel):
    """Live unidirectional status of a single room radiator fan."""

    room_id: str
    room_name: str
    enabled: bool = False
    fan_entity: Optional[str] = None
    state: RoomFanState = "disabled"
    fan_on: bool = False
    target_speed_pct: int = 0
    gear_label: Optional[str] = None
    percentage_step: Optional[float] = None
    reason: str = ""
    last_command_at: Optional[str] = None
    test_remaining_sec: int = 0


class RoomSensorConfig(BaseModel):
    """Room temperature/humidity sensor binding, backup probe, weighting, and optional fan."""

    id: str
    name: str
    temp_entity: str
    backup_temp_entity: Optional[str] = None
    humidity_entity: Optional[str] = None
    battery_entity: Optional[str] = None
    default_weight: float = Field(default=1.0, ge=0.0, le=10.0)
    enabled: bool = True
    fan: RoomFanConfig = Field(default_factory=RoomFanConfig)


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

    @field_validator("days", mode="before")
    @classmethod
    def _reject_bool_days(cls, value: Any) -> Any:
        if isinstance(value, list):
            for day in value:
                if isinstance(day, bool):
                    raise ValueError("日程星期 (days) 元素不能为布尔值，须为 0–6 的整数")
        return value

    @model_validator(mode="after")
    def _validate_schedule_times_and_days(self) -> "ScheduleBlock":
        if not _HHMM_RE.match(self.start_time):
            raise ValueError("日程开始时间 (start_time) 须为 HH:MM 格式（00:00–23:59）")
        if not _HHMM_RE.match(self.end_time):
            raise ValueError("日程结束时间 (end_time) 须为 HH:MM 格式（00:00–23:59）")
        for day in self.days:
            if isinstance(day, bool) or not isinstance(day, int) or day < 0 or day > 6:
                raise ValueError("日程星期 (days) 元素须为 0–6 的整数（0=周一，6=周日）")
        return self


class ExpertOverrides(BaseModel):
    """Optional explicit engineering overrides; None inherits cleanly from system profile preset."""

    max_flow_temp: Optional[float] = Field(default=None, ge=40.0, le=80.0)
    min_active_flow_temp: Optional[float] = Field(default=None, ge=30.0, le=75.0)
    standby_flow_temp: Optional[float] = Field(default=None, ge=20.0, le=45.0)
    upper_deadband_c: Optional[float] = Field(default=None, ge=0.05, le=1.0)
    wake_margin_c: Optional[float] = Field(default=None, ge=0.02, le=1.0)
    kp: Optional[float] = Field(default=None, ge=0.1, le=20.0)
    ki: Optional[float] = Field(default=None, ge=0.0, le=5.0)
    kd: Optional[float] = Field(default=None, ge=0.0, le=20.0)
    forecast_weight: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    command_min_interval_sec: Optional[int] = Field(default=None, ge=30, le=1800)
    open_window_drop_c: Optional[float] = Field(default=None, ge=0.4, le=5.0)
    open_window_window_min: Optional[int] = Field(default=None, ge=3, le=30)
    max_step_jump_c: Optional[float] = Field(default=None, ge=0.5, le=5.0)
    trv_rise_rate_alert_c_per_min: Optional[float] = Field(default=None, ge=0.5, le=10.0)
    sensor_stale_minutes: Optional[int] = Field(default=None, ge=10, le=720)
    dhw_recovery_min_duration_min: Optional[int] = Field(default=None, ge=1, le=60)
    dhw_recovery_session_gap_min: Optional[int] = Field(default=None, ge=0, le=60)
    dhw_recovery_window_min: Optional[int] = Field(default=None, ge=0, le=120)
    deficit_relax_c: Optional[float] = Field(default=None, ge=0.1, le=1.5)
    deficit_relax_minutes: Optional[int] = Field(default=None, ge=0, le=180)
    state_restore_window_minutes: Optional[int] = Field(default=None, ge=0, le=720)
    fan_on_flow_temp: Optional[float] = Field(default=None, ge=35.0, le=65.0)
    fan_off_flow_temp: Optional[float] = Field(default=None, ge=30.0, le=60.0)
    fan_low_flow_confirm_sec: Optional[int] = Field(default=None, ge=0, le=300)


class HeatingSystemProfile(BaseModel):
    """Intent-driven V5 heating system profile replacing dozens of raw knobs."""

    boiler_type: BoilerType = "standard_radiator"
    comfort_preset: ComfortPreset = "balanced"
    curve_slope: float = Field(default=1.10, ge=0.2, le=4.0)
    curve_intercept: float = Field(default=40.5, ge=15.0, le=48.0)
    estimated_warmup_rate_c_per_h: float = Field(default=1.2, ge=0.3, le=4.0)
    gas_calibration_factor: float = Field(default=1.0, ge=0.005, le=10.0)
    dhw_gas_calibration_factor: float = Field(default=1.0, ge=0.05, le=20.0)
    auto_apply_learning: bool = False
    retention_days: int = Field(default=90, ge=7, le=365)
    expert_overrides: ExpertOverrides = Field(default_factory=ExpertOverrides)


class ResolvedControlProfile(BaseModel):
    """Single source of truth for effective runtime control thresholds (zero hidden caps)."""

    boiler_type: BoilerType
    comfort_preset: ComfortPreset
    curve_slope: float
    curve_intercept: float
    estimated_warmup_rate_c_per_h: float
    gas_calibration_factor: float
    dhw_gas_calibration_factor: float
    retention_days: int
    max_flow_temp: float
    min_active_flow_temp: float
    standby_flow_temp: float
    upper_deadband_c: float
    wake_margin_c: float
    kp: float
    ki: float
    kd: float
    forecast_weight: float
    command_min_interval_sec: int
    open_window_drop_c: float
    open_window_window_min: int
    max_step_jump_c: float
    trv_rise_rate_alert_c_per_min: float
    sensor_stale_minutes: int
    dhw_recovery_min_duration_min: int
    dhw_recovery_session_gap_min: int
    dhw_recovery_window_min: int
    deficit_relax_c: float
    deficit_relax_minutes: int
    state_restore_window_minutes: int
    fan_on_flow_temp: float
    fan_off_flow_temp: float
    fan_low_flow_confirm_sec: int
    overridden_fields: List[str] = Field(default_factory=list)


class ManualOverride(BaseModel):
    """Temporary manual target temperature override."""

    active: bool = False
    target_temp: float = 21.0
    expires_at: Optional[str] = None
    reason: str = ""


class OccupancyConfig(BaseModel):
    """Purified ICS shift sync, multi-entity OR presence, and pet-safe light confirmation."""

    enabled: bool = False
    ics_url: str = ""
    ics_url_configured: bool = False
    work_keywords: str = "班,值班"
    leave_early_minutes: int = Field(default=60, ge=0, le=180)
    commute_minutes: int = Field(default=35, ge=0, le=180)
    preheat_grace_minutes: int = Field(default=45, ge=0, le=180)
    eco_target_temp: float = Field(default=19.9, ge=18.0, le=25.0)
    away_mode_scope: Literal["shift_only", "any_away"] = "shift_only"
    away_debounce_minutes: int = Field(default=15, ge=0, le=60)
    home_occupancy_entities: List[str] = Field(default_factory=list)
    presence_sensor_entity: Optional[str] = None
    illuminance_sensor_entity: Optional[str] = None
    light_on_lux_threshold: float = Field(default=25.0, ge=1.0, le=5000.0)
    light_off_lux_threshold: float = Field(default=15.0, ge=0.0, le=2000.0)
    shift_away_check_before_min: int = Field(default=30, ge=0, le=120)
    sync_homekit_occupancy_switch: bool = True
    any_away_require_dark: bool = True
    arrival_boost_minutes: int = Field(default=20, ge=5, le=60)
    arrival_boost_delta_c: float = Field(default=4.0, ge=1.0, le=10.0)

    @model_validator(mode="after")
    def _dedupe_entities(self) -> "OccupancyConfig":
        seen = set()
        deduped: List[str] = []
        for raw in self.home_occupancy_entities or []:
            eid = str(raw).strip()
            if eid and eid not in seen:
                seen.add(eid)
                deduped.append(eid)
        self.home_occupancy_entities = deduped
        return self


class ShiftEvent(BaseModel):
    """Parsed timed shift event from ICS calendar subscription."""

    summary: str
    depart_home_iso: str = ""
    start_iso: str
    end_iso: str
    arrival_home_iso: str


class OccupancyStatus(BaseModel):
    """Live schedule shift, multi-entity presence, and pet-safe lux fusion status."""

    enabled: bool = False
    mode: OccupancyMode = "disabled"
    home_occupied: Optional[bool] = None
    occupancy_entities: List[str] = Field(default_factory=list)
    occupied_entities: List[str] = Field(default_factory=list)
    away_debounce_remaining_sec: int = 0
    presence_sensor_occupied: Optional[bool] = None
    current_illuminance_lux: Optional[float] = None
    presence_lux_state: Literal[
        "disabled",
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

    @model_validator(mode="after")
    def _validate_tier_limits(self) -> "GasBillingConfig":
        if not (self.tier1_limit_m3 < self.tier2_limit_m3):
            raise ValueError("第一阶梯用气上限 (tier1_limit_m3) 须小于第二阶梯上限 (tier2_limit_m3)")
        return self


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

    @model_validator(mode="after")
    def _validate_failsafe_temps(self) -> "ReliabilityConfig":
        if self.failsafe_standby_temp > self.failsafe_max_flow_temp:
            raise ValueError(
                "开环保底待机水温 (failsafe_standby_temp) 不得高于开环保底最高出水温度 (failsafe_max_flow_temp)"
            )
        return self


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


class AppConfig(BaseModel):
    """Full clean-slate V5 persisted application configuration."""

    schema_version: int = SCHEMA_VERSION
    ha: HAConfig = Field(default_factory=HAConfig)
    entities: EntityBinding = Field(default_factory=EntityBinding)
    schedules: List[ScheduleBlock] = Field(default_factory=list)
    profile: HeatingSystemProfile = Field(default_factory=HeatingSystemProfile)
    override: ManualOverride = Field(default_factory=ManualOverride)
    occupancy: OccupancyConfig = Field(default_factory=OccupancyConfig)
    gas_billing: GasBillingConfig = Field(default_factory=GasBillingConfig)
    reliability: ReliabilityConfig = Field(default_factory=ReliabilityConfig)


def redact_app_config(cfg: AppConfig) -> AppConfig:
    """Return a deep-copied AppConfig with sensitive tokens and ICS URLs redacted."""
    redacted = cfg.model_copy(deep=True)
    redacted.ha.ha_token_configured = bool((cfg.ha.ha_token or "").strip())
    redacted.ha.ha_token = ""
    redacted.occupancy.ics_url_configured = bool((cfg.occupancy.ics_url or "").strip())
    redacted.occupancy.ics_url = ""
    return redacted


class RoomReading(BaseModel):
    """Real-time reading, weighting, source diagnostics, and fan status for an individual room."""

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
    fan_status: Optional[RoomFanStatus] = None


class ThermalStatus(BaseModel):
    """Explicit 5-state Thermal FSM status, anti-short-cycling telemetry, and TRV diagnostics."""

    state: ThermalState = "active_burn"
    burning: bool = False
    lock_remaining_sec: int = 0
    cycles_last_hour: int = 0
    command_throttled: bool = False
    command_cooldown_sec: int = 0
    post_dhw_recovery_remaining_sec: int = 0
    deficit_relaxed: bool = False
    deficit_duration_min: int = 0
    sensor_lag_guard_active: bool = False
    sensor_lag_minutes: int = 0
    predictive_wake_triggered: bool = False
    equilibrium_standby_triggered: bool = False
    trv_choking_alert: bool = False
    trv_alert_message: Optional[str] = None
    reason: str = ""


class StrategyBreakdown(BaseModel):
    """Detailed calculation breakdown from the active boiler physics strategy."""

    boiler_type: BoilerType = "standard_radiator"
    active_driver_mode: ResolvedDriverMode = "flow_temp"
    feedforward_flow_temp: float = 55.0
    p_term: float = 0.0
    i_term: float = 0.0
    d_term: float = 0.0
    min_active_floor_temp: float = 64.0
    desired_flow_temp: float = 64.0
    recommended_command_value: float = 64.0
    recommended_command_unit: str = "°C 采暖出水"
    recommended_service: str = "climate.set_temperature"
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
    """Complete live V5 status snapshot pushed to UI and REST /api/status."""

    timestamp: str
    connection_mode: ConnectionMode
    connection_ok: bool
    connection_message: str
    control_mode: ControlMode
    supervisor_detected: bool = False
    active_schedule_name: str
    schedule_phase: SchedulePhase = "steady"
    schedule_phase_detail: str = ""
    manual_override: ManualOverride
    weighted_temp: Optional[float] = None
    target_temp: float
    indoor_slope_c_per_h: float = 0.0
    outdoor_temp: Optional[float] = None
    forecast_temp_2h: Optional[float] = None
    rooms: List[RoomReading] = Field(default_factory=list)
    boiler: BoilerStatus = Field(default_factory=BoilerStatus)
    strategy: StrategyBreakdown = Field(default_factory=StrategyBreakdown)
    thermal: ThermalStatus = Field(default_factory=ThermalStatus)
    resolved_profile: Optional[ResolvedControlProfile] = None
    last_applied_output: Optional[float] = None
    last_applied_at: Optional[str] = None
    sensor_fallback_active: bool = False
    sensor_fallback_message: str = ""
    occupancy_status: OccupancyStatus = Field(default_factory=OccupancyStatus)
    gas_billing_summary: GasBillingSummary = Field(default_factory=GasBillingSummary)
    reliability: ReliabilityStatus = Field(default_factory=ReliabilityStatus)
    fans: List[RoomFanStatus] = Field(default_factory=list)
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
    """Auto-paired room temperature, humidity, and battery candidate."""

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
    """Result of a Self-Learning 3.0 thermal model & curve calibration review."""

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
    target_temp: float = Field(default=21.0, ge=12.0, le=28.0)
    duration_minutes: int = Field(default=120, ge=10, le=720)
    reason: str = "临时手动调温"


class ControlModeRequest(BaseModel):
    """Switch between shadow and active control mode."""

    control_mode: ControlMode


class DHWControlRequest(BaseModel):
    """Control domestic hot water (DHW) mode and target temperature."""

    operation_mode: Optional[Literal["on", "off"]] = None
    temperature: Optional[float] = Field(default=None, ge=35.0, le=65.0)


class FanTestRequest(BaseModel):
    """Manual 15s test spin or immediate stop request for a room radiator fan."""

    room_id: Optional[str] = None
    fan_entity: Optional[str] = None
    action: Literal["start", "stop"] = "start"
    speed_pct: Optional[int] = Field(default=None, ge=1, le=100)
    duration_sec: int = Field(default=15, ge=5, le=60)


class ReplayRequest(BaseModel):
    """Offline closed-loop historical replay request for What-If profile comparison."""

    hours: int = Field(default=24, ge=6, le=168)
    candidate_profile: HeatingSystemProfile


class ReplayMetrics(BaseModel):
    """Quantitative metrics summarized over a closed-loop replay window."""

    label: str
    in_band_pct: float
    min_deficit_c: float
    max_overshoot_c: float
    standby_ratio_pct: float
    cycles_per_hour: float
    sub_64c_burn_minutes: float
    estimated_gas_kwh: float


class ReplayPoint(BaseModel):
    """Downsampled trajectory point for frontend What-If comparison charts."""

    ts: str
    outdoor_temp: float
    target_temp: float
    baseline_indoor_temp: float
    candidate_indoor_temp: float
    baseline_flow_setpoint: float
    candidate_flow_setpoint: float


class ReplayReport(BaseModel):
    """Side-by-side comparison report from ThermalReplayEngine."""

    hours: float
    sample_count: int
    identified_heat_gain: float
    identified_loss_u: float
    baseline: ReplayMetrics
    candidate: ReplayMetrics
    gas_delta_pct: float
    summary: str
    series: List[ReplayPoint] = Field(default_factory=list)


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
