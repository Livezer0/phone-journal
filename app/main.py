"""FastAPI app: serves the dashboard, chart PNGs, events API and health.

Run: uvicorn app.main:app --host 0.0.0.0 --port 8000
(or `python -m app.main`).
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, load_settings
from .events import EventStore
from .models import CandleCache, OpenPositionStore, make_engine

logger = logging.getLogger("journal.api")

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings.ensure_dirs()

    event_store = EventStore(settings.events_path)
    engine = make_engine(settings.db_path)
    position_store = OpenPositionStore(engine)
    candle_cache = CandleCache(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        bridge = None
        bridge_task = None
        if settings.bridge_enabled:
            from .bridge import Bridge  # imported lazily so tests don't need the SDK wired

            bridge = Bridge(settings, event_store, position_store, candle_cache)
            app.state.bridge = bridge
            bridge_task = asyncio.create_task(bridge.run(), name="metaapi-bridge")
            logger.info("event=bridge_started region=%s", settings.metaapi_region)
        else:
            app.state.bridge = None
            logger.warning(
                "event=bridge_disabled reason=missing_credentials "
                "(set METAAPI_TOKEN + MT_LOGIN/MT_INVESTOR_PASSWORD/MT_SERVER)"
            )
        try:
            yield
        finally:
            if bridge is not None:
                await bridge.stop()
            if bridge_task is not None:
                bridge_task.cancel()
                try:
                    await bridge_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    app = FastAPI(title="phone-journal MetaApi bridge", lifespan=lifespan)
    app.state.settings = settings
    app.state.event_store = event_store

    @app.get("/health")
    async def health():
        bridge = app.state.bridge
        return {
            "status": "ok",
            "bridge": bridge.health.to_dict() if bridge else "disabled",
            "events_count": event_store.count(),
        }

    @app.get("/api/events")
    async def events(limit: int = Query(default=200, ge=1, le=2000)):
        records = event_store.read_all()
        records.reverse()  # newest first
        return JSONResponse(records[:limit])

    app.mount("/charts", StaticFiles(directory=settings.charts_dir), name="charts")
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
