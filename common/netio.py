from __future__ import annotations

import socket
import threading

from common import protocol
from common.protocol import Message


class ConnectionClosed(ConnectionError):
    """The peer closed the connection (clean EOF or mid-frame)."""


def recv_exact(sock: socket.socket, n: int) -> bytes:
    # TCP is a byte stream: one recv() may return part of a frame or several frames.
    chunks: list[bytes] = []
    remaining = n
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionClosed("conexão encerrada pelo outro lado")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_msg(sock: socket.socket) -> Message:
    length = protocol.unpack_length(recv_exact(sock, protocol.HEADER.size))
    return protocol.decode(recv_exact(sock, length))


def send_msg(sock: socket.socket, msg: Message, lock: threading.Lock) -> None:
    # The lock keeps frames from different threads from interleaving on the wire.
    data = protocol.encode(msg)
    with lock:
        sock.sendall(data)


class Channel:
    """A framed socket: one reader thread, any number of writer threads."""

    def __init__(self, sock: socket.socket, peer: str = "", tls: bool = False) -> None:
        self.sock = sock
        self.peer = peer
        self.tls = tls
        self._send_lock = threading.Lock()

    def send(self, msg: Message) -> None:
        send_msg(self.sock, msg, self._send_lock)

    def recv(self) -> Message:
        return recv_msg(self.sock)

    def settimeout(self, seconds: float | None) -> None:
        # Use a timeout only during the handshake. With TLS, a socket that has a timeout and is read by
        # one thread while others write can stall (lost wakeup in Python's ssl poll loop); blocking mode is safe.
        self.sock.settimeout(seconds)

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
