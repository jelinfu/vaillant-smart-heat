"""Tests for automatic HA entity discovery across Vaillant driver modes."""

from __future__ import annotations

from app.discovery import scan_entities


def test_discovery_mode_a_flow_temp():
    states = [
        {
            "entity_id": "climate.vaillant_heating",
            "state": "heat",
            "attributes": {"friendly_name": "威能供暖", "current_temperature": 21.0},
        },
        {
            "entity_id": "number.vaillant_flow_temperature",
            "state": "45",
            "attributes": {"friendly_name": "威能采暖出水温度", "unit_of_measurement": "°C", "min": 30, "max": 70},
        },
        {
            "entity_id": "sensor.xiaomi_living_temperature",
            "state": "20.8",
            "attributes": {"friendly_name": "客厅温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.xiaomi_living_humidity",
            "state": "45",
            "attributes": {"friendly_name": "客厅湿度", "device_class": "humidity", "unit_of_measurement": "%"},
        },
        {
            "entity_id": "sensor.vaillant_outdoor_temp",
            "state": "3.5",
            "attributes": {"friendly_name": "室外温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.mac_cpu_temperature",
            "state": "55.0",
            "attributes": {"friendly_name": "CPU温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
    ]
    res = scan_entities(states)
    assert res.resolved_driver_mode == "flow_temp"
    assert res.suggested_binding.flow_temp_number == "number.vaillant_flow_temperature"
    assert res.suggested_binding.outdoor_temp_sensor == "sensor.vaillant_outdoor_temp"
    assert len(res.suggested_rooms) == 1
    assert res.suggested_rooms[0].temp_entity == "sensor.xiaomi_living_temperature"
    assert res.suggested_rooms[0].humidity_entity == "sensor.xiaomi_living_humidity"


def test_discovery_mode_b_heating_curve():
    states = [
        {
            "entity_id": "climate.myvaillant_zone_1",
            "state": "auto",
            "attributes": {"friendly_name": "myVAILLANT 暖气", "current_temperature": 20.0},
        },
        {
            "entity_id": "number.myvaillant_heating_curve",
            "state": "1.2",
            "attributes": {"friendly_name": "采暖补偿曲线", "min": 0.2, "max": 3.0},
        },
    ]
    res = scan_entities(states)
    assert res.resolved_driver_mode == "heating_curve"
    assert res.suggested_binding.heating_curve_number == "number.myvaillant_heating_curve"


def test_discovery_mode_c_setpoint_fallback():
    states = [
        {
            "entity_id": "climate.vaillant_wennuanjia",
            "state": "heat",
            "attributes": {"friendly_name": "威能温暖家采暖", "current_temperature": 22.0, "temperature": 21.0},
        },
        {
            "entity_id": "sensor.aqara_bedroom_temperature",
            "state": "19.2",
            "attributes": {"friendly_name": "主卧温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
    ]
    res = scan_entities(states)
    assert res.resolved_driver_mode == "setpoint_offset"
    assert res.suggested_binding.climate_entity == "climate.vaillant_wennuanjia"
    assert len(res.suggested_rooms) == 1


def test_discovery_vaillant_plus_familyconnect_and_miot_pairing():
    states = [
        {
            "entity_id": "climate.zhi_neng_wang_guan",
            "state": "heat",
            "attributes": {
                "friendly_name": "familyCONNECT 供暖",
                "min_temp": 30,
                "max_temp": 75,
                "target_temp_step": 0.5,
                "current_temperature": 22,
                "temperature": 33.5,
                "hvac_action": "idle",
            },
        },
        {
            "entity_id": "sensor.flow_temperature_setpoint",
            "state": "33.5",
            "attributes": {"friendly_name": "采暖水温设置温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.flow_temperature",
            "state": "22",
            "attributes": {"friendly_name": "采暖水温", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.return_flow_temperature",
            "state": "22",
            "attributes": {"friendly_name": "回水水温", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.zhi_neng_wang_guan_burn_status",
            "state": "7",
            "attributes": {"friendly_name": "familyCONNECT 燃烧状态"},
        },
        {
            "entity_id": "sensor.familyconnect_burner_modulation",
            "state": "0",
            "attributes": {"friendly_name": "familyCONNECT 燃烧器火力", "unit_of_measurement": "%"},
        },
        {
            "entity_id": "sensor.outdoor_temperature",
            "state": "19",
            "attributes": {"friendly_name": "室外温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.xiaomi_cn_931429094_h39h00_outdoor_temp_p_12_7",
            "state": "19.6",
            "attributes": {"friendly_name": "空调 室外环境温度", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_temperature_p_2_1",
            "state": "19.1",
            "attributes": {"friendly_name": "卧室温湿度计 温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_relative_humidity_p_2_2",
            "state": "73.6",
            "attributes": {"friendly_name": "卧室温湿度计 湿度", "device_class": "humidity", "unit_of_measurement": "%"},
        },
        {
            "entity_id": "sensor.ci_wo_j_s_h2d_nozzle_temperature",
            "state": "28",
            "attributes": {"friendly_name": "J's H2D 喷嘴温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
    ]
    res = scan_entities(states)
    assert res.resolved_driver_mode == "flow_temp"
    assert res.suggested_binding.climate_entity == "climate.zhi_neng_wang_guan"
    assert res.suggested_binding.flow_temp_sensor == "sensor.flow_temperature"
    assert res.suggested_binding.return_temp_sensor == "sensor.return_flow_temperature"
    assert res.suggested_binding.flame_sensor == "sensor.familyconnect_burner_modulation"
    assert res.suggested_binding.outdoor_temp_sensor == "sensor.outdoor_temperature"
    assert len(res.suggested_rooms) == 1
    assert res.suggested_rooms[0].temp_entity == "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_temperature_p_2_1"
    assert res.suggested_rooms[0].humidity_entity == "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_relative_humidity_p_2_2"


def test_discovery_vaillant_gas_refill_and_xiaomi_battery():
    states = [
        {
            "entity_id": "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_today_raw",
            "state": "82.345",
            "attributes": {"friendly_name": "familyCONNECT 采暖今日燃气消耗", "unit_of_measurement": "kWh", "device_class": "energy"},
        },
        {
            "entity_id": "sensor.familyconnect_central_heating_gas_consumption_today_raw",
            "state": "60bf9048",
            "attributes": {"friendly_name": "familyCONNECT 采暖今日燃气消耗（原始值）"},
        },
        {
            "entity_id": "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_yesterday_raw",
            "state": "406.06",
            "attributes": {"friendly_name": "familyCONNECT 采暖昨日燃气消耗", "unit_of_measurement": "kWh", "device_class": "energy"},
        },
        {
            "entity_id": "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_monthly_raw",
            "state": "2055.8",
            "attributes": {"friendly_name": "familyCONNECT 采暖本月燃气消耗", "unit_of_measurement": "kWh", "device_class": "energy"},
        },
        {
            "entity_id": "sensor.zhi_neng_wang_guan_domestic_hot_water_gas_consumption_today_raw",
            "state": "2.5",
            "attributes": {"friendly_name": "familyCONNECT 热水今日燃气消耗", "unit_of_measurement": "kWh", "device_class": "energy"},
        },
        {
            "entity_id": "binary_sensor.boiler_need_refill_water",
            "state": "off",
            "attributes": {"friendly_name": "锅炉需要加水", "device_class": "problem"},
        },
        {
            "entity_id": "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_temperature_p_2_1",
            "state": "19.5",
            "attributes": {"friendly_name": "卧室温湿度计 温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_relative_humidity_p_2_2",
            "state": "62.0",
            "attributes": {"friendly_name": "卧室温湿度计 湿度", "device_class": "humidity", "unit_of_measurement": "%"},
        },
        {
            "entity_id": "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_battery_level_p_3_1",
            "state": "12",
            "attributes": {"friendly_name": "卧室温湿度计 电池电量", "device_class": "battery", "unit_of_measurement": "%"},
        },
    ]
    res = scan_entities(states)
    assert res.suggested_binding.gas_today_sensor == "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_today_raw"
    assert res.suggested_binding.gas_yesterday_sensor == "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_yesterday_raw"
    assert res.suggested_binding.gas_monthly_sensor == "sensor.zhi_neng_wang_guan_central_heating_gas_consumption_monthly_raw"
    assert res.suggested_binding.boiler_refill_sensor == "binary_sensor.boiler_need_refill_water"
    assert len(res.room_humidity_sensors) == 1  # battery did not pollute humidity list!
    assert len(res.suggested_rooms) == 1
    assert res.suggested_rooms[0].battery_entity == "sensor.miaomiaoc_cn_blt_3_1jhu8ok98k401_t2_battery_level_p_3_1"
    assert res.suggested_rooms[0].battery_pct == 12.0


def test_discovery_prefers_weather_entity_over_lagged_outdoor_sensor():
    states = [
        {
            "entity_id": "weather.unknown",
            "state": "clear-night",
            "attributes": {"friendly_name": "🏠", "temperature": 17.0},
        },
        {
            "entity_id": "sensor.outdoor_temperature",
            "state": "19.0",
            "attributes": {"friendly_name": "室外温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
    ]
    res = scan_entities(states)
    assert res.suggested_binding.weather_entity == "weather.unknown"
    assert res.suggested_binding.outdoor_temp_sensor is None
    assert len(res.outdoor_temp_sensors) == 1


def test_discovery_penalizes_dhw_binary_burning_and_experimental_curve():
    states = [
        {
            "entity_id": "climate.zhi_neng_wang_guan",
            "state": "heat",
            "attributes": {"friendly_name": "familyCONNECT 供暖", "min_temp": 30, "max_temp": 75},
        },
        {
            "entity_id": "binary_sensor.familyconnect_domestic_hot_water_burning",
            "state": "off",
            "attributes": {"friendly_name": "生活热水燃烧中", "device_class": "running"},
        },
        {
            "entity_id": "binary_sensor.familyconnect_central_heating_burning",
            "state": "off",
            "attributes": {"friendly_name": "采暖燃烧中", "device_class": "running"},
        },
        {
            "entity_id": "number.familyconnect_heating_curve_setting_experimental",
            "state": "1.2",
            "attributes": {"friendly_name": "采暖曲线设定（实验性）", "min": 0.2, "max": 4.0},
        },
        {
            "entity_id": "number.vaillant_heating_curve",
            "state": "1.2",
            "attributes": {"friendly_name": "威能采暖曲线", "min": 0.2, "max": 4.0},
        },
    ]
    res = scan_entities(states)
    flame_scores = {c.entity_id: c.score for c in res.flame_sensors}
    assert flame_scores["binary_sensor.familyconnect_central_heating_burning"] > flame_scores[
        "binary_sensor.familyconnect_domestic_hot_water_burning"
    ]
    curve_scores = {c.entity_id: c.score for c in res.heating_curve_numbers}
    assert curve_scores["number.vaillant_heating_curve"] > curve_scores[
        "number.familyconnect_heating_curve_setting_experimental"
    ]


def test_discovery_pairs_aqara_matter_pinyin_suffixes():
    states = [
        {
            "entity_id": "sensor.aqara_tvoc_air_quality_monitor_wen_du",
            "state": "20.24",
            "attributes": {"friendly_name": "Aqara TVOC Air Quality Monitor 温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.aqara_tvoc_air_quality_monitor_shi_du",
            "state": "52.88",
            "attributes": {"friendly_name": "Aqara TVOC Air Quality Monitor 湿度", "device_class": "humidity", "unit_of_measurement": "%"},
        },
        {
            "entity_id": "sensor.aqara_temp_humidity_sensor_wen_du",
            "state": "21.83",
            "attributes": {"friendly_name": "Aqara Temp/Humidity Sensor 温度", "device_class": "temperature", "unit_of_measurement": "°C"},
        },
        {
            "entity_id": "sensor.aqara_temp_humidity_sensor_shi_du",
            "state": "55.21",
            "attributes": {"friendly_name": "Aqara Temp/Humidity Sensor 湿度", "device_class": "humidity", "unit_of_measurement": "%"},
        },
    ]
    res = scan_entities(states)
    assert len(res.suggested_rooms) == 2
    by_temp = {r.temp_entity: r for r in res.suggested_rooms}
    assert by_temp["sensor.aqara_tvoc_air_quality_monitor_wen_du"].humidity_entity == "sensor.aqara_tvoc_air_quality_monitor_shi_du"
    assert by_temp["sensor.aqara_temp_humidity_sensor_wen_du"].humidity_entity == "sensor.aqara_temp_humidity_sensor_shi_du"



