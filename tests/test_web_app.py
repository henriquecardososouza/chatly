"""The web app end to end: real uvicorn, real WebSocket clients, real chat server and bot."""

import asyncio
import base64
import contextlib
import json
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from bot.bot_client import BotClient
from bot.llm import StubLLM
from common import protocol
from common.config import Config
from common.files import chunk_messages
from common.protocol import MAX_FILE_BYTES, MsgType
from server.core import ChatServer
from web import app as app_module
from web.app import SessionManager, create_app
from web.main import GRACEFUL_SHUTDOWN, MAX_COMMAND_BYTES, PING_INTERVAL, PING_TIMEOUT, server_config

from conftest import Peer, RecordingObserver, wait_for


class Stack:
    def __init__(self, chat, base_port, manager, uvicorn_server, thread):
        self.chat, self.port, self.manager = chat, base_port, manager
        self.uvicorn, self.thread = uvicorn_server, thread
        self.url = f"http://127.0.0.1:{base_port}"
        self.sockets = []
        self._open = contextlib.ExitStack()  # every WebSocket client is closed when the stack stops

    def ws(self, origin=None):
        return self._open.enter_context(connect(f"ws://127.0.0.1:{self.port}/ws", origin=origin, open_timeout=5))

    def humans(self):
        return sorted(p.name for p in self.chat.participants() if p.role == "human")

    def stop(self):
        self._open.close()
        for sock in self.sockets:
            sock.close()
        self.uvicorn.should_exit = True
        self.thread.join(timeout=10)
        assert not self.thread.is_alive(), "the web server did not shut down"


def start_stack(max_sessions=15, ping=(0.5, 0.5)):
    chat = ChatServer(host="127.0.0.1", port=0, observer=RecordingObserver())
    chat.start()
    cfg = Config()
    cfg.server.host, cfg.server.port, cfg.web.max_sessions = "127.0.0.1", chat.port, max_sessions
    manager = SessionManager(max_sessions)
    # The same settings as `python -m web`, except for a free port and quick pings.
    config = server_config(
        create_app(cfg, None, manager), "127.0.0.1", 0, ws_ping_interval=ping[0], ws_ping_timeout=ping[1],
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for(lambda: server.started, timeout=10)
    port = server.servers[0].sockets[0].getsockname()[1]
    return Stack(chat, port, manager, server, thread)


@pytest.fixture
def stack():
    s = start_stack()
    yield s
    s.stop()
    s.chat.stop()


def login(ws, name, tab="tab-1"):
    ws.send(json.dumps({"t": "login", "name": name, "tab": tab}))


def recv_until(ws, predicate, timeout=5.0):
    """Read events until one satisfies `predicate`; returns it (and everything seen before it)."""
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        event = json.loads(ws.recv(timeout=max(deadline - time.monotonic(), 0.05)))
        seen.append(event)
        if predicate(event):
            return event, seen
    raise AssertionError(f"event not received; saw {seen}")


def join_as(stack, name, tab=None, origin=None):
    ws = stack.ws(origin)
    login(ws, name, tab or f"tab-{name}")
    ready, _ = recv_until(ws, lambda e: e["t"] == "ready")
    return ws, ready


def has_event(ws, kind, timeout=3.0):
    try:
        recv_until(ws, lambda e: e["t"] == kind, timeout)
        return True
    except (AssertionError, TimeoutError, ConnectionClosed):
        return False


# ---- serving the page ---------------------------------------------------------------------


def test_the_page_and_its_assets_are_served_with_safe_headers(stack):
    index = httpx.get(stack.url + "/")
    assert index.status_code == 200 and "<title>Chatly</title>" in index.text
    assert "script-src 'self'" in index.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in index.headers["content-security-policy"]
    assert index.headers["x-content-type-options"] == "nosniff" and index.headers["referrer-policy"] == "no-referrer"
    for path in ("/static/app.js", "/static/style.css", "/static/vendor/markdown-it.min.js"):
        assert httpx.get(stack.url + path).status_code == 200, path
    assert httpx.get(stack.url + "/static/../config.toml").status_code == 404
    assert httpx.get(stack.url + "/nada").status_code == 404


def test_the_page_has_no_inline_script_or_style(stack):
    html = httpx.get(stack.url + "/").text.lower()
    assert "<style" not in html and ' style="' not in html
    assert all("src=" in tag for tag in html.split("<script")[1:] for tag in [tag.split(">")[0]])


def test_the_page_has_an_icon_so_browsers_do_not_hit_a_404(stack):
    assert 'rel="icon"' in httpx.get(stack.url + "/").text
    assert httpx.get(stack.url + "/static/favicon.svg").status_code == 200


def test_the_server_settings_bound_pings_command_size_and_a_stuck_shutdown():
    config = server_config(object(), "0.0.0.0", 9000)
    assert (config.host, config.port) == ("0.0.0.0", 9000)
    assert (config.ws_ping_interval, config.ws_ping_timeout) == (PING_INTERVAL, PING_TIMEOUT)
    assert config.ws_max_size == MAX_COMMAND_BYTES
    # a connection leaked by a Windows asyncio bug must not be able to hang Ctrl+C forever
    assert config.timeout_graceful_shutdown == GRACEFUL_SHUTDOWN and 0 < GRACEFUL_SHUTDOWN <= 10


def test_windows_connection_reset_noise_is_swallowed_but_real_errors_are_not():
    seen = []
    loop = asyncio.new_event_loop()
    try:
        app_module.quiet_connection_resets(loop, {"exception": ConnectionResetError("reset")}, lambda lp, c: seen.append(c))
        assert seen == []
        error = {"exception": RuntimeError("de verdade"), "message": "algo quebrou"}
        app_module.quiet_connection_resets(loop, error, lambda lp, c: seen.append(c))
        assert seen == [error]
    finally:
        loop.close()


# ---- the session lifecycle ----------------------------------------------------------------


def test_logging_in_creates_a_chat_client_and_closing_the_page_removes_it(stack):
    ws, ready = join_as(stack, "alice")
    assert ready["name"] == "alice" and ready["bot"] == "bot" and ready["tls"] is False
    assert stack.humans() == ["alice"] and stack.manager.count == 1
    recv_until(ws, lambda e: e["t"] == "users")

    ws.close()  # a reload or a closed tab
    wait_for(lambda: stack.humans() == [])
    wait_for(lambda: stack.manager.count == 0)


def test_messages_flow_both_ways_between_the_browser_and_the_chat(stack):
    ws, _ = join_as(stack, "alice")
    bob = Peer(stack.chat, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))
    ws.send(json.dumps({"t": "send", "text": "oi pessoal"}))
    bob.wait(MsgType.MSG, "oi pessoal")

    bob.say("oi alice")
    event, _ = recv_until(ws, lambda e: e["t"] == "msg" and e["m"]["text"] == "oi alice")
    assert event["m"]["kind"] == "other" and event["m"]["sender"] == "bob"


