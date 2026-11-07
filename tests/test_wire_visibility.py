"""What a passive observer on the network sees, with and without TLS.

An in-process TCP proxy sits between the client and the server and records every byte that crosses it,
the same bytes Wireshark would capture on loopback.
"""

import socket
import threading

import pytest

from common import tls
from scripts.wireshark_probe import DEFAULT_TEXT, run_probe
from server.core import ChatServer

from test_tls import pki  # noqa: F401  (session fixture that runs certs/gen_certs.sh)


class RecordingProxy:
    def __init__(self, target_port: int) -> None:
        self._target_port = target_port
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen()
        self.port = self._listener.getsockname()[1]
        self.client_to_server = bytearray()
        self.server_to_client = bytearray()
        self._threads: list[threading.Thread] = []
        accept = threading.Thread(target=self._accept, daemon=True)
        accept.start()
        self._threads.append(accept)

    def _accept(self) -> None:
        try:
            client, _ = self._listener.accept()
        except OSError:
            return
        upstream = socket.create_connection(("127.0.0.1", self._target_port))
        for source, sink, record in (
            (client, upstream, self.client_to_server),
            (upstream, client, self.server_to_client),
        ):
            pump = threading.Thread(target=self._pump, args=(source, sink, record), daemon=True)
            pump.start()
            self._threads.append(pump)

    @staticmethod
    def _pump(source: socket.socket, sink: socket.socket, record: bytearray) -> None:
        try:
            while data := source.recv(4096):
                record.extend(data)
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for s in (source, sink):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self) -> None:
        self._listener.close()
        for thread in self._threads:
            thread.join(timeout=2)


def tls_record_types(stream: bytes) -> list[int]:
    """Content types of consecutive TLS records (22 handshake, 20 change-cipher-spec, 23 application data)."""
    types, offset = [], 0
    while offset + 5 <= len(stream):
        types.append(stream[offset])
        offset += 5 + int.from_bytes(stream[offset + 3 : offset + 5], "big")
    return types


@pytest.fixture
def proxied_server():
    servers: list[ChatServer] = []
    proxies: list[RecordingProxy] = []

    def start(ssl_context):
        server = ChatServer(host="127.0.0.1", port=0, ssl_context=ssl_context)
        server.start()
        proxy = RecordingProxy(server.port)
        servers.append(server)
        proxies.append(proxy)
        return server, proxy

    yield start
    for proxy in proxies:
        proxy.close()
    for server in servers:
        server.stop()


def test_plaintext_run_exposes_the_message_and_the_json_envelope(proxied_server):
    _, proxy = proxied_server(None)
    result = run_probe("127.0.0.1", proxy.port, None)
    assert result.echoed and result.tls_version is None
    outgoing, incoming = bytes(proxy.client_to_server), bytes(proxy.server_to_client)
    assert DEFAULT_TEXT.encode() in outgoing
    assert DEFAULT_TEXT.encode() in incoming
    assert b'"type":"HELLO"' in outgoing
    assert b'\\"role\\": \\"human\\"' in outgoing  # HELLO's content is itself JSON, so its quotes are escaped


def test_tls_run_shows_only_handshake_and_encrypted_records(proxied_server, pki):  # noqa: F811
    _, proxy = proxied_server(tls.server_context(pki))
    result = run_probe("127.0.0.1", proxy.port, tls.client_context(pki))
    assert result.echoed and result.tls_version in ("TLSv1.3", "TLSv1.2")
    outgoing, incoming = bytes(proxy.client_to_server), bytes(proxy.server_to_client)

    for stream in (outgoing, incoming):
        assert DEFAULT_TEXT.encode() not in stream
        assert b"HELLO" not in stream
        assert b'"type"' not in stream

    assert outgoing[0] == 22 and outgoing[1] == 3  # first bytes: a TLS handshake record (ClientHello)
    assert incoming[0] == 22  # ServerHello
    assert 23 in tls_record_types(outgoing) and 23 in tls_record_types(incoming)  # application data
    assert set(tls_record_types(outgoing)) <= {20, 21, 22, 23}
