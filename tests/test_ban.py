"""Kicking someone bans the name: the client goes back to its login, and that name is refused from then on."""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from conftest import Peer, wait_for

from client.netclient import NetClient
from common import protocol
from common.protocol import BANNED, MsgType
from server.core import ChatServer
from server.queue_manager import QueueManager


def test_the_banned_text_is_the_one_the_user_asked_for():
    assert BANNED == "Usuário banido do servidor"


# ---- the server ---------------------------------------------------------------------------------


def test_a_kicked_person_is_told_they_are_banned_and_disconnected(server, connect):
    alice, bob = connect("alice"), connect("bob")
    assert server.kick("bob")
    assert bob.wait(MsgType.ERROR).content == BANNED
    wait_for(lambda: bob.channel.closed)
    wait_for(lambda: [p.name for p in server.participants()] == ["alice"])
    assert server.queue.is_banned("bob") and server.queue.banned() == ["bob"]


def test_a_banned_name_cannot_come_back_in_any_case_but_others_can(server, connect):
    connect("alice"), connect("bob")
    server.kick("bob")
    for attempt in ("bob", "BOB", "Bob"):
        peer = Peer(server, attempt)
        assert peer.wait(MsgType.ERROR).content == BANNED  # refused at the door
        assert not peer.got(MsgType.WELCOME)
    carol = connect("carol")
    assert carol.got(MsgType.WELCOME)


def test_kicking_someone_who_is_not_there_bans_nobody(server, connect):
    connect("alice")
    assert not server.kick("ninguem")
    assert server.queue.banned() == []
    assert connect("ninguem").got(MsgType.WELCOME)


def test_the_ban_is_recorded_in_the_events_and_in_the_database(server, observer, connect):
    connect("bob")
    server.kick("bob")
    assert any("Expulsando bob" in text and "banido" in text for _, text in observer.events)
    assert [(level, text) for level, text in observer.events if "Recusado bob" in text] == []
    Peer(server, "bob")
    wait_for(lambda: any("Recusado bob" in text and BANNED in text for _, text in observer.events))


def test_an_unbanned_name_is_welcome_again(server, connect):
    connect("bob")
    server.kick("bob")
    assert server.queue.unban("BOB") and not server.queue.unban("bob")
    assert connect("bob").got(MsgType.WELCOME)


def test_the_ban_survives_stopping_and_starting_the_server_again(tmp_path):
    queue = QueueManager(tmp_path / "chat.db")
    first = ChatServer("127.0.0.1", 0, queue=queue)
    first.start()
    bob = Peer(first, "bob")
    wait_for(lambda: bob.got(MsgType.WELCOME))
    first.kick("bob")
    first.stop()
    second = ChatServer("127.0.0.1", 0, queue=queue)
    second.start()
    try:
        assert Peer(second, "bob").wait(MsgType.ERROR).content == BANNED
    finally:
        second.stop()
        queue.stop()


# ---- the client: no reconnecting, back to the login -----------------------------------------------


@pytest.fixture
def live_server():
    server = ChatServer("127.0.0.1", 0)
    server.start()
    yield server
    server.stop()


class Recorder:
    def __init__(self, port, name):
        self.states, self.failures, self.messages = [], [], []
        self.client = NetClient(
            "127.0.0.1", port, name, on_state=self.states.append, on_login_failed=self.failures.append,
            on_message=self.messages.append,
        )

    def start(self):
        self.client.start()
        return self

    def stop(self):
        self.client.stop()
        self.client.join()


def test_a_kicked_client_stops_reconnecting_and_reports_the_ban(live_server):
    bob = Recorder(live_server.port, "bob").start()
    try:
        wait_for(lambda: "connected" in bob.states)
        assert live_server.kick("bob")
        wait_for(lambda: bob.failures == [BANNED], timeout=3)  # at once, without waiting for a retry
        time.sleep(2.5)  # longer than the first retry delay
        assert bob.states.count("connected") == 1 and "reconnecting" not in bob.states
        assert not bob.client.connected
        assert not any(m.type is MsgType.ERROR for m in bob.messages)  # the ban is not shown as a chat error
        assert [p.name for p in live_server.participants()] == []  # and it did not sneak back in
    finally:
        bob.stop()


