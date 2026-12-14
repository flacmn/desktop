"""HTTP API and static files for the GUI, on 127.0.0.1 only.

Every /api route needs the per-launch token: the window opens `/?token=...`, which sets an HttpOnly cookie, so the
page's own fetches, <audio> elements and the event WebSocket carry it automatically. Requests whose Host header is
not this server (DNS rebinding) are refused. Interactive API docs: /docs.

The routes are in routes/, one router per area; this file has the guard, the page, the trace and the event WebSocket.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import __version__, room
from ..health import HealthError
from ..retag import RetagError
from . import audio, routes, trace
from .errors import NotFound
from .jobs import Busy
from .service import App

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "libmn_token"


def create_app(
    core: App | None = None,
    token: str | None = None,
    allowed_hosts: tuple = ("127.0.0.1", "localhost"),
    page: Path = STATIC / "index.html",
    extend=None,
) -> FastAPI:
    """`page` is the page served at /; `extend(api, core)` adds routes of another app on the same engine (Connections:
    see connectionslab/routes.py)."""
    core = core or App()
    token = token or secrets.token_urlsafe(24)

    @asynccontextmanager
    async def lifespan(_app):
        core.phone_resume()
        core.watch_library()
        start = getattr(api.state, "connlab_start", None)
        stop = start() if start else None  # Connections keeps up with the music folder in the background
        yield
        if stop is not None:
            stop.set()
        core.shutdown()

    api = FastAPI(title="libmn", version=__version__, lifespan=lifespan)
    api.state.core, api.state.token = core, token

    # ---- guard -----------------------------------------------------------------------------------------------
    def authorised(request) -> bool:
        given = request.headers.get("x-libmn-token") or request.cookies.get(COOKIE) or request.query_params.get("token")
        return bool(given) and secrets.compare_digest(given, token)

    def host_ok(request) -> bool:
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        return host in allowed_hosts or host == "testserver"

    @api.middleware("http")
    async def guard(request: Request, call_next):
        if not host_ok(request):
            return JSONResponse({"error": "bad host"}, status_code=403)
        if request.url.path.startswith("/api/") and not authorised(request):
            return JSONResponse({"error": "missing or wrong token"}, status_code=401)
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            # the app window keeps its cache between launches: revalidate so an update shows at once
            response.headers["Cache-Control"] = "no-cache"
        return response

    if trace.enabled():
        # every API call and its answer, for testing (trace.py); added after the guard, so it sees the guard's refusals too
        @api.middleware("http")
        async def tracer(request: Request, call_next):
            where = request.url.path
            if not where.startswith("/api/") or where.startswith(trace.QUIET_PATHS):
                return await call_next(request)
            sent = await request.body()
            started = time.monotonic()
            response = await call_next(request)
            ms = round((time.monotonic() - started) * 1000)
            ctype = response.headers.get("content-type", "")
            answer = None
            if "json" in ctype or ctype.startswith("text/"):
                raw = b"".join([chunk async for chunk in response.body_iterator])
                answer = trace.body_text(raw, ctype)
                response = Response(
                    content=raw,
                    status_code=response.status_code,
                    headers=dict(response.headers),
                    media_type=None,
                    background=response.background,
                )
            else:
                answer = f"<{ctype or 'stream'}: {response.headers.get('content-length', '?')} bytes>"
            trace.write(
                "api",
                method=request.method,
                path=where,
                query=dict(request.query_params),
                body=trace.body_text(sent, request.headers.get("content-type", "")),
                status=response.status_code,
                ms=ms,
                answer=answer,
            )
            return response

    @api.exception_handler(NotFound)
    async def not_found(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=404)

    @api.exception_handler(Busy)
    async def busy(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @api.exception_handler(ValueError)
    async def bad_value(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @api.exception_handler(HealthError)
    @api.exception_handler(RetagError)
    async def health_error(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @api.exception_handler(NotImplementedError)
    async def not_built(_request, exc):
        return JSONResponse({"error": str(exc) or "not built yet"}, status_code=501)

    @api.exception_handler(room.RoomError)
    async def room_error(_request, exc):
        # 422: too loud or overloaded, that position can be measured again
        return JSONResponse({"error": str(exc), "status": exc.status}, status_code=422 if exc.status == 422 else 400)

    @api.exception_handler(audio.AudioError)
    async def audio_error(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=502)

    # ---- page ------------------------------------------------------------------------------------------------
    @api.get("/", include_in_schema=False)
    def index(request: Request, token_q: str = Query("", alias="token")):
        resp = FileResponse(page) if page.exists() else HTMLResponse("<h1>libmn</h1><p>UI not built yet.</p>")
        if token_q and secrets.compare_digest(token_q, token):
            resp.set_cookie(COOKIE, token, httponly=True, samesite="strict")
        return resp

    if STATIC.is_dir():
        api.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- the test trace (trace.py): the page reports its clicks, toasts and errors here while LIBMN_TRACE is set ------
    @api.get("/api/trace")
    def trace_state():
        return {"enabled": trace.enabled()}

    @api.post("/api/trace")
    def trace_note(body: dict = Body(default_factory=dict)):
        if trace.enabled():
            kind = str(body.pop("kind", "page") or "page")[:40]
            trace.write(kind, **body)
        return {"ok": True}

    # ---- status and settings ---------------------------------------------------------------------------------

    # ---- jobs ------------------------------------------------------------------------------------------------

    # ---- library ---------------------------------------------------------------------------------------------

    # ---- Library Health Check (/api/health is the app's own status) ------------------------------------------

    # ---- playlists --------------------------------------------------------------------------------------------

    # ---- Send to phone ----------------------------------------------------------------------------------------

    # ---- Connections (the listening matrix) -------------------------------------------------------------------
    # ---- Send Music › flacmn deck (deck.py) and Copy to a folder (sendout.py) ---------------------------------------

    # ---- Tune your room (libmn/room.py; the deck's side is flacmn-pi piplayer/room/service.py) ----------------------

    # ---- file integrity and album quality -----------------------------------------------------------

    # ---- Add music › Files (capture/imports.py) -------------------------------------------------------------------

    # ---- the damage check (integrity.py) ------------------------------------------------------------------------

    # ---- measure, then decide: album verdicts and the quality sweep -------------------------------------------

    # ---- CDs: rip and burn (libmn/cd) ----------------------------------------------------------------------------

    # ---- recording records, tapes and digital decks (libmn/capture) ---------------------------------------------

    # ---- covers from the Cover Art Archive (only when asked) --------------------------------------------------

    # ---- Organize files (Health check) --------------------------------------------------------------------------

    # ---- Clean up and the Inbox (gui/cleaning.py) ----------------------------------------------------------------

    # ---- audio: playback, waveform, spectrogram, analysis of library files -------------------------------------

    # ---- the rest of the API: one router per area (routes/) ------------------------------
    api.include_router(routes.app.router(core))
    api.include_router(routes.library.router(core))
    api.include_router(routes.healthcheck.router(core))
    api.include_router(routes.covers.router(core))
    api.include_router(routes.organize.router(core))
    api.include_router(routes.cleaning.router(core))
    api.include_router(routes.playlists.router(core))
    api.include_router(routes.sending.router(core))
    api.include_router(routes.decks.router(core))
    api.include_router(routes.connections.router(core))
    api.include_router(routes.quality.router(core))
    api.include_router(routes.capturing.router(core))
    api.include_router(routes.cds.router(core))
    api.include_router(routes.audio.router(core))

    # ---- events ----------------------------------------------------------------------------------------------
    @api.websocket("/api/events")
    async def events(ws: WebSocket):
        given = ws.cookies.get(COOKIE) or ws.query_params.get("token") or ""
        if not given or not secrets.compare_digest(given, token):
            await ws.close(code=4401)
            return
        await ws.accept()
        loop = asyncio.get_running_loop()
        inbox: asyncio.Queue = asyncio.Queue(maxsize=2000)

        def push(event: dict) -> None:
            def put():
                if not inbox.full():
                    inbox.put_nowait(event)

            loop.call_soon_threadsafe(put)

        unlisten = core.listen(push)
        try:
            await ws.send_text(json.dumps({"type": "hello", "version": __version__}))
            while True:
                event = await inbox.get()
                await ws.send_text(json.dumps(event, default=str))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            unlisten()

    if extend is not None:
        extend(api, core)
    # Connections' API; the standalone app passes it as `extend`, so it's added once
    if not hasattr(api.state, "connlab"):
        from ..connectionslab.routes import extend as connections

        connections(api, core)
    return api
