"""Home Assistant REST/WebSocket client and realistic physics DemoSimulator."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import math
import os
import random
import socket
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import aiohttp

from .clock import BEIJING_TZ, Clock, SystemClock
from .models import HAConfig

logger = logging.getLogger("smartheat.ha_client")


def is_supervisor_env() -> bool:
    """Detect whether running inside Home Assistant OS Supervisor."""
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def preferred_socket_family(url: str) -> int:
    """Prefer IPv4 for mDNS/hostnames to avoid unreachable IPv6 ULA routes on macOS/VMs."""
    host = (urlparse(url).hostname or "").strip()
    return socket.AF_INET6 if ":" in host else socket.AF_INET


class DemoSimulator:
    """Physics-based virtual home with Vaillant boiler and Xiaomi/Aqara sensors."""

    def __init__(self, clock: Optional[Clock] = None) -> None:
        self.clock: Clock = clock or SystemClock()
        self.rng = random.Random(42)
        self.flow_setpoint = 68.0
        self.heating_curve = 1.10
        self.climate_target = 20.8
        self.hvac_mode = "heat"
        self.dhw_mode = "on"
        self.dhw_setpoint = 42.0
        self.fan_states: Dict[str, Tuple[bool, int]] = {
            "fan.xiaomi_living_room_radiator_fan": (False, 0),
            "fan.aqara_master_bedroom_radiator_fan": (False, 0),
        }
        self.burning = True
        self.ch_start_count = 12
        self._was_burning = True
        self.flow_temp = 62.5
        self.return_temp = 54.0
        self.pressure_bar = 1.6
        self.room_temps: Dict[str, float] = {
            "sensor.xiaomi_living_room_temperature": 20.6,
            "sensor.aqara_master_bedroom_temperature": 20.1,
            "sensor.aqara_study_temperature": 20.5,
            "sensor.xiaomi_guest_bedroom_temperature": 19.6,
        }
        self.room_humidities: Dict[str, float] = {
            "sensor.xiaomi_living_room_humidity": 44.2,
            "sensor.aqara_master_bedroom_humidity": 47.0,
            "sensor.aqara_study_humidity": 42.8,
            "sensor.xiaomi_guest_bedroom_humidity": 46.1,
        }
        self.last_step = self.clock.now_utc()

    def _outdoor_temps(self, now: datetime) -> Dict[str, float]:
        local_dt = now.astimezone(BEIJING_TZ)
        local_hour = local_dt.hour + local_dt.minute / 60.0
        t_out = 4.2 + 3.6 * math.sin((local_hour - 9.0) * math.pi / 12.0)
        t_2h = 4.2 + 3.6 * math.sin((local_hour - 7.0) * math.pi / 12.0)
        return {"now": round(t_out, 2), "2h": round(t_2h, 2)}

    def step(self, dt_seconds: float = 30.0) -> None:
        """Advance virtual home thermal state."""
        now = self.clock.now_utc()
        dt_h = max(0.001, dt_seconds / 3600.0)
        temps = self._outdoor_temps(now)
        t_out = temps["now"]

        # Simple thermostat + flow temperature coupled behavior
        living_t = self.room_temps["sensor.xiaomi_living_room_temperature"]
        if self.hvac_mode == "off":
            self.burning = False
        else:
            # If user/controller lowered climate target significantly below thermostat reading
            if self.climate_target < living_t - 0.5:
                self.burning = False
            elif self.climate_target >= living_t - 0.1 and self.flow_setpoint >= 34.0:
                self.burning = True

        if self.burning and not self._was_burning:
            self.ch_start_count += 1
        self._was_burning = self.burning

        target_flow = self.flow_setpoint if self.burning else max(living_t + 1.5, 25.0)
        alpha = min(1.0, dt_seconds / 90.0)
        self.flow_temp += (target_flow - self.flow_temp) * alpha
        self.return_temp = self.flow_temp - (7.2 if self.burning else 1.2)

        # Room thermal dynamics (different heat loss & radiator weights per room)
        room_params = {
            "sensor.xiaomi_living_room_temperature": (0.044, 0.029),
            "sensor.aqara_master_bedroom_temperature": (0.039, 0.027),
            "sensor.aqara_study_temperature": (0.046, 0.031),
            "sensor.xiaomi_guest_bedroom_temperature": (0.025, 0.026),
        }
        for eid, (gain_k, loss_u) in room_params.items():
            t_r = self.room_temps[eid]
            heat_in = gain_k * max(0.0, self.flow_temp - t_r) if self.burning else 0.008 * max(0.0, self.flow_temp - t_r)
            loss = loss_u * (t_r - t_out)
            noise = self.rng.uniform(-0.006, 0.006)
            self.room_temps[eid] = round(t_r + (heat_in - loss) * dt_h + noise, 2)

        self.last_step = now

    async def test_connection(self) -> Dict[str, Any]:
        return {"ok": True, "message": "本地演示模拟引擎运行正常", "ha_version": "Demo-2026.1"}

    async def get_states(self) -> List[Dict[str, Any]]:
        now = self.clock.now_utc()
        temps = self._outdoor_temps(now)
        forecast_list = []
        for h in range(1, 5):
            ft = now + timedelta(hours=h)
            lft = ft.astimezone(BEIJING_TZ)
            lh = lft.hour + lft.minute / 60.0
            f_val = 4.2 + 3.6 * math.sin((lh - 9.0) * math.pi / 12.0)
            forecast_list.append(
                {"datetime": ft.isoformat(), "temperature": round(f_val, 1), "condition": "cloudy"}
            )

        states: List[Dict[str, Any]] = [
            {
                "entity_id": "climate.vaillant_home_heating",
                "state": self.hvac_mode,
                "attributes": {
                    "friendly_name": "威能锅炉采暖温控",
                    "current_temperature": self.room_temps["sensor.xiaomi_living_room_temperature"],
                    "temperature": round(self.climate_target, 1),
                    "min_temp": 12.0,
                    "max_temp": 30.0,
                    "hvac_action": "heating" if self.burning else "idle",
                    "hvac_modes": ["heat", "auto", "off"],
                },
            },
            {
                "entity_id": "number.vaillant_flow_temperature_setpoint",
                "state": str(round(self.flow_setpoint, 1)),
                "attributes": {
                    "friendly_name": "威能采暖目标出水温度",
                    "unit_of_measurement": "°C",
                    "min": 30.0,
                    "max": 70.0,
                    "step": 0.5,
                },
            },
            {
                "entity_id": "number.vaillant_heating_curve",
                "state": str(round(self.heating_curve, 2)),
                "attributes": {
                    "friendly_name": "威能气候补偿曲线斜率",
                    "min": 0.2,
                    "max": 3.0,
                    "step": 0.05,
                },
            },
            {
                "entity_id": "sensor.vaillant_flow_temperature",
                "state": str(round(self.flow_temp, 1)),
                "attributes": {
                    "friendly_name": "威能锅炉实时出水温度",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            {
                "entity_id": "sensor.vaillant_return_temperature",
                "state": str(round(self.return_temp, 1)),
                "attributes": {
                    "friendly_name": "威能锅炉实时回水温度",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            {
                "entity_id": "binary_sensor.vaillant_burner_flame",
                "state": "on" if self.burning else "off",
                "attributes": {
                    "friendly_name": "威能锅炉燃烧火焰状态",
                    "device_class": "heat",
                },
            },
            {
                "entity_id": "sensor.vaillant_water_pressure",
                "state": str(self.pressure_bar),
                "attributes": {
                    "friendly_name": "威能系统水压",
                    "unit_of_measurement": "bar",
                    "device_class": "pressure",
                },
            },
            {
                "entity_id": "binary_sensor.vaillant_boiler_need_refill_water",
                "state": "off",
                "attributes": {
                    "friendly_name": "威能锅炉需要加水",
                    "device_class": "problem",
                },
            },
            {
                "entity_id": "input_boolean.home_occupied",
                "state": "on",
                "attributes": {
                    "friendly_name": "家中有人（家庭在室联动开关）",
                },
            },
            {
                "entity_id": "binary_sensor.xiaomi_living_room_occupancy",
                "state": "on",
                "attributes": {
                    "friendly_name": "客厅小米人在传感器",
                    "device_class": "occupancy",
                },
            },
            {
                "entity_id": "sensor.xiaomi_living_room_illuminance",
                "state": "36",
                "attributes": {
                    "friendly_name": "客厅小米人在光照度",
                    "unit_of_measurement": "lx",
                    "device_class": "illuminance",
                },
            },
            {
                "entity_id": "fan.xiaomi_living_room_radiator_fan",
                "state": "on" if self.fan_states["fan.xiaomi_living_room_radiator_fan"][0] else "off",
                "attributes": {
                    "friendly_name": "客厅暖气片增效风扇（模拟）",
                    "percentage": self.fan_states["fan.xiaomi_living_room_radiator_fan"][1] if self.fan_states["fan.xiaomi_living_room_radiator_fan"][0] else 0,
                    "percentage_step": 25,
                    "supported_features": 1,
                    "preset_modes": ["直吹风", "自然风"],
                    "preset_mode": "直吹风",
                },
            },
            {
                "entity_id": "fan.aqara_master_bedroom_radiator_fan",
                "state": "on" if self.fan_states["fan.aqara_master_bedroom_radiator_fan"][0] else "off",
                "attributes": {
                    "friendly_name": "主卧暖气片增效风扇（模拟）",
                    "percentage": self.fan_states["fan.aqara_master_bedroom_radiator_fan"][1] if self.fan_states["fan.aqara_master_bedroom_radiator_fan"][0] else 0,
                    "percentage_step": 25,
                    "supported_features": 1,
                },
            },
            {
                "entity_id": "sensor.vaillant_gas_today_kwh",
                "state": "64.8",
                "attributes": {
                    "friendly_name": "威能采暖今日燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_gas_yesterday_kwh",
                "state": "118.4",
                "attributes": {
                    "friendly_name": "威能采暖昨日燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_gas_monthly_kwh",
                "state": "1842.0",
                "attributes": {
                    "friendly_name": "威能采暖本月燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_central_heating_gas_consumption_yearly_raw",
                "state": "12480.0",
                "attributes": {
                    "friendly_name": "威能采暖本年燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_domestic_hot_water_gas_consumption_today_raw",
                "state": "12.0",
                "attributes": {
                    "friendly_name": "威能热水今日燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_domestic_hot_water_gas_consumption_yesterday_raw",
                "state": "15.0",
                "attributes": {
                    "friendly_name": "威能热水昨日燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_domestic_hot_water_gas_consumption_monthly_raw",
                "state": "360.0",
                "attributes": {
                    "friendly_name": "威能热水本月燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_domestic_hot_water_gas_consumption_yearly_raw",
                "state": "2840.0",
                "attributes": {
                    "friendly_name": "威能热水本年燃气消耗",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                },
            },
            {
                "entity_id": "sensor.vaillant_pump_status",
                "state": "1" if self.burning else "0",
                "attributes": {"friendly_name": "威能水泵状态"},
            },
            {
                "entity_id": "sensor.vaillant_fan_status",
                "state": "1" if self.burning else "0",
                "attributes": {"friendly_name": "威能风机状态"},
            },
            {
                "entity_id": "sensor.vaillant_fan_speed",
                "state": "2400" if self.burning else "0",
                "attributes": {"friendly_name": "威能风机转速"},
            },
            {
                "entity_id": "sensor.vaillant_ebus_status",
                "state": "1",
                "attributes": {"friendly_name": "威能 eBUS 状态"},
            },
            {
                "entity_id": "sensor.vaillant_wi_fi_rssi",
                "state": "-52",
                "attributes": {
                    "friendly_name": "威能 Wi-Fi 信号强度",
                    "unit_of_measurement": "dBm",
                    "device_class": "signal_strength",
                },
            },
            {
                "entity_id": "sensor.vaillant_central_heating_start_count",
                "state": str(self.ch_start_count),
                "attributes": {"friendly_name": "威能采暖硬件点火累计次数"},
            },
            {
                "entity_id": "water_heater.vaillant_demo_water_heater",
                "state": self.dhw_mode,
                "attributes": {
                    "friendly_name": "生活热水温度控制",
                    "min_temp": 35.0,
                    "max_temp": 65.0,
                    "operation_list": ["on", "off"],
                    "current_temperature": round(self.flow_temp, 1),
                    "temperature": round(self.dhw_setpoint, 1),
                },
            },
            {
                "entity_id": "sensor.vaillant_outdoor_temperature",
                "state": str(temps["now"]),
                "attributes": {
                    "friendly_name": "威能室外温度探头",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            {
                "entity_id": "weather.home",
                "state": "cloudy",
                "attributes": {
                    "friendly_name": "家庭天气预报",
                    "temperature": temps["now"],
                    "forecast": forecast_list,
                },
            },
        ]

        room_labels = {
            "living_room": "客厅小米温湿度计",
            "master_bedroom": "主卧 Aqara 温湿度计",
            "study": "书房 Aqara 温湿度计",
            "guest_bedroom": "次卧小米温湿度计",
        }
        for key, label in room_labels.items():
            prefix = "xiaomi" if "living" in key or "guest" in key else "aqara"
            t_eid = f"sensor.{prefix}_{key}_temperature"
            h_eid = f"sensor.{prefix}_{key}_humidity"
            states.append(
                {
                    "entity_id": t_eid,
                    "state": str(self.room_temps[t_eid]),
                    "attributes": {
                        "friendly_name": f"{label}温度",
                        "unit_of_measurement": "°C",
                        "device_class": "temperature",
                        "battery_level": 88,
                    },
                }
            )
            states.append(
                {
                    "entity_id": h_eid,
                    "state": str(self.room_humidities[h_eid]),
                    "attributes": {
                        "friendly_name": f"{label}湿度",
                        "unit_of_measurement": "%",
                        "device_class": "humidity",
                    },
                }
            )
        return states

    async def get_weather_forecast(self, weather_entity: str) -> Optional[float]:
        temps = self._outdoor_temps(self.clock.now_utc())
        return temps["2h"]

    async def get_forecast_list(self) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        now_local = self.clock.now_beijing()
        conditions = ["sunny", "partlycloudy", "cloudy", "rainy", "sunny", "snowy", "partlycloudy"]
        items: List[Dict[str, Any]] = []
        for i in range(7):
            d = (now_local + timedelta(days=i)).replace(hour=12, minute=0, second=0, microsecond=0)
            high = round(8.0 + 3.0 * math.sin(i * 0.9), 1)
            items.append(
                {
                    "datetime": d.isoformat(),
                    "temperature": high,
                    "templow": round(high - 7.0, 1),
                    "condition": conditions[i % len(conditions)],
                    "precipitation_probability": 60 if conditions[i % len(conditions)] in ("rainy", "snowy") else 10,
                }
            )
        return items, "daily"

    async def call_service(self, domain: str, service: str, data: Dict[str, Any]) -> bool:
        entity_id = data.get("entity_id")
        if domain == "number" and service == "set_value":
            val = float(data["value"])
            if entity_id == "number.vaillant_flow_temperature_setpoint":
                self.flow_setpoint = val
            elif entity_id == "number.vaillant_heating_curve":
                self.heating_curve = val
            return True
        if domain == "climate" and service == "set_temperature":
            if "temperature" in data:
                self.climate_target = float(data["temperature"])
            if "hvac_mode" in data:
                self.hvac_mode = str(data["hvac_mode"])
            return True
        if domain == "climate" and service == "set_hvac_mode":
            self.hvac_mode = str(data.get("hvac_mode", "heat"))
            return True
        if domain == "water_heater":
            if service == "set_operation_mode" and "operation_mode" in data:
                self.dhw_mode = str(data["operation_mode"])
            elif service == "set_temperature" and "temperature" in data:
                self.dhw_setpoint = float(data["temperature"])
                if "operation_mode" in data:
                    self.dhw_mode = str(data["operation_mode"])
            return True
        if domain == "fan" and entity_id in self.fan_states:
            cur_on, cur_pct = self.fan_states[entity_id]
            if service == "turn_off":
                self.fan_states[entity_id] = (False, 0)
            elif service == "set_percentage":
                pct = int(round(float(data.get("percentage", 25))))
                self.fan_states[entity_id] = (pct > 0, max(0, min(100, pct)))
            elif service == "turn_on":
                if "percentage" in data and data["percentage"] is not None:
                    pct = max(1, min(100, int(round(float(data["percentage"])))))
                else:
                    pct = cur_pct if cur_pct > 0 else 25
                self.fan_states[entity_id] = (True, pct)
            return True
        if domain in ("switch", "input_boolean") and service in ("turn_on", "turn_off"):
            return True
        return True


class HAClient:
    """Home Assistant REST + WebSocket client with Supervisor fallback."""

    def __init__(self, config: HAConfig, clock: Optional[Clock] = None) -> None:
        self.config = config
        self.clock: Clock = clock or SystemClock()
        self.demo = DemoSimulator(clock=self.clock)
        self._state_cache: Dict[str, Dict[str, Any]] = {}
        self._ws_task: Optional[asyncio.Task] = None
        self._ws_connected = False
        self._last_full_sync_at: Optional[datetime] = None
        self._http_session: Optional[aiohttp.ClientSession] = None
        self._http_session_url: str = ""
        self._session_lock: Optional[asyncio.Lock] = None
        self.on_state_change: Optional[
            Callable[[str, Optional[Dict[str, Any]], Dict[str, Any]], None]
        ] = None
        self._stopped: bool = False

    def update_config(self, config: HAConfig) -> None:
        self.config = config
        self._last_full_sync_at = None

    async def _get_session(self, base_url: str) -> aiohttp.ClientSession:
        """Return a pooled ClientSession bound to base_url, recreating if closed or URL changed."""
        if self._session_lock is None:
            self._session_lock = asyncio.Lock()
        async with self._session_lock:
            if (
                self._http_session is None
                or self._http_session.closed
                or self._http_session_url != base_url
            ):
                old_session = self._http_session
                self._http_session = aiohttp.ClientSession(connector=self._make_connector(base_url))
                self._http_session_url = base_url
                if old_session is not None and not old_session.closed:
                    await old_session.close()
            return self._http_session

    async def close(self) -> None:
        """Close pooled HTTP client session cleanly."""
        if self._session_lock is None:
            if self._http_session is not None and not self._http_session.closed:
                await self._http_session.close()
            self._http_session = None
            self._http_session_url = ""
            return
        async with self._session_lock:
            if self._http_session is not None and not self._http_session.closed:
                await self._http_session.close()
            self._http_session = None
            self._http_session_url = ""

    def _effective_base_and_token(self) -> Dict[str, str]:
        sup_token = os.environ.get("SUPERVISOR_TOKEN")
        if sup_token:
            return {"url": "http://supervisor/core", "token": sup_token}
        url = self.config.ha_url.strip().rstrip("/")
        return {"url": url, "token": self.config.ha_token.strip()}

    @staticmethod
    def _build_ws_url(base_url: str) -> str:
        clean = base_url.strip().rstrip("/")
        ws_base = clean.replace("https://", "wss://").replace("http://", "ws://")
        if clean == "http://supervisor/core":
            return f"{ws_base}/websocket"
        return f"{ws_base}/api/websocket"

    def _headers(self, token: str) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _make_connector(url: str) -> aiohttp.TCPConnector:
        return aiohttp.TCPConnector(family=preferred_socket_family(url))

    async def test_connection(self) -> Dict[str, Any]:
        if self.config.connection_mode == "demo":
            return await self.demo.test_connection()
        creds = self._effective_base_and_token()
        if not creds["url"] or not creds["token"]:
            return {"ok": False, "message": "请填写 Home Assistant 地址和长期访问令牌（Token）"}
        timeout = aiohttp.ClientTimeout(total=8)
        try:
            session = await self._get_session(creds["url"])
            async with session.get(f"{creds['url']}/api/", headers=self._headers(creds["token"]), timeout=timeout) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return {
                        "ok": True,
                        "message": f"已成功连接 Home Assistant（{data.get('message', 'API running')}）",
                    }
                if resp.status == 401:
                    return {"ok": False, "message": "Token 鉴权失败（401），请检查长期访问令牌是否有效"}
                text = await resp.text()
                return {"ok": False, "message": f"HA 返回异常状态 {resp.status}: {text[:120]}"}
        except Exception as exc:
            return {"ok": False, "message": f"连接失败: {exc}"}

    async def get_states(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        if self.config.connection_mode == "demo":
            self.demo.step(5.0)
            states = await self.demo.get_states()
            self._state_cache = {s["entity_id"]: s for s in states}
            return states

        now_utc = self.clock.now_utc()
        if (
            not force_refresh
            and self._ws_connected
            and self._state_cache
            and self._last_full_sync_at is not None
            and (now_utc - self._last_full_sync_at).total_seconds() < 300.0
        ):
            return list(self._state_cache.values())

        creds = self._effective_base_and_token()
        timeout = aiohttp.ClientTimeout(total=10)
        for attempt in range(2):
            try:
                session = await self._get_session(creds["url"])
                async with session.get(f"{creds['url']}/api/states", headers=self._headers(creds["token"]), timeout=timeout) as resp:
                    resp.raise_for_status()
                    states = await resp.json()
                    self._state_cache = {s["entity_id"]: s for s in states}
                    self._last_full_sync_at = self.clock.now_utc()
                    return states
            except (asyncio.TimeoutError, TimeoutError, aiohttp.ClientError, OSError):
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise
        return []

    async def get_states_map(self, force_refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        """Return {entity_id: state} with zero-copy cache hit while WebSocket is live."""
        now_utc = self.clock.now_utc()
        if (
            self.config.connection_mode == "ha"
            and not force_refresh
            and self._ws_connected
            and self._state_cache
            and self._last_full_sync_at is not None
            and (now_utc - self._last_full_sync_at).total_seconds() < 300.0
        ):
            return self._state_cache

        if force_refresh:
            states = await self.get_states(force_refresh=True)
        else:
            states = await self.get_states()
        if isinstance(states, list):
            self._state_cache = {s["entity_id"]: s for s in states if "entity_id" in s}
        return self._state_cache

    def get_cached_states_map(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._state_cache)

    async def get_weather_forecast(self, weather_entity: str) -> Optional[float]:
        if not weather_entity:
            return None
        if self.config.connection_mode == "demo":
            return await self.demo.get_weather_forecast(weather_entity)

        creds = self._effective_base_and_token()
        timeout = aiohttp.ClientTimeout(total=8)
        # Try HA >= 2024.3 weather.get_forecasts?return_response first
        try:
            session = await self._get_session(creds["url"])
            url = f"{creds['url']}/api/services/weather/get_forecasts?return_response"
            payload = {"entity_id": weather_entity, "type": "hourly"}
            async with session.post(url, headers=self._headers(creds["token"]), json=payload, timeout=timeout) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        resp_map = data.get("service_response", data)
                        entity_data = resp_map.get(weather_entity, {})
                        forecast = entity_data.get("forecast", [])
                        if forecast:
                            idx = min(1, len(forecast) - 1)
                            temp = forecast[idx].get("temperature")
                            if temp is not None:
                                return float(temp)
        except Exception as exc:
            logger.debug("weather.get_forecasts failed, trying attribute fallback: %s", exc)

        # Fallback to legacy state attributes.forecast
        state = self._state_cache.get(weather_entity)
        if state:
            fc = state.get("attributes", {}).get("forecast")
            if isinstance(fc, list) and fc:
                idx = min(1, len(fc) - 1)
                temp = fc[idx].get("temperature")
                if temp is not None:
                    return float(temp)
        return None

    async def get_forecast_list(
        self, weather_entity: str
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        """Fetch multi-day forecast list, trying daily -> twice_daily -> hourly -> legacy attributes."""
        if not weather_entity:
            return None, None
        if self.config.connection_mode == "demo":
            return await self.demo.get_forecast_list()

        creds = self._effective_base_and_token()
        timeout = aiohttp.ClientTimeout(total=8)
        for ftype in ("daily", "twice_daily", "hourly"):
            try:
                session = await self._get_session(creds["url"])
                url = f"{creds['url']}/api/services/weather/get_forecasts?return_response"
                payload = {"entity_id": weather_entity, "type": ftype}
                async with session.post(url, headers=self._headers(creds["token"]), json=payload, timeout=timeout) as resp:
                        if resp.status != 200:
                            continue
                        data = await resp.json()
                        resp_map = data.get("service_response", data) if isinstance(data, dict) else {}
                        forecast = (resp_map.get(weather_entity) or {}).get("forecast") or []
                        if isinstance(forecast, list) and forecast:
                            return forecast, ftype
            except Exception as exc:
                logger.debug("weather.get_forecasts type=%s failed: %s", ftype, exc)

        state = self._state_cache.get(weather_entity)
        if state:
            fc = state.get("attributes", {}).get("forecast")
            if isinstance(fc, list) and fc:
                return fc, "attributes"
        return None, None

    async def call_service(self, domain: str, service: str, data: Dict[str, Any]) -> bool:
        if self.config.connection_mode == "demo":
            return await self.demo.call_service(domain, service, data)

        creds = self._effective_base_and_token()
        timeout = aiohttp.ClientTimeout(total=10)
        url = f"{creds['url']}/api/services/{domain}/{service}"
        for attempt in range(2):
            try:
                session = await self._get_session(creds["url"])
                async with session.post(url, headers=self._headers(creds["token"]), json=data, timeout=timeout) as resp:
                        if resp.status >= 400:
                            body = await resp.text()
                            raise RuntimeError(f"HA service {domain}.{service} failed ({resp.status}): {body[:200]}")
                        return True
            except (asyncio.TimeoutError, TimeoutError, aiohttp.ClientError, OSError):
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise
        return True

    async def list_notify_services(self) -> List[str]:
        """Discover available Home Assistant notify.* services (prioritizing mobile_app)."""
        if self.config.connection_mode == "demo":
            return ["notify.mobile_app_demo_iphone", "notify.persistent_notification"]

        creds = self._effective_base_and_token()
        if not creds["url"] or not creds["token"]:
            return []
        timeout = aiohttp.ClientTimeout(total=8)
        session = await self._get_session(creds["url"])
        async with session.get(f"{creds['url']}/api/services", headers=self._headers(creds["token"]), timeout=timeout) as resp:
                resp.raise_for_status()
                items = await resp.json()
        raw_names: List[str] = []
        for item in items:
            if item.get("domain") == "notify":
                raw_names = list((item.get("services") or {}).keys())
                break
        # Prioritize mobile_app_*, exclude generic notify.notify unless nothing else
        services = [f"notify.{n}" for n in raw_names if n not in ("send_message",)]
        services.sort(
            key=lambda s: (
                0 if "mobile_app_" in s else (1 if "persistent_notification" in s else 2),
                s,
            )
        )
        return services

    async def reload_config_entry(self, entity_id: str) -> bool:
        """Reload the Home Assistant config entry owning entity_id via native HA service."""
        eid = (entity_id or "").strip()
        if not eid:
            return False
        if self.config.connection_mode == "demo":
            return True
        return await self.call_service("homeassistant", "reload_config_entry", {"entity_id": eid})

    async def publish_sensor_state(
        self,
        entity_id: str,
        state: str,
        attributes: Dict[str, Any],
    ) -> bool:
        """Lightweight POST /api/states/{entity_id} for external HA watchdog heartbeat."""
        if self.config.connection_mode == "demo":
            return True
        creds = self._effective_base_and_token()
        if not creds["url"] or not creds["token"]:
            return False
        timeout = aiohttp.ClientTimeout(total=5)
        url = f"{creds['url']}/api/states/{entity_id}"
        try:
            session = await self._get_session(creds["url"])
            async with session.post(
                url,
                headers=self._headers(creds["token"]),
                json={"state": state, "attributes": attributes},
                timeout=timeout,
            ) as resp:
                return resp.status < 400
        except Exception as exc:
            logger.debug("Heartbeat publish failed for %s: %s", entity_id, exc)
            return False

    async def send_notification(self, notify_service: str, title: str, message: str) -> bool:
        """Send a push notification via the configured Home Assistant notify service."""
        target = (notify_service or "").strip()
        if not target:
            return False
        if "." in target:
            domain, service = target.split(".", 1)
        else:
            domain, service = "notify", target
        return await self.call_service(domain, service, {"title": title, "message": message})

    def start_ws_listener(self) -> None:
        """Start background WebSocket state_changed subscription."""
        if self._ws_task is None or self._ws_task.done():
            self._stopped = False
            self._ws_task = asyncio.create_task(self._ws_loop())

    async def stop_ws_listener(self) -> None:
        self._stopped = True
        if self._ws_task and not self._ws_task.done():
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
        await self.close()

    async def _ws_loop(self) -> None:
        backoff = 3
        while not self._stopped:
            if self.config.connection_mode != "ha":
                self._ws_connected = False
                await asyncio.sleep(5)
                continue
            creds = self._effective_base_and_token()
            if not creds["url"] or not creds["token"]:
                await asyncio.sleep(5)
                continue

            ws_url = self._build_ws_url(creds["url"])
            try:
                async with aiohttp.ClientSession(connector=self._make_connector(creds["url"])) as session:
                    async with session.ws_connect(ws_url, heartbeat=30) as ws:
                        msg = await asyncio.wait_for(ws.receive_json(), timeout=15)
                        if msg.get("type") == "auth_required":
                            await ws.send_json({"type": "auth", "access_token": creds["token"]})
                            auth_resp = await asyncio.wait_for(ws.receive_json(), timeout=15)
                            if auth_resp.get("type") != "auth_ok":
                                logger.warning("HA WebSocket auth failed: %s", auth_resp)
                                await asyncio.sleep(15)
                                continue

                        # Invalidate full-state sync cache after reconnect so next poll refreshes cleanly
                        self._last_full_sync_at = None
                        self._ws_connected = True
                        backoff = 3
                        await ws.send_json({"id": 1, "type": "subscribe_events", "event_type": "state_changed"})
                        async for ws_msg in ws:
                            if self._stopped:
                                break
                            if ws_msg.type == aiohttp.WSMsgType.TEXT:
                                payload = ws_msg.json()
                                if payload.get("type") == "event":
                                    event_data = payload.get("event", {}).get("data", {})
                                    old_state = event_data.get("old_state")
                                    new_state = event_data.get("new_state")
                                    if new_state and "entity_id" in new_state:
                                        eid = new_state["entity_id"]
                                        self._state_cache[eid] = new_state
                                        if self.on_state_change is not None and (
                                            old_state is None or old_state.get("state") != new_state.get("state")
                                        ):
                                            try:
                                                self.on_state_change(eid, old_state, new_state)
                                            except Exception as cb_exc:
                                                logger.debug("WS state_change callback error: %s", cb_exc)
                            elif ws_msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                                break
            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, TimeoutError, aiohttp.ClientError) as exc:
                logger.debug("HA WebSocket transport/timeout error (%s), retrying in %ss", exc, backoff)
            except Exception as exc:
                logger.debug("HA WebSocket disconnected (%s), retrying in %ss", exc, backoff)
            finally:
                self._ws_connected = False

            await asyncio.sleep(backoff)
            backoff = min(60, backoff * 2)
