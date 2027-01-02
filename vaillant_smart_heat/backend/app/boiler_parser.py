"""Vaillant boiler & familyCONNECT / vaillant_plus entity telemetry parser."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from .boiler_strategy import is_flow_temp_climate_attrs
from .clock import BEIJING_TZ
from .gas_ledger import BeijingGasLedgerService
from .models import BoilerStatus, ConnectionMode, EntityBinding, HeatingSystemProfile
from .numerics import safe_float

_VAILLANT_KEYWORDS = ("vaillant", "familyconnect", "zhi_neng_wang_guan", "vrc", "eco_tec", "ecotec")
_ENTITY_SUFFIXES = (
    "_central_heating",
    "_heating_circuit",
    "_heating",
    "_climate",
    "_thermostat",
    "_flow_temp_setpoint",
    "_flow_temp",
    "_flow_temperature",
    "_target_temp",
    "_setpoint",
    "_boiler",
    "_ch",
)


def _build_boiler_prefixes(entities: EntityBinding) -> Set[str]:
    """Derive device object-id prefixes from bound climate_entity / flow_temp_number."""
    prefixes: Set[str] = set()
    for raw in (entities.climate_entity, entities.flow_temp_number):
        if not raw or "." not in raw:
            continue
        obj_id = raw.split(".", 1)[1].strip().lower()
        if not obj_id:
            continue
        prefixes.add(obj_id)
        for suffix in _ENTITY_SUFFIXES:
            if obj_id.endswith(suffix) and len(obj_id) > len(suffix) + 2:
                prefixes.add(obj_id[: -len(suffix)])
                break
    return prefixes


def is_boiler_entity_in_scope(entity_id: str, entities: EntityBinding) -> bool:
    """Return True if entity_id belongs to the bound boiler device prefix or Vaillant gateway."""
    eid_low = (entity_id or "").strip().lower()
    if not eid_low:
        return False
    if any(kw in eid_low for kw in _VAILLANT_KEYWORDS):
        return True
    if "." not in eid_low:
        return False
    obj_id = eid_low.split(".", 1)[1]
    prefixes = _build_boiler_prefixes(entities)
    return any(obj_id == p or obj_id.startswith(p + "_") for p in prefixes if len(p) >= 3)


def _safe_int(value: Any) -> Optional[int]:
    """Parse value into an int safely, rejecting bool, NaN, Inf, and HA sentinel strings."""
    num = safe_float(value)
    if num is None:
        return None
    return int(round(num))


def parse_boiler_status(
    states_map: Dict[str, Dict[str, Any]],
    entities: EntityBinding,
    profile: HeatingSystemProfile,
    connection_mode: ConnectionMode,
    gas_service: BeijingGasLedgerService,
    now_utc: datetime,
) -> Tuple[BoilerStatus, Optional[Dict[str, Any]]]:
    """Parse Vaillant boiler, vaillant_plus diagnostic, DHW, and gas entities from HA state map."""
    ent = entities
    boiler_prefixes = _build_boiler_prefixes(ent)
    climate_state = states_map.get(ent.climate_entity) if ent.climate_entity else None
    climate_attrs = (climate_state.get("attributes") or {}) if climate_state else None

    flow_num_state = states_map.get(ent.flow_temp_number) if ent.flow_temp_number else None
    curve_num_state = states_map.get(ent.heating_curve_number) if ent.heating_curve_number else None
    flow_sens_state = states_map.get(ent.flow_temp_sensor) if ent.flow_temp_sensor else None
    ret_sens_state = states_map.get(ent.return_temp_sensor) if ent.return_temp_sensor else None
    flame_state = states_map.get(ent.flame_sensor) if ent.flame_sensor else None
    press_state = states_map.get(ent.pressure_sensor) if ent.pressure_sensor else None
    refill_state = states_map.get(ent.boiler_refill_sensor) if ent.boiler_refill_sensor else None

    burner_on = False
    modulation_pct: Optional[float] = None
    if flame_state:
        raw_flame = str(flame_state.get("state", "")).lower()
        flame_unit = str((flame_state.get("attributes") or {}).get("unit_of_measurement", ""))
        flame_eid = str(flame_state.get("entity_id", "")).lower()
        if flame_unit == "%" or "modulation" in flame_eid or "火力" in flame_eid:
            m_val = safe_float(raw_flame)
            if m_val is not None:
                modulation_pct = max(0.0, min(100.0, round(m_val, 1)))
        if raw_flame in ("on", "true", "heating", "burning"):
            burner_on = True
        elif "burn_status" in flame_eid and flame_unit != "%":
            if raw_flame == "4":
                burner_on = True
            elif climate_attrs:
                burner_on = str(climate_attrs.get("hvac_action", "")).lower() == "heating"
        else:
            num_flame = safe_float(raw_flame)
            if num_flame is not None and num_flame > 0:
                burner_on = True
    elif climate_attrs:
        burner_on = str(climate_attrs.get("hvac_action", "")).lower() == "heating"

    def _in_scope(eid_low: str) -> bool:
        if any(kw in eid_low for kw in _VAILLANT_KEYWORDS):
            return True
        if "." not in eid_low:
            return False
        obj_id = eid_low.split(".", 1)[1]
        return any(obj_id == p or obj_id.startswith(p + "_") for p in boiler_prefixes if len(p) >= 3)

    burn_code: Optional[int] = None
    if flame_state:
        f_eid = str(flame_state.get("entity_id", "")).lower()
        f_unit = str((flame_state.get("attributes") or {}).get("unit_of_measurement", ""))
        if "burn_status" in f_eid and f_unit != "%":
            burn_code = _safe_int(flame_state.get("state"))
    if burn_code is None:
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if eid_low.startswith("sensor.") and "burn_status" in eid_low and _in_scope(eid_low):
                st_unit = str((st.get("attributes") or {}).get("unit_of_measurement", ""))
                if st_unit != "%":
                    bc_val = _safe_int(st.get("state"))
                    if bc_val is not None:
                        burn_code = bc_val
                        break

    dhw_active = False
    if burn_code is not None and (burn_code in (14, 24) or (burner_on and 10 <= burn_code <= 29)):
        dhw_active = True
    elif burner_on and burn_code != 4 and climate_attrs is not None:
        hvac_action = str(climate_attrs.get("hvac_action", "")).strip().lower()
        if hvac_action and hvac_action not in ("heating", "unknown", "unavailable", "none"):
            dhw_active = True

    burning = burner_on and not dhw_active
    s08_lockout = burn_code == 8

    flow_setpoint = safe_float(flow_num_state.get("state")) if flow_num_state else None
    if flow_setpoint is None and climate_attrs and is_flow_temp_climate_attrs(climate_attrs):
        flow_setpoint = safe_float(climate_attrs.get("temperature"))

    raw_pressure = safe_float(press_state.get("state")) if press_state else None
    # Filter negative water-pressure sensor spikes (< 0 bar is physically invalid)
    pressure_bar = raw_pressure if (raw_pressure is not None and raw_pressure >= 0.0) else None
    need_refill = False
    if refill_state and str(refill_state.get("state", "")).lower() in ("on", "true", "problem", "1"):
        need_refill = True
    elif pressure_bar is not None and pressure_bar < 0.8:
        need_refill = True

    def _read_gas_raw(eid: Optional[str]) -> Optional[float]:
        if not eid or eid not in states_map:
            return None
        return safe_float(states_map[eid].get("state"))

    def _find_numeric_gas(*keywords: str) -> Optional[float]:
        candidates: List[Tuple[int, float]] = []
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if eid_low.startswith("sensor.") and all(kw in eid_low for kw in keywords):
                val = safe_float(st.get("state"))
                if val is not None:
                    prio = 0 if "zhi_neng_wang_guan" in eid_low else (1 if _in_scope(eid_low) else 2)
                    candidates.append((prio, val))
        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0])
        return candidates[0][1]

    factor = safe_float(profile.gas_calibration_factor, 1.0)
    dhw_factor = safe_float(profile.dhw_gas_calibration_factor, 1.0)
    assert factor is not None and dhw_factor is not None
    raw_today = _read_gas_raw(ent.gas_today_sensor)
    raw_yesterday = _read_gas_raw(ent.gas_yesterday_sensor)
    raw_monthly = _read_gas_raw(ent.gas_monthly_sensor)
    raw_ch_yearly = _find_numeric_gas("central_heating", "gas_consumption", "yearly")
    eff_now = now_utc
    today_bj_raw, yesterday_bj_raw, monthly_bj_raw, raw_yesterday_for_cal = gas_service.update_ch_ledger(
        eff_now,
        raw_today,
        raw_yesterday,
        raw_monthly,
        factor,
        raw_yearly=raw_ch_yearly,
    )
    ch_yearly_bj_raw = gas_service.get_ch_yearly_raw(eff_now, raw_ch_yearly)

    def _parse_bool_sensor(substr: str) -> Optional[bool]:
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if eid_low.startswith("sensor.") and substr in eid_low and _in_scope(eid_low):
                raw = str(st.get("state", "")).strip().lower()
                if raw in ("on", "true"):
                    return True
                if raw in ("off", "false"):
                    return False
                val = safe_float(raw)
                if val is not None:
                    return val >= 1.0
        return None

    def _parse_int_sensor(*substrs: str) -> Optional[int]:
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if eid_low.startswith("sensor.") and any(sub in eid_low for sub in substrs) and _in_scope(eid_low):
                val = _safe_int(st.get("state"))
                if val is not None:
                    return val
        return None

    def _parse_binary_sensor(*substrs: str) -> Optional[bool]:
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if eid_low.startswith("binary_sensor.") and any(sub in eid_low for sub in substrs) and _in_scope(eid_low):
                raw = str(st.get("state", "")).strip().lower()
                if raw in ("on", "true"):
                    return True
                if raw in ("off", "false"):
                    return False
        return None

    def _parse_vaillant_text_sensor(*substrs: str) -> Optional[str]:
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if not eid_low.startswith("sensor.") or not _in_scope(eid_low):
                continue
            if any(sub in eid_low for sub in substrs):
                raw = str(st.get("state", "")).strip()
                if raw and raw.lower() not in ("unknown", "unavailable", "none"):
                    return raw
        return None

    def _parse_cloud_last_update() -> Optional[str]:
        """Find the vaillant_plus `last_cloud_update` / `last_update` timestamp sensor."""
        best: Optional[Tuple[int, str]] = None
        for eid, st in states_map.items():
            eid_low = eid.lower()
            if not eid_low.startswith("sensor.") or (
                "last_cloud_update" not in eid_low and "last_update" not in eid_low
            ):
                continue
            raw = str(st.get("state", "")).strip()
            if not raw or raw.lower() in ("unknown", "unavailable", "none"):
                continue
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if _in_scope(eid_low):
                prio = 0
            elif re.fullmatch(r"sensor\.(last_cloud_update|last_update)(_\d+)?", eid_low):
                prio = 1
            else:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            text = dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
            if best is None or prio < best[0]:
                best = (prio, text)
        return best[1] if best else None

    ch_burning_bin = _parse_binary_sensor("central_heating_burning")
    dhw_burning_bin = _parse_binary_sensor("domestic_hot_water_burning")
    s08_bin = _parse_binary_sensor("anti_cycling_lock")
    cloud_connected = _parse_binary_sensor("cloud_connection")
    burn_status_text = _parse_vaillant_text_sensor("boiler_status")
    cloud_last_update = _parse_cloud_last_update()
    cloud_reconnect_count = _parse_int_sensor("reconnect_count")
    ch_start_count = _parse_int_sensor("ch_start_times", "central_heating_start_count")
    ch_work_time = _parse_int_sensor("ch_work_time", "central_heating_work_time")

    if dhw_burning_bin is not None:
        dhw_active = dhw_burning_bin
    if ch_burning_bin is not None:
        burning = ch_burning_bin and not dhw_active
    if s08_bin is not None:
        s08_lockout = s08_bin

    climate_unavailable = (
        climate_state is not None
        and str(climate_state.get("state", "")).strip().lower() in ("unavailable", "unknown")
    )
    gateway_offline = bool(
        (cloud_connected is False)
        or (connection_mode != "demo" and climate_unavailable)
    )

    fan_speed = _parse_int_sensor("fan_speed")
    pump_running = _parse_bool_sensor("pump_status")
    fan_running = _parse_bool_sensor("fan_status")
    if fan_running is None and fan_speed is not None:
        fan_running = fan_speed > 0
    ebus_ok = _parse_bool_sensor("ebus_status")
    wifi_rssi = _parse_int_sensor("wi_fi_rssi", "wifi_rssi")

    boiler_fault_set: Set[str] = set()
    gateway_fault_set: Set[str] = set()
    for eid, st in states_map.items():
        eid_low = eid.lower()
        if eid_low.startswith("sensor.") and "fault_list" in eid_low and _in_scope(eid_low):
            code = _safe_int(st.get("state"))
            if code is None or code in (0, 65535):
                continue
            if "gateway_fault_list" in eid_low:
                gateway_fault_set.add(f"G.{code}")
            else:
                boiler_fault_set.add(f"F.{code}")

    wh_eid = ent.water_heater_entity if (ent.water_heater_entity and ent.water_heater_entity in states_map) else None
    if wh_eid is None:
        wh_candidates = [eid for eid in states_map if eid.lower().startswith("water_heater.")]
        wh_candidates.sort(key=lambda e: (0 if "vaillant" in e.lower() else 1, e))
        if wh_candidates:
            wh_eid = wh_candidates[0]

    wh_state = states_map.get(wh_eid) if wh_eid else None
    wh_attrs = (wh_state.get("attributes") or {}) if wh_state else {}
    dhw_mode: Optional[str] = None
    if wh_state:
        raw_wh_state = str(wh_state.get("state", "")).strip().lower()
        if raw_wh_state and raw_wh_state not in ("unknown", "unavailable", "none"):
            dhw_mode = raw_wh_state
    dhw_setpoint = safe_float(wh_attrs.get("temperature")) if wh_attrs else None
    if dhw_setpoint is None:
        for eid, st in states_map.items():
            el = eid.lower()
            if el.startswith("sensor.") and "domestic_hot_water" in el and "setpoint" in el and _in_scope(el):
                dhw_setpoint = safe_float(st.get("state"))
                if dhw_setpoint is not None:
                    break
    dhw_min_parsed = safe_float(wh_attrs.get("min_temp"))
    dhw_max_parsed = safe_float(wh_attrs.get("max_temp"))
    dhw_min_temp = dhw_min_parsed if dhw_min_parsed is not None else 35.0
    dhw_max_temp = dhw_max_parsed if dhw_max_parsed is not None else 65.0

    raw_dhw_today = _find_numeric_gas("domestic_hot_water", "gas_consumption", "today")
    raw_dhw_yesterday = _find_numeric_gas("domestic_hot_water", "gas_consumption", "yesterday")
    raw_dhw_monthly = _find_numeric_gas("domestic_hot_water", "gas_consumption", "monthly")
    raw_dhw_yearly = _find_numeric_gas("domestic_hot_water", "gas_consumption", "yearly")
    dhw_today_bj_raw, dhw_yesterday_bj_raw, dhw_monthly_bj_raw = gas_service.update_dhw_ledger(
        eff_now,
        raw_dhw_today,
        raw_dhw_yesterday,
        raw_dhw_monthly,
        raw_yearly=raw_dhw_yearly,
    )
    dhw_yearly_bj_raw = gas_service.get_dhw_yearly_raw(eff_now, raw_dhw_yearly)

    boiler = BoilerStatus(
        burning=burning,
        dhw_active=dhw_active,
        s08_lockout=s08_lockout,
        burn_status_code=burn_code,
        modulation_pct=modulation_pct,
        flow_temp=safe_float(flow_sens_state.get("state")) if flow_sens_state else None,
        return_temp=safe_float(ret_sens_state.get("state")) if ret_sens_state else None,
        pressure_bar=pressure_bar,
        need_refill_water=need_refill,
        gas_today_kwh=round(today_bj_raw * factor, 1) if today_bj_raw is not None else None,
        gas_yesterday_kwh=round(yesterday_bj_raw * factor, 1) if yesterday_bj_raw is not None else None,
        gas_monthly_kwh=round(monthly_bj_raw * factor, 1) if monthly_bj_raw is not None else None,
        gas_raw_yesterday_kwh=round(raw_yesterday_for_cal, 1) if raw_yesterday_for_cal is not None else None,
        gas_calibration_factor=round(factor, 3),
        climate_current_temp=safe_float(climate_attrs.get("current_temperature")) if climate_attrs else None,
        climate_target_temp=safe_float(climate_attrs.get("temperature")) if climate_attrs else None,
        climate_hvac_action=str(climate_attrs.get("hvac_action")) if climate_attrs and climate_attrs.get("hvac_action") else None,
        flow_setpoint=flow_setpoint,
        heating_curve=safe_float(curve_num_state.get("state")) if curve_num_state else None,
        pump_running=pump_running,
        fan_running=fan_running,
        fan_speed=fan_speed,
        ebus_ok=ebus_ok,
        wifi_rssi=wifi_rssi,
        boiler_faults=sorted(boiler_fault_set),
        gateway_faults=sorted(gateway_fault_set),
        water_heater_entity=wh_eid,
        dhw_mode=dhw_mode,
        dhw_setpoint=dhw_setpoint,
        dhw_min_temp=dhw_min_temp,
        dhw_max_temp=dhw_max_temp,
        gas_yearly_kwh=round(ch_yearly_bj_raw * factor, 1) if ch_yearly_bj_raw is not None else None,
        dhw_gas_today_kwh=round(dhw_today_bj_raw * dhw_factor, 1) if dhw_today_bj_raw is not None else None,
        dhw_gas_yesterday_kwh=round(dhw_yesterday_bj_raw * dhw_factor, 1) if dhw_yesterday_bj_raw is not None else None,
        dhw_gas_monthly_kwh=round(dhw_monthly_bj_raw * dhw_factor, 1) if dhw_monthly_bj_raw is not None else None,
        dhw_gas_yearly_kwh=round(dhw_yearly_bj_raw * dhw_factor, 1) if dhw_yearly_bj_raw is not None else None,
        dhw_gas_calibration_factor=round(dhw_factor, 3),
        burn_status_text=burn_status_text,
        cloud_connected=cloud_connected,
        cloud_last_update=cloud_last_update,
        cloud_reconnect_count=cloud_reconnect_count,
        gateway_offline=gateway_offline,
        ch_start_count=ch_start_count,
        ch_work_time=ch_work_time,
    )
    return boiler, climate_attrs
