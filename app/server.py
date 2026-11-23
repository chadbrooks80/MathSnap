"""FastAPI app: persistent page, state API, SSE stream, screenshot preview.

The server never opens, focuses, or navigates a browser. It only pushes
state-change notices to pages the user already opened.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import PROJECT_ROOT, Settings
from app.events import EventBroker, format_sse
from app.htmlRenderer import page_context
from app.jobManager import JobManager
from app.screenshots import cleanup_expired

log = logging.getLogger(__name__)

TEMPLATES_DIR = PROJECT_ROOT / "templates"
STATIC_DIR = PROJECT_ROOT / "static"
KEEPALIVE_SECONDS = 15.0

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://cdn.jsdelivr.net",
    "style-src 'self' 'unsafe-inline'",  # MathJax injects its own <style>
    "font-src 'self' https://cdn.jsdelivr.net data:",
    "img-src 'self' data:",
    "connect-src 'self' https://cdn.jsdelivr.net",
    "worker-src 'self' blob:",  # MathJax 4 runs its speech/accessibility engine in a blob worker
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'none'",
])


def create_app(settings: Settings, manager: JobManager, broker: EventBroker,
               cleanup_interval: float = 60.0, preflight: dict | None = None) -> FastAPI:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        tasks = [asyncio.create_task(_cleanup_loop(settings, cleanup_interval))]
        if settings.dev and settings.enableFrontendDevReload:
            threading.Thread(target=_watch_frontend, args=(broker, stop), daemon=True,
                             name="frontend-watch").start()
        try:
            yield
        finally:
            stop.set()
            for t in tasks:
                t.cancel()

    app = FastAPI(title=settings.appName, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Reject requests whose Host header isn't loopback (blocks DNS-rebinding attacks).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index(request: Request):
        return templates.TemplateResponse(request, "index.html", page_context(settings),
                                          headers={"Cache-Control": "no-store"})

    @app.get("/health")
    async def health():
        return {"ok": True, "app": settings.appName, "mode": settings.mode, "port": settings.port,
                "connectedClients": broker.connected_clients(), "claude": preflight or {}}

    @app.get("/api/state")
    async def state():
        return JSONResponse(manager.state(), headers={"Cache-Control": "no-store"})

    @app.get("/api/events")
    async def events(request: Request):
        sub = broker.subscribe()

        async def stream():
            try:
                yield "retry: 3000\n\n"
                yield format_sse("hello", {"status": manager.state()["status"]})
                while True:
                    try:
                        event, data = await asyncio.wait_for(sub.queue.get(), timeout=KEEPALIVE_SECONDS)
                        yield format_sse(event, data)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                    broker.touch(sub)
                    if await request.is_disconnected():
                        break
            finally:
                broker.unsubscribe(sub)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/jobs/{job_id}/screenshot")
    async def screenshot(job_id: str):
        path = manager.screenshot_for(job_id)
        if path is None:
            return Response(status_code=404)
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})

    return app


async def _cleanup_loop(settings: Settings, interval: float) -> None:
    while True:
        try:
            await asyncio.to_thread(cleanup_expired, settings.capturesDir, settings.retainScreenshotMinutes)
        except Exception:
            log.exception("Screenshot cleanup failed")
        await asyncio.sleep(interval)


def _snapshot_mtimes() -> dict[Path, float]:
    out: dict[Path, float] = {}
    for root in (TEMPLATES_DIR, STATIC_DIR):
        for p in root.rglob("*"):
            if p.is_file():
                with contextlib.suppress(FileNotFoundError):
                    out[p] = p.stat().st_mtime
    return out


def _watch_frontend(broker: EventBroker, stop: threading.Event) -> None:
    """Dev only: tell open pages to reload themselves when HTML/CSS/JS changes.

    This reloads the *existing* tab in place; it never opens or focuses one.
    """
    seen = _snapshot_mtimes()
    while not stop.wait(1.0):
        now = _snapshot_mtimes()
        if now != seen:
            seen = now
            log.info("Frontend changed; asking open pages to reload")
            broker.publish("dev_reload", {})
