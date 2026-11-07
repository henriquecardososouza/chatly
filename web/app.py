"""The web application: one WebSocket per browser tab, each backed by its own chat client (`WebSession`).

There is deliberately no session persistence: the chat session lives exactly as long as the page's WebSocket.
Reload or close the tab (or lose the network) and the chat client leaves the chat, like closing the Qt window.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from ssl import SSLContext
from urllib.parse import quote, urlparse

from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from common.config import Config
from common.protocol import MAX_FILE_BYTES, NAME_RE, SERVER
from web.session import UploadRefused, WebSession

log = logging.getLogger("web")

STATIC = Path(__file__).resolve().parent / "static"
LOGIN_TIMEOUT = 10.0
# No inline script or style anywhere: the page is files from this origin only.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self' ws: wss:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
ACTIVE_TYPES = {"text/html", "image/svg+xml", "application/xhtml+xml", "text/xml", "application/xml"}


class SessionManager:
    """Keeps the browser sessions: at most `max_sessions` at once, and one per browser tab."""

    def __init__(self, max_sessions: int) -> None:
        self.max_sessions = max_sessions
        self._lock = threading.Lock()
        self._sessions: dict[str, WebSession] = {}
        self._by_tab: dict[str, str] = {}

    def open(self, tab_id: str, factory: Callable[[bool], WebSession]) -> WebSession | None:
        """Create a session for a tab, first ending that tab's previous one (a reload). None if the app is full.

        `factory` receives True when a previous session was replaced, so the new one can wait for its name.
        """
        with self._lock:
            previous = self._sessions.pop(self._by_tab.pop(tab_id, ""), None)
        if previous is not None:
            # Outside the lock: it waits for the chat connection to end. The old page learns why it was cut off.
            previous.close("Esta sessão foi substituída por outra com a mesma aba.")
        with self._lock:
            if len(self._sessions) >= self.max_sessions:
                return None
            session = factory(previous is not None)
            self._sessions[session.id] = session
            self._by_tab[tab_id] = session.id
            return session

    def get(self, session_id: str) -> WebSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def release(self, session: WebSession) -> None:
        with self._lock:
            self._sessions.pop(session.id, None)
            for tab, session_id in list(self._by_tab.items()):
                if session_id == session.id:
                    del self._by_tab[tab]
        session.close()

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._by_tab.clear()
        for session in sessions:
            session.close()

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._sessions)


class SecurityHeaders:
    """Headers every response needs: no MIME sniffing, no referrer, and no stale copies of the page."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("Cache-Control", "no-cache")
            await send(message)

        await self.app(scope, receive, send_with_headers)


def quiet_connection_resets(loop: asyncio.AbstractEventLoop, context: dict, previous: Callable | None = None) -> None:
    """On Windows asyncio prints a traceback when a browser resets a socket while closing it. Nothing to report."""
    if isinstance(context.get("exception"), ConnectionResetError):
        return
    if previous is not None:
        previous(loop, context)
    else:
        loop.default_exception_handler(context)


def name_problem(name: object) -> str | None:
    if not isinstance(name, str) or not NAME_RE.match(name) or name == SERVER:
        return "Digite um nome de 1 a 32 letras, dígitos, '_', '.' ou '-'."
    return None


def same_origin(websocket: WebSocket) -> bool:
    """A browser always sends Origin on WebSockets; refuse pages from other sites using this server."""
    origin = websocket.headers.get("origin")
    return origin is None or urlparse(origin).netloc == websocket.headers.get("host")