def test_an_invalid_name_is_refused_and_the_socket_closes(stack):
    ws = stack.ws()
    login(ws, "nome inválido!")
    event, _ = recv_until(ws, lambda e: e["t"] == "login_failed")
    assert "nome" in event["reason"]
    with pytest.raises(ConnectionClosed):
        ws.recv(timeout=3)
    assert stack.manager.count == 0


@pytest.mark.parametrize("name", ["", "server", "a" * 33, None, 5, ["x"]])
def test_reserved_empty_long_or_malformed_names_are_refused(stack, name):
    ws = stack.ws()
    ws.send(json.dumps({"t": "login", "name": name, "tab": "t"}))
    assert has_event(ws, "login_failed")
    assert stack.manager.count == 0


def test_a_taken_name_is_reported_on_the_page(stack):
    join_as(stack, "alice", tab="tab-a")
    ws = stack.ws()
    login(ws, "alice", tab="another-tab")
    event, _ = recv_until(ws, lambda e: e["t"] == "login_failed")
    assert "em uso" in event["reason"]


def test_a_chat_server_that_is_down_is_reported_on_the_page(stack):
    stack.chat.stop()
    ws = stack.ws()
    login(ws, "alice")
    event, _ = recv_until(ws, lambda e: e["t"] == "login_failed", timeout=8)
    assert "recusada" in event["reason"]


def test_a_page_that_never_logs_in_is_dropped(stack, monkeypatch):
    monkeypatch.setattr(app_module, "LOGIN_TIMEOUT", 0.3)
    ws = stack.ws()
    with pytest.raises(ConnectionClosed):
        ws.recv(timeout=3)


def test_garbage_from_the_browser_does_not_break_the_session(stack):
    ws, _ = join_as(stack, "alice")
    for junk in ("isto não é json", "[1, 2]", "42", '{"t": "send", "text": 5}', '{"t": "nada"}'):
        ws.send(junk)
    ws.send(json.dumps({"t": "send", "text": "ainda funciona"}))
    recv_until(ws, lambda e: e["t"] == "msg" and e["m"]["text"] == "ainda funciona")


