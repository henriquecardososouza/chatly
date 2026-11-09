"""Stopping and starting the server again (the window's buttons) is not a new session: the program's is."""

from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from conftest import FakeChannel, Peer, RecordingObserver, wait_for
from PySide6.QtWidgets import QApplication

from common import protocol
from common.config import load_config
from common.protocol import MsgType
from server.core import ChatServer
from server.gui.main_window import ServerWindow
from server.main import build_server
from server.queue_manager import QueueManager


def contents(peer, *types):
    wanted = types or (MsgType.MSG,)
    return [m.content for m in list(peer.channel.sent) if m.type in wanted]


def join_again(server, name, since=None):
    peer = Peer.__new__(Peer)
    peer.name, peer.channel = name, FakeChannel()
    server.attach(peer.channel)
    peer.send(protocol.make(MsgType.HELLO, name, protocol.hello_content(name, "human", since)))
    wait_for(lambda: peer.got(MsgType.WELCOME) or peer.got(MsgType.ERROR))
    return peer


@pytest.fixture
def queue(tmp_path):
    manager = QueueManager(tmp_path / "chat.db")
    yield manager
    manager.stop()


def restart(queue, observer=None):
    server = ChatServer("127.0.0.1", 0, observer=observer, queue=queue)
    server.start()
    return server


def test_the_messages_survive_stopping_and_starting_the_server(queue):
    first = restart(queue)
    alice = Peer(first, "alice")
    wait_for(lambda: alice.got(MsgType.WELCOME))
    alice.say("dita antes de parar")
    wait_for(lambda: alice.got(MsgType.MSG, "dita antes de parar"))
    first.stop()
    assert queue.running  # the program's manager outlives the server

    observer = RecordingObserver()
    second = restart(queue, observer)
    try:
        assert queue.count() >= 2  # the join line and the message are still there
        assert any("Gerenciador de fila mantido" in text for _, text in observer.events)
        assert not any("iniciado" in text and "Gerenciador" in text for _, text in observer.events)  # not a new session
    finally:
        second.stop()


def test_a_name_that_was_here_before_the_restart_gets_its_chat_back(queue):
    first = restart(queue)
    ana, bia = Peer(first, "ana"), Peer(first, "bia")
    wait_for(lambda: bia.got(MsgType.WELCOME) and ana.got(MsgType.WELCOME))
    ana.say("mensagem antiga")
    bia.wait(MsgType.MSG, "mensagem antiga")
    ana.dm("bia", "só para a bia")
    bia.wait(MsgType.DM)
    first.stop()

    second = restart(queue)
    try:
        back = join_again(second, "bia")  # a page that logs in again after the restart
        wait_for(lambda: any(c.startswith("Bem-vindo(a) de volta, bia!") for c in contents(back)))
        assert "mensagem antiga" in contents(back) and contents(back, MsgType.DM) == ["só para a bia"]
    finally:
        second.stop()


def test_having_received_the_history_is_remembered_across_the_restart(queue):
    first = restart(queue)
    alice = Peer(first, "alice")
    wait_for(lambda: alice.got(MsgType.WELCOME))
    alice.say("antes")
    bia = Peer(first, "bia")
    wait_for(lambda: bia.got(MsgType.WELCOME))
    alice.say("/enviar-historico @bia")
    bia.wait(MsgType.MSG, "alice enviou o histórico da conversa para bia")
    first.stop()

    second = restart(queue)
    try:
        alice2, bia2 = join_again(second, "alice"), join_again(second, "bia")
        wait_for(lambda: "antes" in contents(bia2))  # she gets everything back, including what came before she joined
        alice2.say("/enviar-historico @bia")
        assert "já recebeu o histórico" in alice2.wait(MsgType.ERROR).content
    finally:
        second.stop()


def test_a_reply_to_a_message_from_before_the_restart_still_quotes_it(queue):
    first = restart(queue)
    alice = Peer(first, "alice")
    wait_for(lambda: alice.got(MsgType.WELCOME))
    alice.say("a pergunta original")
    original = alice.wait(MsgType.MSG, "a pergunta original")
    first.stop()

    second = restart(queue)
    try:
        alice2 = join_again(second, "alice")
        alice2.send(protocol.make(MsgType.MSG, "alice", "a resposta", reply_to=original.id))
        answer = alice2.wait(MsgType.MSG, "a resposta")
        assert answer.quote == {"from": "alice", "content": "a pergunta original"}
    finally:
        second.stop()


def test_the_database_is_replaced_only_when_the_program_starts(tmp_path):
    path = tmp_path / "chat.db"
    path.write_bytes(b"left over from the last time the program ran")
    queue = QueueManager(path)
    try:
        first = restart(queue)
        assert path.read_bytes()[:15] == b"SQLite format 3"  # the program's first start replaced it
        peer = Peer(first, "alice")
        wait_for(lambda: peer.got(MsgType.WELCOME))
        peer.say("fica")
        wait_for(lambda: peer.got(MsgType.MSG, "fica"))
        first.stop()
        second = restart(queue)
        try:
            assert any(m.content == "fica" for m in queue.recent_public())  # a second start did not wipe it
        finally:
            second.stop()
    finally:
        queue.stop()


def test_a_server_that_owns_its_manager_still_starts_a_new_session_each_time(tmp_path):
    path = tmp_path / "chat.db"
    server = ChatServer("127.0.0.1", 0, db_path=path)
    server.start()
    server.queue.put(protocol.make(MsgType.MSG, "x", "antiga", id="1"))
    server.queue.flush()
    server.stop()
    again = ChatServer("127.0.0.1", 0, db_path=path)
    again.start()
    try:
        assert again.queue.count() == 0
    finally:
        again.stop()


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_the_windows_stop_and_start_buttons_keep_the_history(qapp, queue):
    cfg = load_config()
    cfg.server.port = 0
    cfg.tls.enabled = False
    window = ServerWindow(lambda observer: build_server(cfg, observer, queue), "127.0.0.1:0", tls_enabled=False)
    window.show()
    try:
        window.start_server()
        peer = Peer(window.server, "alice")
        wait_for(lambda: peer.got(MsgType.WELCOME))
        peer.say("dita antes de parar")
        wait_for(lambda: peer.got(MsgType.MSG, "dita antes de parar"))
        window.stop_server()
        deadline = time.monotonic() + 5
        while window.toggle_button.text() != "Iniciar servidor" or not window.toggle_button.isEnabled():
            qapp.processEvents()
            assert time.monotonic() < deadline
        window.start_server()
        assert any(m.content == "dita antes de parar" for m in queue.recent_public())
        events = [window.events.row_at(i).text for i in range(window.events.rowCount())]
        assert any("Gerenciador de fila mantido" in text for text in events)
    finally:
        window.close()
        queue.stop()


def test_build_server_hands_the_programs_manager_to_every_server(queue):
    cfg = load_config()
    cfg.tls.enabled = False
    first, second = build_server(cfg, RecordingObserver(), queue), build_server(cfg, RecordingObserver(), queue)
    assert first.queue is queue and second.queue is queue
    assert build_server(cfg, RecordingObserver()).queue is not queue  # without one, each server has its own
