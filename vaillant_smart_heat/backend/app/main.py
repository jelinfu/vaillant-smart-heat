"""FastAPI entrypoint serving API + built React SPA for Vaillant SmartHeat."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import AsyncIterator, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api.routes import router as api_router
from .clock import Clock
from .database import Database
from .engine import HeatingEngine
from .version import APP_VERSION


def _resolve_frontend_dist() -> Path:
    env_dist = os.environ.get("SMARTHEAT_FRONTEND_DIST")
    if env_dist:
        return Path(env_dist)
    return Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


def create_app(
    db_path: Optional[Path] = None,
    start_background: bool = True,
    clock: Optional[Clock] = None,
) -> FastAPI:
    """Application factory supporting runtime server, replay, and deterministic tests."""
    db = Database(db_path=db_path, clock=clock)
    engine = HeatingEngine(db=db, loop_interval_sec=30, clock=clock)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = db
        app.state.engine = engine
        if start_background:
            await engine.start()
        try:
            yield
        finally:
            if start_background:
                await engine.stop()

    app = FastAPI(
        title="Vaillant SmartHeat",
        description="Home Assistant 威能锅炉智能供暖全栈控制系统",
        version=APP_VERSION,
        lifespan=lifespan,
    )
    app.state.db = db
    app.state.engine = engine

    cors_raw = os.environ.get("SMARTHEAT_CORS_ORIGINS", "").strip()
    if cors_raw:
        origins = [o.strip() for o in cors_raw.split(",") if o.strip()]
        if origins:
            allow_creds = "*" not in origins
            app.add_middleware(
                CORSMiddleware,
                allow_origins=origins,
                allow_credentials=allow_creds,
                allow_methods=["*"],
                allow_headers=["*"],
            )
    app.include_router(api_router)

    dist_dir = _resolve_frontend_dist()
    assets_dir = dist_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        index_file = dist_dir / "index.html"
        if not index_file.exists():
            raise HTTPException(
                status_code=404,
                detail="前端尚未构建，请先运行 cd frontend && npm run build",
            )
        base = dist_dir.resolve()
        if full_path:
            try:
                target = (dist_dir / full_path).resolve()
                if target.is_relative_to(base) and target.is_file():
                    return FileResponse(str(target))
            except (ValueError, OSError):
                pass
        return FileResponse(str(index_file))

    return app


_default_app: Optional[FastAPI] = None


def __getattr__(name: str) -> FastAPI:
    """Lazily create default ASGI app so importing create_app has zero filesystem side effects."""
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
