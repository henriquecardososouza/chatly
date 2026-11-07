"""Real TCP sockets on loopback: concurrent joins, leaves and broadcasts."""

import socket
import threading

import pytest

from common import protocol
from common.netio import Channel, ConnectionClosed
from common.protocol import MsgType
from server.core import ChatServer

from conftest import RecordingObserver, wait_for


@pytest.fixture
def live_server():
    observer = RecordingObserver()
    srv = ChatServer(host="127.0.0.1", port=0, observer=observer)
    srv.start()
    yield srv, observer
    srv.stop()


def open_channel(port: int) -> Channel:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    return Channel(sock)


def join(port: int, name: str) -> tuple[Channel, protocol.Message]:
    channel = open_channel(port)
    channel.send(protocol.make(MsgType.HELLO, name, protocol.hello_content(name, "human")))
    while True:
        reply = channel.recv()
        if reply.type in (MsgType.WELCOME, MsgType.ERROR):
            return channel, reply


def run_in_threads(count: int, target) -> list:
    results: list = [None] * count
    errors: list[BaseException] = []

    def wrapper(i: int) -> None:
        try:
            results[i] = target(i)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=wrapper, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors, errors
    return results


def test_many_clients_join_concurrently(live_server):
    server, observer = live_server
    results = run_in_threads(25, lambda i: join(server.port, f"user{i}"))
    assert all(reply.type is MsgType.WELCOME for _, reply in results)
    assert len(server.participants()) == 25
    for channel, _ in results:
        channel.close()
    wait_for(lambda: len(server.participants()) == 0 and observer.stats[0] == 0)


def test_racing_for_one_name_has_exactly_one_winner(live_server):
    server, _ = live_server
    results = run_in_threads(12, lambda i: join(server.port, "highlander"))
    winners = [r for _, r in results if r.type is MsgType.WELCOME]
    assert len(winners) == 1
    assert len(server.participants()) == 1
    for channel, _ in results:
        channel.close()


def test_survivors_see_the_exact_user_list_after_mass_departure(live_server):
    server, observer = live_server
    results = run_in_threads(20, lambda i: join(server.port, f"user{i}"))
    channels = [channel for channel, _ in results]
    leavers, survivors = channels[:10], channels[10:]

    run_in_threads(10, lambda i: leavers[i].close())
    wait_for(lambda: len(server.participants()) == 10)

    expected = {f"user{i}" for i in range(10, 20)}
    # Rosters may be intermediate while leaves race, but the newest one must be the final truth.
    # Reads time out (socket timeout) instead of hanging if a stale roster was delivered last.
    probe = survivors[0]
    last_users: set[str] = set()
    while last_users != expected:
        msg = probe.recv()
        if msg.type is MsgType.USERS:
            last_users = {name for name, _ in protocol.parse_users(msg.content)}
    assert last_users == expected
    probe.sock.settimeout(0.3)
    with pytest.raises(TimeoutError):
        while True:
            msg = probe.recv()
            if msg.type is MsgType.USERS:
                later = {name for name, _ in protocol.parse_users(msg.content)}
                assert later == expected, "a stale roster was delivered after the final one"
    assert not [e for e in observer.events if e[0] == "error"]
    for channel in survivors:
        channel.close()


def test_concurrent_broadcasts_are_never_interleaved(live_server):
    server, _ = live_server
    listener, _ = join(server.port, "listener")
    senders = [join(server.port, f"sender{i}")[0] for i in range(8)]
    per_sender = 40
    payload = "x" * 2000

    def drain(channel: Channel) -> None:
        try:
            while True:
                channel.recv()
        except (ConnectionError, OSError):
            pass

    # Senders receive every broadcast too; unread, their buffers would fill and stall the server.
    for channel in senders:
        threading.Thread(target=drain, args=(channel,), daemon=True).start()

    def blast(i: int) -> None:
        for n in range(per_sender):
            senders[i].send(protocol.make(MsgType.MSG, f"sender{i}", f"{payload}{n}"))

    run_in_threads(8, blast)

    received = 0
    expected = 8 * per_sender
    while received < expected:
        msg = listener.recv()  # a corrupted frame would raise ProtocolError here
        if msg.type is MsgType.MSG and msg.content.startswith(payload):
            received += 1
    assert received == expected
    for channel in [listener, *senders]:
        channel.close()


def test_server_survives_garbage_and_oversized_frames(live_server):
    server, _ = live_server
    garbage = open_channel(server.port)
    garbage.sock.sendall(b"\x00\x00\x00\x05hello")
    with pytest.raises(ConnectionClosed):
        while True:
            garbage.recv()

    huge = open_channel(server.port)
    huge.sock.sendall((protocol.MAX_FRAME + 1).to_bytes(4, "big"))
    with pytest.raises(ConnectionClosed):
        while True:
            huge.recv()

    channel, reply = join(server.port, "alice")
    assert reply.type is MsgType.WELCOME
    channel.close()


def test_stop_disconnects_connected_clients(live_server):
    server, _ = live_server
    channel, _ = join(server.port, "alice")
    server.stop()
    with pytest.raises(ConnectionError):
        while True:
            channel.recv()
