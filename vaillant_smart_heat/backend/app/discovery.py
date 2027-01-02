"""Automatic Home Assistant entity scanner for Vaillant boilers and room sensors."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    DiscoveredEntities,
    DiscoveredRoomCandidate,
    EntityBinding,
    EntityCandidate,
    ResolvedDriverMode,
    RoomSensorConfig,
)
from .numerics import safe_float as _safe_float


VAILLANT_KEYWORDS = (
    "vaillant",
    "vsmart",
    "myvaillant",
    "familyconnect",
    "zhi_neng_wang_guan",
    "ebusd",
    "威能",
    "锅炉",
    "采暖",
    "暖气",
    "地暖",
)
FLOW_KEYWORDS = (
    "flow_temp",
    "flow temperature",
    "出水",
    "供水",
    "采暖水温",
    "vorlauf",
    "heating_flow",
    "desired_flow",
)
RETURN_KEYWORDS = (
    "return_flow",
    "return_temp",
    "return temperature",
    "回水",
    "ruecklauf",
    "rücklauf",
)
CURVE_KEYWORDS = ("heating_curve", "curve", "slope", "补偿曲线", "采暖曲线", "斜率", "heizkurve")
FLAME_KEYWORDS = (
    "flame",
    "burner",
    "modulation",
    "火力",
    "火焰",
    "燃烧",
    "点火",
    "burn_status",
    "heating_active",
    "binary_sensor.heating",
)
PRESSURE_KEYWORDS = ("pressure", "水压", "bar")
OUTDOOR_KEYWORDS = ("outdoor", "outside", "exterior", "室外", "aussen", "außen")
REFILL_KEYWORDS = ("refill", "加水", "补水", "low_pressure", "water_shortage")
DHW_EXCLUDE = ("domestic_hot_water", "dhw", "hot_water", "生活热水", "热水")
EXCLUDE_ROOM_TEMP_KEYWORDS = (
    "outdoor",
    "outside",
    "exterior",
    "室外",
    "flow",
    "return",
    "出水",
    "回水",
    "采暖水温",
    "boiler",
    "锅炉",
    "cpu",
    "processor",
    "gpu",
    "disk",
    "ssd",
    "battery",
    "电池",
    "芯片",
    "router",
    "路由器",
    "water_heater",
    "dhw",
    "hot_water",
    "热水",
    "生活热水",
    # 3D printers, AC internal probes, smart plugs, purifiers, boiler setpoints
    "nozzle",
    "_bed_",
    "heatbed",
    "chamber",
    "ams",
    "drying",
    "h2d",
    "热床",
    "喷嘴",
    "打印仓",
    "干燥",
    "pipe",
    "coil",
    "module",
    "管温",
    "铜管",
    "压缩机",
    "开关",
    "插座",
    "净水器",
    "setpoint",
    "limitation",
    "water_tank",
    "设定",
    "设置",
    "下限",
    "上限",
    "水箱",
    "familyconnect",
    "空调",
    "浴霸",
    "水温",
    "冰箱",
    "体感",
    "露点",
    "烤箱",
    "猫砂",
)
FAN_EXCLUDE_KEYWORDS = (
    "purifier",
    "空气净化",
    "净化器",
    "fresh_air",
    "新风",
    "bath_heater",
    "浴霸",
    "dehumidifier",
    "除湿",
    "humidifier",
    "加湿",
    "air_conditioner",
    "空调",
    "exhaust",
    "排风",
    "换气",
    "油烟机",
    "range_hood",
)
FAN_SWITCH_EXCLUDE_KEYWORDS = (
    "buzzer",
    "alarm",
    "led",
    "indicator",
    "light",
    "child_lock",
    "童锁",
    "提示音",
    "指示灯",
    "灯光",
    "oscillat",
    "摇头",
    "摆头",
    "ion",
    "负离子",
    "screen",
    "屏幕",
    "sleep",
    "睡眠",
    "physical_controls_locked",
    "物理控制锁",
    "充电保护",
    "循环任务",
    "倒计时",
    "countdown",
    "功率限制",
    "power_limit",
    "过度用电",
    "overload",
    "用电提醒",
    "status_p_",
)
FAN_SWITCH_INCLUDE_KEYWORDS = (
    "fan",
    "风扇",
    "暖气",
    "radiator",
    "plug",
    "插座",
    "socket",
    "booster",
    "增效",
)


def _text_blob(state: Dict[str, Any]) -> str:
    eid = str(state.get("entity_id", "")).lower()
    attrs = state.get("attributes") or {}
    fname = str(attrs.get("friendly_name", "")).lower()
    return f"{eid} {fname}"


def _contains_any(text: str, keywords: Tuple[str, ...]) -> bool:
    return any(k in text for k in keywords)


def _is_flow_temp_climate(cand: EntityCandidate) -> bool:
    """Detect boiler climate entities that directly control flow water temp (e.g. 30..75°C)."""
    if cand.max_value is not None and cand.max_value >= 55.0:
        if cand.min_value is None or cand.min_value >= 20.0:
            return True
    blob = f"{cand.entity_id} {cand.friendly_name}".lower()
    return ("familyconnect" in blob or "zhi_neng_wang_guan" in blob) and "热水" not in blob


def _to_candidate(state: Dict[str, Any], score: int = 0) -> EntityCandidate:
    attrs = state.get("attributes") or {}
    return EntityCandidate(
        entity_id=str(state.get("entity_id", "")),
        friendly_name=str(attrs.get("friendly_name") or state.get("entity_id", "")),
        state=str(state.get("state", "")),
        unit=attrs.get("unit_of_measurement"),
        device_class=attrs.get("device_class"),
        min_value=_safe_float(attrs.get("min") if "min" in attrs else attrs.get("min_temp")),
        max_value=_safe_float(attrs.get("max") if "max" in attrs else attrs.get("max_temp")),
        step=_safe_float(
            attrs.get("step")
            if "step" in attrs
            else (attrs.get("target_temp_step") if "target_temp_step" in attrs else attrs.get("percentage_step"))
        ),
        attributes={
            k: attrs[k]
            for k in (
                "hvac_action",
                "hvac_modes",
                "current_temperature",
                "temperature",
                "min_temp",
                "max_temp",
                "target_temp_step",
                "percentage",
                "percentage_step",
                "supported_features",
                "preset_modes",
                "preset_mode",
            )
            if k in attrs
        },
        score=score,
    )


def _miot_device_key(entity_id: str) -> str:
    """Normalize entity_id (including Xiaomi MIoT _p_x_y suffixes) into a device key."""
    base = entity_id.split(".", 1)[-1].lower()
    base = re.sub(r"_p_\d+_\d+$", "", base)
    for token in (
        "_relative_humidity",
        "_temperature",
        "_humidity",
        "_battery_level",
        "_battery",
        "_temp",
        "_humi",
        "_wen_du",
        "_shi_du",
        "_dian_liang",
        "_dian_chi",
    ):
        base = base.replace(token, "")
    return re.sub(r"[^a-zA-Z0-9_]+", "_", base).strip("_") or "room"


def _extract_room_base_name(entity_id: str, friendly_name: str) -> Tuple[str, str]:
    """Derive clean room ID and Chinese/human display name from sensor entity."""
    clean_name = friendly_name
    for suffix in (
        "温湿度传感器",
        "环境参数",
        "室内温度",
        "相对湿度",
        "温湿度计",
        "传感器",
        "温度",
        "湿度",
        "Temperature",
        "Humidity",
        "temperature",
        "humidity",
    ):
        clean_name = clean_name.replace(suffix, "")
    clean_name = re.sub(r"[\s_-]+", " ", clean_name).strip() or friendly_name
    room_id = _miot_device_key(entity_id)
    return room_id, clean_name


def scan_entities(states: List[Dict[str, Any]]) -> DiscoveredEntities:
    """Scan HA state snapshot and classify Vaillant boiler + room sensors."""
    climates: List[EntityCandidate] = []
    flow_temp_numbers: List[EntityCandidate] = []
    heating_curve_numbers: List[EntityCandidate] = []
    flow_temp_sensors: List[EntityCandidate] = []
    return_temp_sensors: List[EntityCandidate] = []
    flame_sensors: List[EntityCandidate] = []
    pressure_sensors: List[EntityCandidate] = []
    outdoor_temp_sensors: List[EntityCandidate] = []
    weather_entities: List[EntityCandidate] = []
    gas_today_sensors: List[EntityCandidate] = []
    gas_yesterday_sensors: List[EntityCandidate] = []
    gas_monthly_sensors: List[EntityCandidate] = []
    boiler_refill_sensors: List[EntityCandidate] = []
    room_temp_sensors: List[EntityCandidate] = []
    room_humidity_sensors: List[EntityCandidate] = []
    room_battery_sensors: List[EntityCandidate] = []
    occupancy_candidates: List[EntityCandidate] = []
    illuminance_candidates: List[EntityCandidate] = []
    fan_candidates: List[EntityCandidate] = []

    for st in states:
        eid = str(st.get("entity_id", ""))
        domain = eid.split(".", 1)[0] if "." in eid else ""
        attrs = st.get("attributes") or {}
        blob = _text_blob(st)
        unit = str(attrs.get("unit_of_measurement", ""))
        dclass = str(attrs.get("device_class", ""))
        is_vaillant = _contains_any(blob, VAILLANT_KEYWORDS)

        if domain == "climate":
            score = 50 + (45 if is_vaillant else 0)
            max_t = _safe_float(attrs.get("max_temp"))
            if max_t is not None and max_t >= 55.0:
                score += 15
            if "dhw" in blob or "hot_water" in blob or "生活热水" in blob or "浴霸" in blob or "空调" in blob:
                score -= 60
            climates.append(_to_candidate(st, score))

        elif domain == "number":
            min_v = _safe_float(attrs.get("min"))
            max_v = _safe_float(attrs.get("max"))
            if _contains_any(blob, CURVE_KEYWORDS) or (max_v is not None and max_v <= 5.0 and is_vaillant):
                score = 60 + (30 if is_vaillant else 0)
                if "experimental" in blob or "实验" in blob:
                    score -= 15
                heating_curve_numbers.append(_to_candidate(st, score))
            elif _contains_any(blob, FLOW_KEYWORDS) or (
                unit in ("°C", "℃") and min_v is not None and max_v is not None and 15 <= min_v <= 45 and 50 <= max_v <= 90
            ):
                if "dhw" not in blob and "生活热水" not in blob:
                    score = 70 + (30 if is_vaillant else 0)
                    flow_temp_numbers.append(_to_candidate(st, score))

        elif domain == "weather":
            score = 80 if eid in ("weather.home", "weather.unknown") else 60
            weather_entities.append(_to_candidate(st, score))

        elif domain == "binary_sensor":
            if _contains_any(blob, REFILL_KEYWORDS):
                score = 90 if ("boiler" in blob or is_vaillant) else 60
                boiler_refill_sensors.append(_to_candidate(st, score))
            elif eid == "binary_sensor.heating" or _contains_any(blob, FLAME_KEYWORDS) or (is_vaillant and dclass == "heat"):
                score = 85 if eid == "binary_sensor.heating" else 65 + (25 if is_vaillant else 0)
                if "tank" in blob or "热水" in blob or "domestic_hot_water" in blob or "dhw" in blob:
                    score -= 50
                flame_sensors.append(_to_candidate(st, score))
            elif dclass in ("occupancy", "presence") or any(k in blob for k in ("occupied", "家中有人", "在家里", "home_occupied")):
                occupancy_candidates.append(_to_candidate(st, 75))

        elif domain in ("input_boolean", "person", "zone"):
            if domain == "zone" and eid != "zone.home":
                continue
            score = 90 if (domain == "input_boolean" and any(k in blob for k in ("home", "occupied", "在家", "有人", "离家"))) else (
                85 if domain in ("zone", "person") else 65
            )
            occupancy_candidates.append(_to_candidate(st, score))

        elif domain == "sensor":
            if _contains_any(blob, PRESSURE_KEYWORDS) or dclass == "pressure":
                score = 50 + (40 if is_vaillant else 0)
                pressure_sensors.append(_to_candidate(st, score))
            elif (
                (dclass in ("energy", "gas") or unit.lower() in ("kwh", "wh", "m³", "m3", "mj"))
                and not _contains_any(blob, DHW_EXCLUDE)
                and (
                    _safe_float(st.get("state")) is not None
                    or str(st.get("state", "")).strip().lower() in ("unavailable", "unknown")
                )
                and ("gas" in blob or "燃气" in blob or "energy" in blob or "消耗" in blob)
            ):
                is_unavail_gas = _safe_float(st.get("state")) is None
                score = 70 + (25 if ("central_heating" in blob or "采暖" in blob) else 0) + (10 if is_vaillant else 0)
                if is_unavail_gas:
                    score -= 40
                if "today" in blob or "今日" in blob:
                    gas_today_sensors.append(_to_candidate(st, score))
                elif "yesterday" in blob or "昨日" in blob:
                    gas_yesterday_sensors.append(_to_candidate(st, score))
                elif "monthly" in blob or "本月" in blob:
                    gas_monthly_sensors.append(_to_candidate(st, score))
            elif dclass == "battery" or (("battery" in blob or "电量" in blob or "电池" in blob) and unit == "%"):
                room_battery_sensors.append(_to_candidate(st, 80))
            elif (
                dclass == "illuminance"
                or unit.lower() in ("lx", "lux")
                or "illuminat" in blob
                or "光照" in blob
            ):
                score = (
                    90
                    if any(k in blob for k in ("xiaomi", "小米", "occupy", "存在", "人在"))
                    else (75 if dclass == "illuminance" else 60)
                )
                illuminance_candidates.append(_to_candidate(st, score))
            elif _contains_any(blob, FLAME_KEYWORDS) and unit in ("%", "kW", "W", ""):
                # Prefer burner modulation % over raw eBUS status integers
                if unit == "%" or "modulation" in blob or "火力" in blob:
                    score = 95
                elif "burn_status" in blob:
                    score = 45
                else:
                    score = 50 + (25 if is_vaillant else 0)
                flame_sensors.append(_to_candidate(st, score))
            elif dclass == "humidity" or (
                unit == "%" and _contains_any(blob, ("humidity", "humi", "relative_humidity", "湿度", "shi_du"))
            ):
                if not _contains_any(blob, EXCLUDE_ROOM_TEMP_KEYWORDS):
                    score = 65 if ("xiaomi" in blob or "aqara" in blob or "miaomiaoc" in blob or "小米" in blob) else 45
                    room_humidity_sensors.append(_to_candidate(st, score))
            elif dclass == "temperature" or unit in ("°C", "℃"):
                if _contains_any(blob, OUTDOOR_KEYWORDS):
                    score = 95 if eid == "sensor.outdoor_temperature" else 60 + (30 if is_vaillant else 0)
                    if "空调" in blob or "_outdoor_temp_p_" in eid:
                        score -= 40
                    outdoor_temp_sensors.append(_to_candidate(st, score))
                elif _contains_any(blob, RETURN_KEYWORDS):
                    score = 80 + (20 if is_vaillant else 0)
                    return_temp_sensors.append(_to_candidate(st, score))
                elif _contains_any(blob, FLOW_KEYWORDS) and "dhw" not in blob:
                    score = 75 + (20 if is_vaillant else 0)
                    if any(k in blob for k in ("setpoint", "设置", "设定", "limitation", "上限", "下限")):
                        score -= 60
                    flow_temp_sensors.append(_to_candidate(st, score))
                elif not _contains_any(blob, EXCLUDE_ROOM_TEMP_KEYWORDS):
                    if any(k in blob for k in ("miaomiaoc", "aqara", "lumi", "温湿度计", "xiaomi", "小米")):
                        score = 85
                    elif "zhimi" in blob or "空气净化器" in blob:
                        score = 75
                    else:
                        score = 50
                    room_temp_sensors.append(_to_candidate(st, score))

        if domain == "fan":
            if not _contains_any(blob, FAN_EXCLUDE_KEYWORDS):
                score = (
                    90
                    if any(k in blob for k in ("zhimi", "xiaomi", "dmaker", "风扇", "radiator", "暖气"))
                    else 75
                )
                if "percentage_step" in attrs:
                    score += 5
                fan_candidates.append(_to_candidate(st, score))
        elif domain in ("switch", "input_boolean"):
            if (
                not _contains_any(blob, FAN_EXCLUDE_KEYWORDS)
                and not _contains_any(blob, FAN_SWITCH_EXCLUDE_KEYWORDS)
                and _contains_any(blob, FAN_SWITCH_INCLUDE_KEYWORDS)
            ):
                score = 55 if any(k in blob for k in ("fan", "风扇", "暖气", "radiator", "booster", "增效")) else 40
                fan_candidates.append(_to_candidate(st, score))

    for bucket in (
        climates,
        flow_temp_numbers,
        heating_curve_numbers,
        flow_temp_sensors,
        return_temp_sensors,
        flame_sensors,
        pressure_sensors,
        outdoor_temp_sensors,
        weather_entities,
        gas_today_sensors,
        gas_yesterday_sensors,
        gas_monthly_sensors,
        boiler_refill_sensors,
        room_temp_sensors,
        room_humidity_sensors,
        room_battery_sensors,
        occupancy_candidates,
        illuminance_candidates,
        fan_candidates,
    ):
        bucket.sort(key=lambda c: c.score, reverse=True)

    # Determine best driver mode
    top_climate = climates[0] if climates else None
    if flow_temp_numbers:
        resolved_mode: ResolvedDriverMode = "flow_temp"
        reason = f"检测到可写采暖出水温度实体 ({flow_temp_numbers[0].entity_id})，推荐「Mode A：出水温度直控」，最精准省气。"
    elif top_climate and _is_flow_temp_climate(top_climate):
        resolved_mode = "flow_temp"
        reason = (
            f"检测到锅炉采暖出水控制温控器 ({top_climate.entity_id}，范围 "
            f"{top_climate.min_value or 30}~{top_climate.max_value or 75}°C)，自动启用「Mode A：出水温度直控」。"
        )
    elif heating_curve_numbers and climates:
        resolved_mode = "heating_curve"
        reason = f"检测到气候补偿斜率 ({heating_curve_numbers[0].entity_id}) 与温控器，推荐「Mode B：动态补偿曲线调优」。"
    else:
        resolved_mode = "setpoint_offset"
        reason = "未发现直接出水温度或曲线可写实体，自动采用「Mode C：虚拟室温偏置引导」，100% 兼容威能原厂网关。"

    # Auto-pair room temp, humidity, and battery sensors (supporting MIoT suffixes)
    hum_by_key: Dict[str, EntityCandidate] = {}
    for h in room_humidity_sensors:
        hum_by_key[_miot_device_key(h.entity_id)] = h

    bat_by_key: Dict[str, EntityCandidate] = {}
    for b in room_battery_sensors:
        bat_by_key[_miot_device_key(b.entity_id)] = b

    suggested_rooms: List[DiscoveredRoomCandidate] = []
    bound_rooms: List[RoomSensorConfig] = []
    used_room_ids: set = set()
    total_rooms = max(1, len(room_temp_sensors))
    even_weight = round(1.0 / total_rooms, 2)

    for t in room_temp_sensors:
        base_rid, cname = _extract_room_base_name(t.entity_id, t.friendly_name)
        matched_hum = hum_by_key.get(base_rid)
        if matched_hum is None:
            prefix = t.entity_id.rsplit("_", 1)[0]
            for h in room_humidity_sensors:
                if h.entity_id.startswith(prefix):
                    matched_hum = h
                    break
        matched_bat = bat_by_key.get(base_rid)
        if matched_bat is None:
            prefix = t.entity_id.rsplit("_", 1)[0]
            for b in room_battery_sensors:
                if b.entity_id.startswith(prefix):
                    matched_bat = b
                    break
        rid = base_rid
        if rid in used_room_ids:
            suffix = 2
            while f"{base_rid}_{suffix}" in used_room_ids:
                suffix += 1
            rid = f"{base_rid}_{suffix}"
        used_room_ids.add(rid)
        suggested_rooms.append(
            DiscoveredRoomCandidate(
                id=rid,
                name=cname,
                temp_entity=t.entity_id,
                humidity_entity=matched_hum.entity_id if matched_hum else None,
                battery_entity=matched_bat.entity_id if matched_bat else None,
                current_temp=_safe_float(t.state),
                current_humidity=_safe_float(matched_hum.state) if matched_hum else None,
                battery_pct=_safe_float(matched_bat.state) if matched_bat else None,
            )
        )
        bound_rooms.append(
            RoomSensorConfig(
                id=rid,
                name=cname,
                temp_entity=t.entity_id,
                humidity_entity=matched_hum.entity_id if matched_hum else None,
                battery_entity=matched_bat.entity_id if matched_bat else None,
                default_weight=even_weight,
                enabled=True,
            )
        )

    suggested_binding = EntityBinding(
        climate_entity=climates[0].entity_id if climates else None,
        flow_temp_number=flow_temp_numbers[0].entity_id if flow_temp_numbers else None,
        heating_curve_number=heating_curve_numbers[0].entity_id if heating_curve_numbers else None,
        flow_temp_sensor=flow_temp_sensors[0].entity_id if flow_temp_sensors else None,
        return_temp_sensor=return_temp_sensors[0].entity_id if return_temp_sensors else None,
        flame_sensor=flame_sensors[0].entity_id if flame_sensors else None,
        pressure_sensor=pressure_sensors[0].entity_id if pressure_sensors else None,
        outdoor_temp_sensor=None if weather_entities else (outdoor_temp_sensors[0].entity_id if outdoor_temp_sensors else None),
        weather_entity=weather_entities[0].entity_id if weather_entities else None,
        gas_today_sensor=gas_today_sensors[0].entity_id if gas_today_sensors else None,
        gas_yesterday_sensor=gas_yesterday_sensors[0].entity_id if gas_yesterday_sensors else None,
        gas_monthly_sensor=gas_monthly_sensors[0].entity_id if gas_monthly_sensors else None,
        boiler_refill_sensor=boiler_refill_sensors[0].entity_id if boiler_refill_sensors else None,
        driver_mode="auto",
        rooms=bound_rooms,
    )

    return DiscoveredEntities(
        total_states=len(states),
        resolved_driver_mode=resolved_mode,
        driver_mode_reason=reason,
        climates=climates,
        flow_temp_numbers=flow_temp_numbers,
        heating_curve_numbers=heating_curve_numbers,
        flow_temp_sensors=flow_temp_sensors,
        return_temp_sensors=return_temp_sensors,
        flame_sensors=flame_sensors,
        pressure_sensors=pressure_sensors,
        outdoor_temp_sensors=outdoor_temp_sensors,
        weather_entities=weather_entities,
        gas_today_sensors=gas_today_sensors,
        gas_yesterday_sensors=gas_yesterday_sensors,
        gas_monthly_sensors=gas_monthly_sensors,
        boiler_refill_sensors=boiler_refill_sensors,
        room_temp_sensors=room_temp_sensors,
        room_humidity_sensors=room_humidity_sensors,
        occupancy_candidates=occupancy_candidates,
        illuminance_candidates=illuminance_candidates,
        fan_candidates=fan_candidates,
        suggested_binding=suggested_binding,
        suggested_rooms=suggested_rooms,
    )