def test_oversized_commands_are_refused(stack):
    ws, _ = join_as(stack, "alice")
    ws.send(json.dumps({"t": "send", "text": "x" * (2 * 1024 * 1024)}))
    with pytest.raises(ConnectionClosed):
        for _ in range(20):
            ws.recv(timeout=3)
    wait_for(lambda: stack.humans() == [])


# ---- limits and reload --------------------------------------------------------------------


def test_the_session_limit_is_enforced_and_frees_up():
    s = start_stack(max_sessions=2)
    try:
        first, _ = join_as(s, "ana")
        join_as(s, "rui")
        ws = s.ws()
        login(ws, "bia")
        full, _ = recv_until(ws, lambda e: e["t"] == "full")
        assert full["limit"] == 2 and s.humans() == ["ana", "rui"]

        first.close()
        wait_for(lambda: s.manager.count == 1)
        join_as(s, "bia")
        assert s.humans() == ["bia", "rui"]
    finally:
        s.stop()
        s.chat.stop()


def test_reloading_a_tab_replaces_its_session_even_with_the_same_name(stack):
    old, _ = join_as(stack, "alice", tab="reloaded-tab")
    new, ready = join_as(stack, "alice", tab="reloaded-tab")  # the same tab, back after a reload
    assert ready["name"] == "alice"
    assert stack.humans() == ["alice"] and stack.manager.count == 1
    notice, _ = recv_until(old, lambda e: e["t"] == "closed")  # the page that was cut off is told why
    assert "substituída" in notice["reason"]
    with pytest.raises(ConnectionClosed):
        old.recv(timeout=3)


def test_a_reload_does_not_count_against_the_session_limit():
    s = start_stack(max_sessions=1)
    try:
        join_as(s, "ana", tab="t")
        join_as(s, "ana", tab="t")
        assert s.manager.count == 1
    finally:
        s.stop()
        s.chat.stop()


def test_different_tabs_are_different_users(stack):
    join_as(stack, "ana", tab="tab-1")
    join_as(stack, "rui", tab="tab-2")
    assert stack.humans() == ["ana", "rui"]


# ---- connection safety --------------------------------------------------------------------


def test_pages_from_other_sites_are_refused(stack):
    with pytest.raises(InvalidStatus):
        stack.ws(origin="http://evil.example")
    assert stack.humans() == []
    ws, _ = join_as(stack, "alice", origin=f"http://127.0.0.1:{stack.port}")  # the same site is fine
    assert ws