def create_app(cfg: Config, ssl_context: SSLContext | None = None, manager: SessionManager | None = None) -> Starlette:
    manager = manager or SessionManager(cfg.web.max_sessions)
    # The server may be configured to listen on every interface; as a client we reach it through loopback.
    chat_host = "127.0.0.1" if cfg.server.host in ("0.0.0.0", "::") else cfg.server.host
    chat_port = cfg.server.port
    bot_name = cfg.bot.name

    async def index(request: Request) -> Response:
        return FileResponse(STATIC / "index.html", headers={"Content-Security-Policy": CSP})

    async def chat_socket(websocket: WebSocket) -> None:
        if not same_origin(websocket):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            login = await asyncio.wait_for(websocket.receive_json(), LOGIN_TIMEOUT)
        except (asyncio.TimeoutError, WebSocketDisconnect, ValueError, KeyError):
            with contextlib.suppress(Exception):
                await websocket.close()
            return
        login = login if isinstance(login, dict) else {}
        name, tab = login.get("name"), login.get("tab")
        problem = name_problem(name)
        if problem:
            await websocket.send_json({"t": "login_failed", "reason": problem})
            await websocket.close()
            return
        tab = tab if isinstance(tab, str) and 0 < len(tab) <= 64 else websocket.headers.get("sec-websocket-key", "")

        loop = asyncio.get_running_loop()
        events: asyncio.Queue = asyncio.Queue()

        def emit(event: dict) -> None:  # called from the chat client's threads
            with contextlib.suppress(RuntimeError):  # the loop is gone while shutting down
                loop.call_soon_threadsafe(events.put_nowait, event)

        session = await asyncio.to_thread(
            manager.open,
            tab,
            lambda replaced: WebSession(name, chat_host, chat_port, ssl_context, bot_name, emit, replaced),
        )
        if session is None:
            await websocket.send_json({"t": "full", "limit": manager.max_sessions})
            await websocket.close()
            return
        session.start()
        pump = asyncio.create_task(send_events(events, websocket))
        try:
            while True:
                try:
                    command = await websocket.receive_json()
                except (ValueError, KeyError):
                    continue  # not JSON (or not text): ignore it
                if isinstance(command, dict):
                    session.handle_command(command)
        except WebSocketDisconnect:
            pass  # reload, closed tab or lost network (uvicorn's ping notices that one)
        finally:
            pump.cancel()
            await asyncio.to_thread(manager.release, session)

    async def send_events(events: asyncio.Queue, websocket: WebSocket) -> None:
        try:
            while True:
                event = await events.get()
                await websocket.send_json(event)
                if event.get("t") in ("login_failed", "closed"):  # nothing more will come on this socket
                    await websocket.close()
                    return
        except Exception:  # the socket is already closed; the receive loop handles the cleanup
            return

    async def upload(request: Request) -> Response:
        session = manager.get(request.path_params["session_id"])
        if session is None:
            return JSONResponse({"error": "Sessão não encontrada."}, status_code=404)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_FILE_BYTES:
            return JSONResponse({"error": "Arquivo grande demais."}, status_code=413)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_FILE_BYTES:
                return JSONResponse({"error": "Arquivo grande demais."}, status_code=413)
        try:
            info = await asyncio.to_thread(session.add_upload, request.query_params.get("name", "arquivo"), bytes(data))
        except UploadRefused as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(info)

    async def download(request: Request) -> Response:
        session = manager.get(request.path_params["session_id"])
        stored = session.download(request.path_params["token"]) if session else None
        if stored is None:
            return Response("Arquivo não encontrado.", status_code=404)
        mime = stored.mime if stored.mime not in ACTIVE_TYPES else "application/octet-stream"
        return Response(
            stored.data,
            media_type=mime,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(stored.name)}",
                "Content-Security-Policy": "sandbox",  # a downloaded HTML file must never run in this origin
            },
        )

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        loop.set_exception_handler(lambda lp, context: quiet_connection_resets(lp, context, previous))
        yield
        await asyncio.to_thread(manager.close_all)  # leave the chat for every browser still connected

    app = Starlette(
        routes=[
            Route("/", index),
            WebSocketRoute("/ws", chat_socket),
            Route("/upload/{session_id}", upload, methods=["POST"]),
            Route("/download/{session_id}/{token}", download),
            Mount("/static", StaticFiles(directory=STATIC), name="static"),
        ],
        middleware=[Middleware(SecurityHeaders)],
        lifespan=lifespan,
    )
    app.state.manager = manager
    return app
