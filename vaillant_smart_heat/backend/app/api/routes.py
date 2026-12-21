"""FastAPI REST and WebSocket endpoints for Vaillant SmartHeat."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect

from ..database import BEIJING_TZ
from ..version import APP_VERSION
from ..models import (
    AppConfig,
    BetaBoosterConfig,
    BetaBoosterTestRequest,
    ControlModeRequest,
    ControlSnapshot,
    ControllerParams,
    DHWControlRequest,
    DiscoveredEntities,
    EntityBinding,
    GasBillingConfig,
    HAConfig,
    HydronicBalanceReport,
    LearningSnapshot,
    OverrideRequest,
    ReliabilityConfig,
    ScheduleBlock,
    WeatherForecastResponse,
    WorkCalendarConfig,
)

router = APIRouter(prefix="/api", tags=["smartheat"])


def get_engine(request: Request) -> Any:
    return request.app.state.engine


@router.get("/health")
async def health() -> Dict[str, str]:
    return {"status": "ok", "service": "vaillant-smart-heat", "version": APP_VERSION}


@router.get("/status", response_model=ControlSnapshot)
async def get_status(engine: Any = Depends(get_engine)) -> ControlSnapshot:
    snap = engine.get_latest_snapshot()
    if snap is None:
        snap = await engine.step_once(force_telemetry=False)
    return snap


@router.get("/config", response_model=AppConfig)
async def get_config(engine: Any = Depends(get_engine)) -> AppConfig:
    return engine.config


@router.put("/config/ha", response_model=AppConfig)
async def put_ha_config(body: HAConfig, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_ha_config(body)


@router.post("/config/ha/test")
async def test_ha_connection(body: HAConfig, engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    return await engine.test_ha_connection(body)


@router.post("/config/control-mode", response_model=AppConfig)
async def switch_control_mode(body: ControlModeRequest, engine: Any = Depends(get_engine)) -> AppConfig:
    updated = engine.config.ha.model_copy(update={"control_mode": body.control_mode})
    return await engine.update_ha_config(updated)


@router.put("/config/entities", response_model=AppConfig)
async def put_entities(body: EntityBinding, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_entities(body)


@router.put("/config/params", response_model=AppConfig)
async def put_params(body: ControllerParams, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_params(body)


@router.post("/override", response_model=AppConfig)
async def post_override(body: OverrideRequest, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.set_override(
        active=body.active,
        target_temp=body.target_temp,
        duration_minutes=body.duration_minutes,
        reason=body.reason,
    )


@router.post("/dhw", response_model=ControlSnapshot)
async def post_dhw_control(body: DHWControlRequest, engine: Any = Depends(get_engine)) -> ControlSnapshot:
    try:
        return await engine.control_dhw(
            operation_mode=body.operation_mode,
            temperature=body.temperature,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"控制生活热水失败: {exc}") from exc


@router.get("/weather/forecast", response_model=WeatherForecastResponse)
async def get_weather_forecast(refresh: bool = False, engine: Any = Depends(get_engine)) -> WeatherForecastResponse:
    return await engine.get_weekly_forecast(force=refresh)


@router.get("/discovery/scan", response_model=DiscoveredEntities)
async def discovery_scan(engine: Any = Depends(get_engine)) -> DiscoveredEntities:
    try:
        return await engine.scan_ha_entities()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"扫描 HA 实体失败: {exc}") from exc


@router.get("/discovery/notify-services")
async def discovery_notify_services(engine: Any = Depends(get_engine)) -> Dict[str, List[str]]:
    try:
        services = await engine.list_notify_services()
        return {"services": services}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"获取通知服务失败: {exc}") from exc


@router.post("/notify/test")
async def post_notify_test(engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    return await engine.send_test_notification()


@router.get("/schedules", response_model=List[ScheduleBlock])
async def get_schedules(engine: Any = Depends(get_engine)) -> List[ScheduleBlock]:
    return engine.config.schedules


@router.put("/schedules", response_model=AppConfig)
async def put_schedules(body: List[ScheduleBlock], engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_schedules(body)


@router.put("/config/work-calendar", response_model=AppConfig)
async def put_work_calendar(body: WorkCalendarConfig, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_work_calendar(body)


@router.post("/commute/sync", response_model=ControlSnapshot)
async def post_commute_sync(engine: Any = Depends(get_engine)) -> ControlSnapshot:
    return await engine.sync_work_calendar()


@router.post("/commute/coming-home", response_model=ControlSnapshot)
async def post_coming_home(engine: Any = Depends(get_engine)) -> ControlSnapshot:
    return await engine.trigger_coming_home()


@router.post("/commute/cancel-boost", response_model=ControlSnapshot)
async def post_cancel_arrival_boost(engine: Any = Depends(get_engine)) -> ControlSnapshot:
    return await engine.cancel_arrival_boost()


@router.put("/config/gas-billing", response_model=AppConfig)
async def put_gas_billing(body: GasBillingConfig, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_gas_billing(body)


@router.put("/config/reliability", response_model=AppConfig)
async def put_reliability(body: ReliabilityConfig, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_reliability_config(body)


@router.put("/config/beta-booster", response_model=AppConfig)
async def put_beta_booster(body: BetaBoosterConfig, engine: Any = Depends(get_engine)) -> AppConfig:
    return await engine.update_beta_booster(body)


@router.post("/beta-booster/test")
async def post_beta_booster_test(body: BetaBoosterTestRequest, engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    return await engine.test_beta_booster(
        action=body.action,
        fan_entity=body.fan_entity,
        speed_pct=body.speed_pct,
        duration_sec=body.duration_sec,
    )


@router.post("/reliability/reload")
async def post_reliability_reload(target: str = "sensors", engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    if target not in ("sensors", "boiler"):
        raise HTTPException(status_code=400, detail="target 仅支持 sensors 或 boiler")
    return await engine.trigger_manual_reload(target)


@router.get("/reliability/blueprint")
async def get_reliability_blueprint(engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    return engine.get_ha_watchdog_blueprint()


@router.get("/analytics/hydronic-balance", response_model=HydronicBalanceReport)
async def get_hydronic_balance(hours: int = 72, engine: Any = Depends(get_engine)) -> HydronicBalanceReport:
    return engine.get_hydronic_balance(hours=hours)


@router.get("/telemetry")
async def get_telemetry(
    hours: int = 24,
    scope: str = "rolling",
    engine: Any = Depends(get_engine),
) -> Dict[str, Any]:
    if scope == "today":
        now_bj = datetime.now(timezone.utc).astimezone(BEIJING_TZ)
        midnight_bj = now_bj.replace(hour=0, minute=0, second=0, microsecond=0)
        since_utc = midnight_bj.astimezone(timezone.utc).isoformat()
        rows = engine.db.query_telemetry_since(since_utc)
        return {"hours": hours, "scope": "today", "count": len(rows), "items": rows}
    hours = max(1, min(168, hours))
    rows = engine.db.query_telemetry(hours=hours)
    return {"hours": hours, "scope": "rolling", "count": len(rows), "items": rows}


@router.post("/telemetry/clear")
async def clear_telemetry(engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    engine.db.clear_all_telemetry()
    engine.reset_gas_ledger()
    engine.reset_runtime_state()
    await engine.step_once(force_telemetry=True)
    return {"ok": True, "message": "已清空历史采样与模拟数据，并从当前时刻重新开始记录"}


@router.get("/actions")
async def get_actions(limit: int = 50, engine: Any = Depends(get_engine)) -> Dict[str, Any]:
    limit = max(1, min(200, limit))
    items = engine.db.query_actions(limit=limit)
    return {"count": len(items), "items": items}


@router.get("/learning/history", response_model=List[LearningSnapshot])
async def get_learning_history(engine: Any = Depends(get_engine)) -> List[LearningSnapshot]:
    return engine.db.query_learning_history(limit=30)


@router.post("/learning/run", response_model=LearningSnapshot)
async def trigger_learning(
    apply_changes: Optional[bool] = None,
    engine: Any = Depends(get_engine),
) -> LearningSnapshot:
    return engine.run_learning(apply_changes=apply_changes)


@router.post("/learning/apply/{snapshot_id}", response_model=ControllerParams)
async def apply_learning(snapshot_id: int, engine: Any = Depends(get_engine)) -> ControllerParams:
    updated = engine.apply_learning(snapshot_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="未找到对应的学习快照记录")
    return updated


@router.post("/learning/dismiss/{snapshot_id}")
async def dismiss_learning(snapshot_id: int, engine: Any = Depends(get_engine)) -> Dict[str, bool]:
    ok = engine.dismiss_learning(snapshot_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到对应的学习快照记录")
    return {"ok": True}


@router.post("/learning/rollback/{snapshot_id}", response_model=ControllerParams)
async def rollback_learning(snapshot_id: int, engine: Any = Depends(get_engine)) -> ControllerParams:
    restored = engine.rollback_learning(snapshot_id)
    if restored is None:
        raise HTTPException(status_code=404, detail="未找到对应的学习快照记录")
    return restored


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    engine = websocket.app.state.engine
    queue: asyncio.Queue = asyncio.Queue(maxsize=5)

    async def on_snapshot(payload: Dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        await queue.put(payload)

    engine.add_ws_subscriber(on_snapshot)
    try:
        latest = engine.get_latest_snapshot()
        if latest is not None:
            await websocket.send_json(latest.model_dump())
        while True:
            sender = asyncio.create_task(queue.get())
            receiver = asyncio.create_task(websocket.receive_text())
            done, pending = await asyncio.wait(
                {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
            )
            for t in pending:
                t.cancel()
            if sender in done:
                await websocket.send_json(sender.result())
            if receiver in done:
                # Client ping or message; ignore unless closed
                _ = receiver.result()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        engine.remove_ws_subscriber(on_snapshot)
