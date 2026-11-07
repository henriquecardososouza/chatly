import os
import socket
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from client.connection import ChatConnection
from client.gui.chat_window import ChatWindow
from client.gui.widgets import BOT, ERROR, OTHER, OWN, SYSTEM, THINKING, MessageRole
from common.protocol import MsgType
from server.core import ChatServer

from conftest import Peer, RecordingObserver


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def pump(qapp, predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        qapp.processEvents()
        time.sleep(0.01)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server():
    srv = ChatServer(host="127.0.0.1", port=0, observer=RecordingObserver())
    srv.start()
    yield srv
    srv.stop()


def kinds(window: ChatWindow) -> list[str]:
    return [window.model.data(window.model.index(i), MessageRole).kind for i in range(window.model.rowCount())]


def items(window: ChatWindow):
    return [window.model.data(window.model.index(i), MessageRole) for i in range(window.model.rowCount())]


def open_window(qapp, server, name):
    conn = ChatConnection("127.0.0.1", server.port, name)
    window = ChatWindow(conn)
    window.show()
    conn.start()
    pump(qapp, lambda: window.users.count() >= 1)
    return conn, window


def test_connection_reports_state_and_roster(qapp, live_server):
    conn, window = open_window(qapp, live_server, "alice")
    assert window.status_text.text() == "Conectado"
    assert window.users.item(0).text() == "alice (você)"
    conn.stop()


def test_refused_connection_fails_the_login(qapp):
    conn = ChatConnection("127.0.0.1", free_port(), "alice")
    reasons: list[str] = []
    conn.login_failed.connect(reasons.append)
    conn.start()
    pump(qapp, lambda: reasons)
    conn.stop()


def test_duplicate_name_fails_the_login(qapp, live_server):
    first, _ = open_window(qapp, live_server, "alice")
    second = ChatConnection("127.0.0.1", live_server.port, "alice")
    reasons: list[str] = []
    second.login_failed.connect(reasons.append)
    second.start()
    pump(qapp, lambda: reasons)
    assert "em uso" in reasons[0]
    first.stop()
    second.stop()


def test_public_and_private_messages_render_with_the_right_kinds(qapp, live_server):
    _, alice = open_window(qapp, live_server, "alice")
    _, bob = open_window(qapp, live_server, "bob")

    alice.input.setText("hello everyone")
    alice._send()
    pump(qapp, lambda: OTHER in kinds(bob) and OWN in kinds(alice))

    alice._set_target("bob")
    alice.input.setText("secret")
    alice._send()
    pump(qapp, lambda: any(m.private_to == "bob" for m in items(alice)))
    pump(qapp, lambda: any(m.private_to == "bob" and m.kind == OTHER for m in items(bob)))
    assert SYSTEM in kinds(alice)  # "bob entrou no chat"
    alice.conn.stop()
    bob.conn.stop()


def test_bot_round_trip_replaces_thinking_bubble_and_keeps_question(qapp, live_server):
    bot = Peer(live_server, "bot", "bot")
    _, alice = open_window(qapp, live_server, "alice")

    alice.input.setText("@bot what is a socket?")
    alice._send()
    request = bot.wait(MsgType.BOT_REQ)
    pump(qapp, lambda: THINKING in kinds(alice))
    assert alice.thinking_timer.isActive()

    bot.reply(request.req_id, "An endpoint for communication.")
    pump(qapp, lambda: BOT in kinds(alice))
    assert THINKING not in kinds(alice)
    answer = next(m for m in items(alice) if m.kind == BOT)
    assert answer.question == "what is a socket?"
    assert answer.private_to == "alice"
    assert not alice.thinking_timer.isActive()
    alice.conn.stop()


def test_typing_stays_enabled_while_the_bot_is_thinking(qapp, live_server):
    Peer(live_server, "bot", "bot")
    _, alice = open_window(qapp, live_server, "alice")
    alice.input.setText("@bot slow one")
    alice._send()
    pump(qapp, lambda: THINKING in kinds(alice))
    assert alice.input.isEnabled()
    alice.conn.stop()


def test_bot_error_resolves_thinking_with_an_error_bubble(qapp, live_server):
    bot = Peer(live_server, "bot", "bot")
    _, alice = open_window(qapp, live_server, "alice")
    alice.input.setText("@bot hi")
    alice._send()
    request = bot.wait(MsgType.BOT_REQ)
    bot.reply(request.req_id, "LLM timed out", MsgType.BOT_ERR)
    pump(qapp, lambda: ERROR in kinds(alice))
    assert THINKING not in kinds(alice)
    alice.conn.stop()


def test_client_reconnects_after_the_server_restarts(qapp):
    port = free_port()
    server = ChatServer(host="127.0.0.1", port=port)
    server.start()
    conn, window = open_window(qapp, server, "alice")

    server.stop()
    pump(qapp, lambda: window.status_text.text() == "Reconectando…")
    assert not window.input.isEnabled()

    server = ChatServer(host="127.0.0.1", port=port)
    server.start()
    try:
        pump(qapp, lambda: window.status_text.text() == "Conectado", timeout=8)
        assert window.input.isEnabled()
        assert "Reconectado" in [m.text for m in items(window)]
    finally:
        conn.stop()
        server.stop()
