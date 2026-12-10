"""FastAPI application — REST API plus the built frontend, on one port.

Serving the compiled React bundle from the same origin as the API is what keeps
AutoClip a single process with no CORS configuration, no second port, and no
Node.js at runtime.
"""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, db, paths
from .api import api_router, channel_monitor
from .api.deliveries import deliver_due
from .api.vault import background as index_vault
from .jobs.events import broker
from .jobs.queue import queue

log = logging.getLogger(__name__)

#: Set to "1" to serve the API without starting the background job worker.
ENV_NO_WORKER = "AUTOCLIP_NO_WORKER"

#: Where the built frontend is looked for, in priority order. The first is the
#: packaged location (inside the wheel); the second is the dev build output.
_STATIC_CANDIDATES = (
    Path(__file__).resolve().parent / "static",
    Path(__file__).resolve().parents[2] / "frontend" / "dist",
)


def static_dir() -> Path | None:
    for candidate in _STATIC_CANDIDATES:
        if (candidate / "index.html").exists():
            return candidate
    return None


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    import asyncio

    paths.ensure_layout()
    db.init()
    channel_monitor.init()

    broker.bind_loop(asyncio.get_running_loop())

    # Serving the API without a worker is useful for debugging a stuck queue and
    # makes API tests deterministic — jobs stay queued instead of racing off.
    worker_enabled = os.environ.get(ENV_NO_WORKER) != "1"
    if worker_enabled:
        await queue.start()
        delivery_task = asyncio.create_task(deliver_due())
        monitor_task = asyncio.create_task(channel_monitor.run())
        vault_task = asyncio.create_task(index_vault())
    else:
        log.info("Job worker disabled by %s=1.", ENV_NO_WORKER)

    log.info("AutoClip %s ready. Artifacts in %s", __version__, paths.root())

    try:
        yield
    finally:
        from .api import music_videos, restyle
        from .companion import companion
        from .pipeline import cinema_models

        music_videos.stop_workers()
        restyle.stop_workers()
        cinema_models.stop_downloads()
        companion.disconnect()
        if worker_enabled:
            vault_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await vault_task
            monitor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await monitor_task
            delivery_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await delivery_task
            await queue.stop()


def create_app() -> FastAPI:
    app = FastAPI(
        title="AutoClip",
        version=__version__,
        description="Local-first AI video clipper.",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def invalid_connection(request: Request, error: RequestValidationError):
        if request.url.path.startswith("/api/companion"):
            # The default validation response includes submitted inputs, which
            # could contain a refresh token even when the body is malformed.
            return JSONResponse({"detail": "Check the desktop connection fields."}, 422)
        return await request_validation_exception_handler(request, error)

    @app.middleware("http")
    async def desktop_origin(request: Request, call_next):
        # Local credentials and publishing actions belong to this computer. Reject an
        # unrelated browser origin even if it sends a simple form or rewrites DNS.
        path = request.url.path
        sensitive = path.startswith(
            (
                "/api/cinema",
                "/api/companion",
                "/api/restyle",
                "/api/channels/",
                "/api/settings",
                "/api/providers",
                "/api/google/",
                "/api/social/",
                "/api/studio/",
                "/api/publishing-draft",
            )
        )
        if path.startswith("/api/clips/") and path.endswith("/metadata"):
            sensitive = True  # A user-selected provider may receive transcript text.
        if sensitive:
            host = request.url.hostname
            peer = request.client.host if request.client else ""
            loopbacks = {"127.0.0.1", "::1", "localhost", "testclient"}
            origin = request.headers.get("origin")
            in_process_test = host == "testserver" and peer == "testclient"
            if not in_process_test and (host not in loopbacks or peer not in loopbacks):
                return JSONResponse(
                    {"detail": "Account and publishing settings are local to the desktop."}, 403
                )
            # Vite's existing dev proxy runs on a second loopback port.
            if (
                origin
                and origin != str(request.base_url).rstrip("/")
                and origin not in {"http://localhost:5173", "http://127.0.0.1:5173"}
            ):
                return JSONResponse(
                    {"detail": "Open AutoClip on this computer to access the account."}, 403
                )
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "Open the local AutoClip window."}, 403)
            if (
                path.startswith("/api/companion")
                and request.method in {"POST", "PUT"}
                and request.headers.get("content-type", "").split(";", 1)[0] != "application/json"
            ):
                return JSONResponse({"detail": "Use the desktop connection controls."}, 415)
        return await call_next(request)

    app.include_router(api_router)

    @app.get("/api/health")
    async def health() -> dict:
        status = queue.status()
        return {
            "status": "ok",
            "version": __version__,
            "edition": "creator-studio-v8",
            "companion_version": 1,
            "running_job": status.running_job_id,
            "queued": status.queued,
        }

    @app.get("/api/studio/creative-guide", include_in_schema=False)
    def creative_guide():
        return FileResponse(
            Path(__file__).parent / "assets" / "creative-studio.md", media_type="text/plain"
        )

    _mount_frontend(app)
    return app


def _mount_frontend(app: FastAPI) -> None:
    directory = static_dir()

    if directory is None:

        @app.get("/", include_in_schema=False)
        async def missing_frontend() -> JSONResponse:
            return JSONResponse(
                status_code=503,
                content={
                    "error": "The frontend has not been built.",
                    "hint": (
                        "Run `npm install && npm run build` in the frontend/ "
                        "directory, then restart. The API itself is available "
                        "at /docs."
                    ),
                },
            )

        log.warning("No built frontend found; serving the API only.")
        return

    app.mount(
        "/assets",
        StaticFiles(directory=directory / "assets"),
        name="assets",
    )

    # response_model=None because the return type is a union of Response
    # subclasses, which FastAPI would otherwise try to turn into a Pydantic
    # response model and reject.
    @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
    async def spa(request: Request, full_path: str) -> FileResponse | JSONResponse:
        """Serve the SPA, letting the client router own unknown paths.

        API routes are registered first and win; anything else that isn't a real
        file falls through to index.html so a deep link like /jobs/abc123 works
        on a hard refresh.
        """
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not found."})

        candidate = directory / full_path
        if (
            full_path
            and candidate.resolve().is_relative_to(directory.resolve())
            and candidate.is_file()
        ):
            return FileResponse(candidate)

        return FileResponse(directory / "index.html")

    log.info("Serving the frontend from %s", directory)


app = create_app()
