"""A real client over real sockets: reconnecting resumes, and a new window with the same name gets the chat back."""

from __future__ import annotations

import pytest
from conftest import Peer, wait_for

from client.netclient import NetClient
from common.protocol import MsgType
from server.core import ChatServer


class Recorder:
    def __init__(self, port: int, name: str) -> None:
        self.messages = []
        self.states = []
        self.client = NetClient(
            "127.0.0.1", port, name, on_state=self.states.append, on_message=self.messages.append
        )

    def start(self):
        self.client.start()
        wait_for(lambda: "connected" in self.states, timeout=5)
        return self

    def texts(self, *types: MsgType) -> list[str]:
        wanted = types or (MsgType.MSG,)
        return [m.content for m in list(self.messages) if m.type in wanted]

    def stop(self) -> None:
        self.client.stop()
        self.client.join()


@pytest.fixture
def live_server():
    server = ChatServer("127.0.0.1", 0)
    server.start()
    yield server
    server.stop()


def test_a_dropped_client_reconnects_and_receives_only_what_it_missed(live_server):
    alice = Peer(live_server, "alice")
    bob = Recorder(live_server.port, "bob").start()
    try:
        alice.say("um")
        wait_for(lambda: "um" in bob.texts())

        live_server._registry["bob"].channel.close()  # a dropped connection (a kick would ban the name instead)
        wait_for(lambda: "reconnecting" in bob.states)
        alice.say("dois")
        alice.wait(MsgType.MSG, "dois")
        wait_for(lambda: bob.states.count("connected") == 2, timeout=6)

        wait_for(lambda: any(t.startswith("Conexão restabelecida") for t in bob.texts()), timeout=5)
        assert bob.texts().count("dois") == 1  # picked up from the server's history
        assert bob.texts().count("um") == 1  # and what it already had is not sent again
    finally:
        bob.stop()


def test_a_new_client_with_the_same_name_gets_the_chat_it_had_before(live_server):
    alice = Peer(live_server, "alice")
    first = Recorder(live_server.port, "bob").start()
    alice.say("um")
    wait_for(lambda: "um" in first.texts())
    alice.dm("bob", "só para o bob")
    wait_for(lambda: "só para o bob" in first.texts(MsgType.DM))
    first.stop()  # the window is closed
    alice.wait(MsgType.MSG, "bob saiu do chat")
    alice.say("enquanto isso")

    second = Recorder(live_server.port, "bob").start()  # a new window, the same name typed again
    try:
        wait_for(lambda: any(t.startswith("Bem-vindo(a) de volta, bob!") for t in second.texts()), timeout=5)
        assert {"um", "enquanto isso", "bob saiu do chat"} <= set(second.texts())
        assert second.texts(MsgType.DM) == ["só para o bob"]
    finally:
        second.stop()


def test_the_first_connection_of_a_client_asks_for_no_replay(live_server):
    alice = Peer(live_server, "alice")
    alice.say("antes de todos")
    alice.wait(MsgType.MSG, "antes de todos")
    bob = Recorder(live_server.port, "bob").start()
    try:
        alice.say("depois")
        wait_for(lambda: "depois" in bob.texts())
        assert "antes de todos" not in bob.texts()
    finally:
        bob.stop()