def raw_login(port, name):
    """A WebSocket client that logs in and then never answers pings: a browser that vanished mid-connection."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(
        (
            f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
    )
    response = b""
    while b"\r\n\r\n" not in response:
        response += sock.recv(1024)
    payload = json.dumps({"t": "login", "name": name, "tab": "ghost"}).encode()
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes([0x81, 0x80 | len(payload)]) + mask + masked)
    return sock


def test_a_browser_that_goes_silent_is_reaped_by_the_heartbeat(stack):
    ghost = raw_login(stack.port, "ghost")
    stack.sockets.append(ghost)
    wait_for(lambda: stack.humans() == ["ghost"])
    # The TCP connection stays open, but nothing answers the pings: the session must end by itself.
    wait_for(lambda: stack.humans() == [], timeout=8)
    assert stack.manager.count == 0


def test_stopping_the_web_app_makes_every_browser_leave_the_chat():
    s = start_stack()
    try:
        join_as(s, "ana")
        join_as(s, "rui")
        assert s.humans() == ["ana", "rui"]
        s.uvicorn.should_exit = True
        s.thread.join(timeout=10)
        wait_for(lambda: s.humans() == [])
    finally:
        s.chat.stop()


# ---- bot, uploads and downloads -----------------------------------------------------------


@pytest.fixture
def with_bot(stack):
    bot = BotClient("127.0.0.1", stack.chat.port, "bot", StubLLM())
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    wait_for(lambda: any(p.role == "bot" for p in stack.chat.participants()))
    yield bot
    bot.stop()
    thread.join(timeout=3)


def test_asking_the_bot_through_the_browser(stack, with_bot):
    ws, _ = join_as(stack, "alice")
    ws.send(json.dumps({"t": "send", "text": "@bot olá!"}))
    event, _ = recv_until(ws, lambda e: e["t"] == "resolve")
    assert event["m"]["kind"] == "bot" and "olá!" in event["m"]["text"]


def upload(stack, session_id, data, name="ata.txt"):
    return httpx.post(f"{stack.url}/upload/{session_id}", params={"name": name}, content=data)


def test_uploading_and_sharing_a_file_with_the_chat(stack):
    ws, ready = join_as(stack, "alice")
    bob = Peer(stack.chat, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))

    response = upload(stack, ready["session"], "conteúdo da ata".encode(), name="ata final.txt")
    info = response.json()
    assert response.status_code == 200 and info["name"] == "ata final.txt" and info["size"] == len("conteúdo da ata".encode())
    ws.send(json.dumps({"t": "send", "text": "segue", "uploads": [info["id"]]}))
    shared = bob.wait(MsgType.MSG, "segue")
    assert shared.files[0]["name"] == "ata final.txt"
    assert bob.wait(MsgType.FILE).sender == "alice"


def test_upload_errors(stack):
    _, ready = join_as(stack, "alice")
    sid = ready["session"]
    assert upload(stack, "sessao-inexistente", b"x").status_code == 404
    assert upload(stack, sid, b"").status_code == 400
    too_big = upload(stack, sid, bytes(MAX_FILE_BYTES + 1))
    assert too_big.status_code == 413
    for i in range(5):
        assert upload(stack, sid, b"x", name=f"f{i}.txt").status_code == 200
    sixth = upload(stack, sid, b"x", name="f5.txt")
    assert sixth.status_code == 400 and "no máximo" in sixth.json()["error"]


def share_to(stack, ws_name, peer, data, name, text="arquivo"):
    for chunk in chunk_messages(peer.name, "f1", name, "text/html" if name.endswith(".html") else "text/plain", data, to=None):
        peer.send(chunk)
    peer.send(
        protocol.make(MsgType.MSG, peer.name, text, files=[{"id": "f1", "name": name, "size": len(data), "mime": "text/plain"}])
    )


def test_downloading_a_file_shared_by_someone_else(stack):
    ws, _ = join_as(stack, "alice")
    bob = Peer(stack.chat, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))
    data = "relatório fiel".encode()
    share_to(stack, "alice", bob, data, "relatório.txt")
    event, _ = recv_until(ws, lambda e: e["t"] == "msg" and e["m"]["text"] == "arquivo")
    (chip,) = event["m"]["files"]

    response = httpx.get(stack.url + chip["url"])
    assert response.status_code == 200 and response.content == data
    assert response.headers["content-disposition"].startswith("attachment; filename*=UTF-8''relat%C3%B3rio.txt")
    assert response.headers["content-security-policy"] == "sandbox"


def test_downloaded_html_never_runs_in_the_page_origin(stack):
    ws, _ = join_as(stack, "alice")
    bob = Peer(stack.chat, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))
    share_to(stack, "alice", bob, b"<script>alert(1)</script>", "malicioso.html", text="html")
    event, _ = recv_until(ws, lambda e: e["t"] == "msg" and e["m"]["text"] == "html")
    response = httpx.get(stack.url + event["m"]["files"][0]["url"])
    assert response.headers["content-type"].startswith("application/octet-stream")
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_downloads_are_private_to_their_session(stack):
    ws, ready = join_as(stack, "alice")
    other_ws, other = join_as(stack, "carol")
    bob = Peer(stack.chat, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))
    share_to(stack, "alice", bob, b"segredo", "a.txt")
    event, _ = recv_until(ws, lambda e: e["t"] == "msg" and e["m"]["text"] == "arquivo")
    url = event["m"]["files"][0]["url"]
    token = url.rsplit("/", 1)[1]

    assert httpx.get(stack.url + url).status_code == 200
    assert httpx.get(f"{stack.url}/download/{other['session']}/{token}").status_code == 404  # another session
    assert httpx.get(f"{stack.url}/download/{ready['session']}/token-errado").status_code == 404
    assert httpx.get(f"{stack.url}/download/{ready['session']}/..%2F..%2Fconfig.toml").status_code == 404


def test_downloads_disappear_when_the_session_ends(stack):
    ws, _ = join_as(stack, "alice")
    bob = Peer(stack.chat, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))
    share_to(stack, "alice", bob, b"efemero", "a.txt")
    event, _ = recv_until(ws, lambda e: e["t"] == "msg" and e["m"]["text"] == "arquivo")
    url = event["m"]["files"][0]["url"]
    assert httpx.get(stack.url + url).status_code == 200
    ws.close()
    wait_for(lambda: stack.manager.count == 0)
    assert httpx.get(stack.url + url).status_code == 404


def test_bot_generated_files_download_through_the_browser(stack, with_bot):
    ws, _ = join_as(stack, "alice")
    ws.send(json.dumps({"t": "send", "text": "@bot /arquivo"}))
    event, _ = recv_until(ws, lambda e: e["t"] == "resolve")
    (chip,) = event["m"]["files"]
    response = httpx.get(stack.url + chip["url"])
    assert response.status_code == 200 and response.content.startswith(b"%PDF-")
