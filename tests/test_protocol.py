import json
import struct

import pytest

from common import netio, protocol
from common.protocol import MAX_FRAME, Message, MsgType, ProtocolError


class ChunkedSocket:
    """recv() returns at most `chunk` bytes, mimicking TCP segmentation."""

    def __init__(self, data: bytes, chunk: int = 1 << 20) -> None:
        self._data = data
        self._chunk = chunk

    def recv(self, n: int) -> bytes:
        size = min(n, self._chunk, len(self._data))
        out, self._data = self._data[:size], self._data[size:]
        return out


def sample(content: str = "olá, mundo") -> Message:
    return protocol.make(MsgType.MSG, "alice", content)


def test_roundtrip_preserves_fields():
    msg = Message(MsgType.BOT_RESP, "bot", "ok", to="alice", req_id="r1", ts=12.5)
    frame = protocol.encode(msg)
    assert protocol.decode(frame[4:]) == msg


def test_frame_has_big_endian_length_prefix():
    frame = protocol.encode(sample())
    assert struct.unpack(">I", frame[:4])[0] == len(frame) - 4


def test_split_frame_is_reassembled():
    frame = protocol.encode(sample())
    assert netio.recv_msg(ChunkedSocket(frame, chunk=1)) == protocol.decode(frame[4:])


def test_merged_frames_are_read_one_by_one():
    first, second = sample("one"), sample("two")
    sock = ChunkedSocket(protocol.encode(first) + protocol.encode(second))
    assert netio.recv_msg(sock).content == "one"
    assert netio.recv_msg(sock).content == "two"


def test_eof_mid_frame_raises_connection_closed():
    frame = protocol.encode(sample())
    with pytest.raises(netio.ConnectionClosed):
        netio.recv_msg(ChunkedSocket(frame[:-3]))


def test_eof_between_frames_raises_connection_closed():
    with pytest.raises(netio.ConnectionClosed):
        netio.recv_msg(ChunkedSocket(b""))


def test_oversized_announced_length_is_rejected_before_reading_body():
    header = struct.pack(">I", MAX_FRAME + 1)
    with pytest.raises(ProtocolError):
        netio.recv_msg(ChunkedSocket(header))


def test_oversized_message_cannot_be_encoded():
    with pytest.raises(ProtocolError):
        protocol.encode(sample("x" * MAX_FRAME))


def test_frame_exactly_at_limit_is_accepted():
    body = b"x" * MAX_FRAME
    assert protocol.pack_frame(body)[4:] == body


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'"text"',
        b"{}",
    ],
)
def test_malformed_bodies_are_rejected(body):
    with pytest.raises(ProtocolError):
        protocol.decode(body)


def envelope(**overrides) -> bytes:
    data = {"v": 1, "type": "MSG", "req_id": None, "from": "a", "to": None, "content": "hi", "ts": 1.0}
    data.update(overrides)
    return json.dumps(data).encode()


@pytest.mark.parametrize(
    "overrides",
    [
        {"v": 2},
        {"type": "NOPE"},
        {"from": 5},
        {"content": None},
        {"ts": "now"},
        {"ts": True},
        {"to": 3},
        {"req_id": 7},
    ],
)
def test_invalid_envelope_fields_are_rejected(overrides):
    with pytest.raises(ProtocolError):
        protocol.decode(envelope(**overrides))


def test_valid_envelope_decodes():
    assert protocol.decode(envelope()).content == "hi"


def test_hello_roundtrip():
    assert protocol.parse_hello(protocol.hello_content("alice", "human")) == ("alice", "human")


@pytest.mark.parametrize(
    "content",
    [
        "nope",
        "[]",
        json.dumps({"name": "", "role": "human"}),
        json.dumps({"name": "bad name", "role": "human"}),
        json.dumps({"name": "server", "role": "human"}),
        json.dumps({"name": "a" * 33, "role": "human"}),
        json.dumps({"name": "alice", "role": "admin"}),
    ],
)
def test_invalid_hello_is_rejected(content):
    with pytest.raises(ProtocolError):
        protocol.parse_hello(content)


def test_users_roundtrip():
    users = [("alice", "human"), ("bot", "bot")]
    assert protocol.parse_users(protocol.users_content(users)) == users