def test_logging_in_with_a_banned_name_fails_with_the_ban(live_server):
    first = Recorder(live_server.port, "bob").start()
    wait_for(lambda: "connected" in first.states)
    live_server.kick("bob")
    wait_for(lambda: first.failures)
    again = Recorder(live_server.port, "bob").start()
    try:
        wait_for(lambda: again.failures == [BANNED], timeout=3)
        assert "connected" not in again.states
    finally:
        again.stop()
        first.stop()


def test_a_dropped_connection_still_reconnects_only_a_ban_stops_it(live_server):
    bob = Recorder(live_server.port, "bob").start()
    try:
        wait_for(lambda: "connected" in bob.states)
        live_server._registry["bob"].channel.close()
        wait_for(lambda: bob.states.count("connected") == 2, timeout=6)
        assert bob.failures == []
    finally:
        bob.stop()


def test_a_client_banned_while_the_server_was_down_learns_it_when_it_comes_back(tmp_path):
    queue = QueueManager()
    first = ChatServer("127.0.0.1", 0, queue=queue)
    first.start()
    port = first.port
    bob = Recorder(port, "bob").start()
    try:
        wait_for(lambda: "connected" in bob.states)
        queue.ban("bob")  # banned, e.g. by an earlier kick
        first.stop()
        wait_for(lambda: "reconnecting" in bob.states)
        second = ChatServer("127.0.0.1", port, queue=queue)
        second.start()
        try:
            wait_for(lambda: bob.failures == [BANNED], timeout=8)  # its next attempt is refused for good
        finally:
            second.stop()
    finally:
        bob.stop()
        queue.stop()


# ---- the windows: back to the login ----------------------------------------------------------------


def pump(qapp, predicate, timeout=6.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met in time"
        qapp.processEvents()
        time.sleep(0.01)


def test_a_kicked_desktop_client_goes_back_to_the_login_and_says_why(live_server, monkeypatch):
    from client.main import ClientApp
    from common.config import Config

    qapp = QApplication.instance() or QApplication([])
    cfg = Config()
    cfg.server.host, cfg.server.port = "127.0.0.1", live_server.port
    cfg.tls.enabled = False
    client = ClientApp(qapp, cfg, "bob")
    shown = []
    monkeypatch.setattr(ClientApp, "show_login", lambda self, error=None: shown.append(error))
    client.open_chat()
    try:
        pump(qapp, lambda: client.window is not None and "bob" in [p.name for p in live_server.participants()])
        live_server.kick("bob")
        pump(qapp, lambda: shown)
        assert BANNED in shown[0]
        assert client.window is None  # the chat window is gone: only the login is left
        assert not client.app.closingDown()  # and the program did not quit
    finally:
        if client.window is not None:
            client.window.close()


def test_a_kicked_page_hears_about_it_and_so_does_a_second_try(live_server):
    from web.session import WebSession

    events = []
    session = WebSession("bob", "127.0.0.1", live_server.port, None, "bot", events.append)
    session.start()
    try:
        wait_for(lambda: any(e["t"] == "ready" for e in events))
        live_server.kick("bob")
        wait_for(lambda: any(e["t"] == "login_failed" for e in events), timeout=4)
        assert [e["reason"] for e in events if e["t"] == "login_failed"] == [BANNED]
        again_events = []
        again = WebSession("bob", "127.0.0.1", live_server.port, None, "bot", again_events.append)
        again.start()
        try:
            wait_for(lambda: any(e["t"] == "login_failed" for e in again_events), timeout=4)
            assert [e["reason"] for e in again_events if e["t"] == "login_failed"] == [BANNED]
        finally:
            again.close()
    finally:
        session.close()


from PySide6.QtWidgets import QApplication  # noqa: E402
