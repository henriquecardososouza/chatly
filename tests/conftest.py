from __future__ import annotations

import queue
import time
from collections.abc import Callable

import pytest

from common import protocol
from common.netio import ConnectionClosed
from common.protocol import Message, MsgType
from server.core import ChatServer, ParticipantInfo, ServerObserver

_EOF = object()


def wait_for(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.005)


class FakeChannel:
    """In-memory stand-in for netio.Channel: tests push inbound messages and inspect outbound ones."""

    peer = "fake:0"
    tls = False

    def __init__(self) -> None:
        self.sent: list[Message] = []
        self.closed = False
        self._inbox: queue.Queue = queue.Queue()

    def push(self, item: Message | Exception) -> None:
        self._inbox.put(item)

    def recv(self) -> Message:
        item = self._inbox.get()
        if item is _EOF:
            raise ConnectionClosed("fake EOF")
        if isinstance(item, Exception):
            raise item
        return item

    def send(self, msg: Message) -> None:
        if self.closed:
            raise BrokenPipeError("closed")
        self.sent.append(msg)

    def settimeout(self, seconds: float | None) -> None:
        pass

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._inbox.put(_EOF)


class Peer:
    def __init__(self, server: ChatServer, name: str, role: str = "human") -> None:
        self.name = name
        self.channel = FakeChannel()
        server.attach(self.channel)
        self.send(protocol.make(MsgType.HELLO, name, protocol.hello_content(name, role)))

    def send(self, msg: Message) -> None:
        self.channel.push(msg)

    def say(self, text: str) -> None:
        self.send(protocol.make(MsgType.MSG, self.name, text))

    def dm(self, to: str, text: str) -> None:
        self.send(protocol.make(MsgType.DM, self.name, text, to=to))

    def reply(self, req_id: str, text: str, type: MsgType = MsgType.BOT_RESP) -> None:
        self.send(protocol.make(type, self.name, text, req_id=req_id))

    def leave(self) -> None:
        self.send(protocol.make(MsgType.LEAVE, self.name))

    def got(self, type: MsgType, content: str | None = None) -> list[Message]:
        return [
            m
            for m in list(self.channel.sent)
            if m.type is type and (content is None or m.content == content)
        ]

    def wait(self, type: MsgType, content: str | None = None, count: int = 1) -> Message:
        wait_for(lambda: len(self.got(type, content)) >= count)
        return self.got(type, content)[count - 1]

    def users(self) -> list[tuple[str, str]]:
        return protocol.parse_users(self.got(MsgType.USERS)[-1].content)

    def barrier(self, *receivers: "Peer") -> None:
        """Once every receiver sees this, everything this peer sent earlier has been fully routed."""
        token = f"barrier-{time.monotonic_ns()}"
        self.say(token)
        for receiver in receivers:
            receiver.wait(MsgType.MSG, token)


class RecordingObserver(ServerObserver):
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.routed: list[Message] = []
        self.stats: tuple[int, int, int] = (0, 0, 0)
        self.participants: list[ParticipantInfo] = []

    def on_event(self, ts: float, level: str, text: str) -> None:
        self.events.append((level, text))

    def on_routed(self, msg: Message) -> None:
        self.routed.append(msg)

    def on_stats(self, clients: int, messages: int, pending: int) -> None:
        self.stats = (clients, messages, pending)

    def on_participants(self, participants: list[ParticipantInfo]) -> None:
        self.participants = participants


@pytest.fixture
def observer() -> RecordingObserver:
    return RecordingObserver()


@pytest.fixture
def server(observer: RecordingObserver):
    srv = ChatServer(observer=observer, bot_timeout=45.0)
    yield srv
    srv.stop()


@pytest.fixture
def connect(server: ChatServer):
    def _connect(name: str, role: str = "human") -> Peer:
        peer = Peer(server, name, role)
        wait_for(lambda: peer.got(MsgType.WELCOME) or peer.got(MsgType.ERROR))
        return peer

    return _connect
