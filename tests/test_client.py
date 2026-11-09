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


def texts(window: ChatWindow) -> list[str]:
    return [m.text for m in items(window)]


def test_a_new_window_with_the_same_name_gets_the_chat_back_with_the_right_kinds(qapp, live_server):
    _, alice = open_window(qapp, live_server, "alice")
    bob_conn, bob = open_window(qapp, live_server, "bob")
    bob.input.setText("mensagem do bob")
    bob._send()
    pump(qapp, lambda: "mensagem do bob" in texts(alice))
    alice._set_target("bob")
    alice.input.setText("só para o bob")
    alice._send()
    pump(qapp, lambda: "só para o bob" in texts(bob))

    bob_conn.stop()  # the window is closed ...
    bob.close()
    pump(qapp, lambda: "bob saiu do chat" in texts(alice))

    _, again = open_window(qapp, live_server, "bob")  # ... and opened again, typing the same name
    pump(qapp, lambda: any(t.startswith("Bem-vindo(a) de volta, bob!") for t in texts(again)))
    shown = {m.text: m for m in items(again)}
    assert shown["mensagem do bob"].kind == OWN  # still recognised as his own message
    assert shown["só para o bob"].kind == OTHER and shown["só para o bob"].private_to == "bob"
    notice = next(m for m in items(again) if m.text.startswith("Bem-vindo(a) de volta, bob!"))
    assert notice.kind == SYSTEM
    alice.conn.stop()
    again.conn.stop()


def test_the_history_command_is_public_even_in_a_private_conversation_and_clears_the_box(qapp, live_server):
    _, alice = open_window(qapp, live_server, "alice")
    alice.input.setText("algo dito antes")
    alice._send()
    pump(qapp, lambda: "algo dito antes" in texts(alice))
    _, bob = open_window(qapp, live_server, "bob")
    pump(qapp, lambda: "bob entrou no chat" in texts(alice))

    alice._set_target("bob")  # a private conversation is open
    alice.input.setText("/enviar-historico @bob")
    alice._send()
    assert alice.input.text() == ""
    pump(qapp, lambda: "alice enviou o histórico da conversa para bob" in texts(bob))
    assert "algo dito antes" in texts(bob)
    assert "/enviar-historico @bob" not in texts(alice) + texts(bob)
    assert alice._dm_target == "bob"  # the conversation stays as it was
    alice.conn.stop()
    bob.conn.stop()


# ---- replayed history goes where it belongs, by time -----------------------------------------------

from client.gui.widgets import ChatMessage, MessageModel  # noqa: E402
from common import protocol  # noqa: E402


def stamped(kind, text, ts):
    return ChatMessage(kind, text, "x", ts)


def order(model):
    return [model.data(model.index(i), MessageRole).text for i in range(model.rowCount())]


def test_live_messages_go_last_and_replayed_ones_among_the_older(qapp):
    model = MessageModel()
    for text, ts in (("b", 20.0), ("d", 40.0)):
        model.place(stamped(OTHER, text, ts))
    model.place(stamped(OTHER, "e", 50.0))  # live: newest
    model.place(stamped(OTHER, "a", 10.0))  # history: oldest of all
    model.place(stamped(OTHER, "c", 30.0))  # history: in between
    assert order(model) == ["a", "b", "c", "d", "e"]
    model.place(stamped(OTHER, "e2", 50.0))  # the same time: after the one already there
    assert order(model)[-2:] == ["e", "e2"]


def test_local_lines_never_take_part_in_the_ordering(qapp):
    model = MessageModel()
    model.place(stamped(OTHER, "b", 20.0))
    model.append(ChatMessage(ERROR, "erro local"))  # stamped with this machine's clock, which says nothing about the server's
    model.place(stamped(OTHER, "c", 30.0))
    model.place(stamped(OTHER, "a", 10.0))  # history goes above the oldest placed message, not after the local line
    assert order(model) == ["a", "b", "erro local", "c"]
    model.append(ChatMessage(SYSTEM, "Reconectado"))
    model.place(stamped(OTHER, "bb", 25.0))
    assert order(model) == ["a", "b", "bb", "erro local", "c", "Reconectado"]


def test_a_replayed_question_keeps_its_thinking_bubble_and_answer_next_to_it(qapp):
    conn = ChatConnection("127.0.0.1", 1, "ana")
    window = ChatWindow(conn)
    window.show()
    window.handle_message(protocol.make(MsgType.MSG, "bia", "sempre ao vivo"))  # something live, newest
    old = protocol.make(MsgType.BOT_REQ, "ana", "pergunta antiga", to="bot", req_id="r1")
    object.__setattr__(old, "ts", 1_000.0)
    window.handle_message(old)
    reply = protocol.make(MsgType.BOT_RESP, "bot", "resposta antiga", req_id="r1")
    window.handle_message(reply)
    seen = texts(window)
    assert seen.index("@bot pergunta antiga") < seen.index("resposta antiga") < seen.index("sempre ao vivo")
    assert seen.index("resposta antiga") == seen.index("@bot pergunta antiga") + 1  # right under the question
    assert THINKING not in kinds(window)  # the bubble was resolved in place
    window.close()


def test_history_sent_to_an_open_window_goes_above_what_it_already_has(qapp, live_server):
    _, alice = open_window(qapp, live_server, "alice")
    alice.input.setText("antes do bob")
    alice._send()
    pump(qapp, lambda: "antes do bob" in texts(alice))
    _, bob = open_window(qapp, live_server, "bob")
    pump(qapp, lambda: "bob entrou no chat" in texts(bob))
    alice.input.setText("/enviar-historico @bob")
    alice._send()
    line = "alice enviou o histórico da conversa para bob"
    pump(qapp, lambda: line in texts(bob))
    shown = texts(bob)
    assert shown.index("antes do bob") < shown.index("bob entrou no chat")  # the past is on top
    assert shown[-1] == line  # and the badge sits where it happened, at the bottom
    assert items(bob)[-1].kind == SYSTEM
    assert line in texts(alice)  # the sender sees it too
    alice.conn.stop()
    bob.conn.stop()


# ---- the "@" menu in the real window ---------------------------------------------------------------


def test_the_window_offers_the_people_online_when_typing_an_at_sign(qapp, live_server):
    _, alice = open_window(qapp, live_server, "alice")
    _, bob = open_window(qapp, live_server, "bob")
    pump(qapp, lambda: alice.users.count() == 2)
    alice.input.setFocus()
    from PySide6.QtTest import QTest

    QTest.keyClicks(alice.input, "@b")
    assert alice.input.menu_visible and alice.input.menu_entries() == ["bob"]
    alice.input.clear()
    QTest.keyClicks(alice.input, "/")
    assert alice.input.menu_entries()[0].startswith("/enviar-historico")
    alice.conn.stop()
    bob.conn.stop()
