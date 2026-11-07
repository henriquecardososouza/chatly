"""TLS on every link, using certificates produced by the real certs/gen_certs.sh."""

import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from bot.bot_client import BotClient
from bot.llm import StubLLM
from client.connection import ChatConnection
from common import protocol, tls
from common.config import TlsConfig
from common.netio import Channel
from common.protocol import MsgType
from server.core import ChatServer

from conftest import Peer, RecordingObserver, wait_for

SCRIPT = Path(__file__).resolve().parent.parent / "certs" / "gen_certs.sh"


def find_bash() -> str | None:
    candidates = [r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe", shutil.which("bash")]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            probe = subprocess.run([candidate, "-c", "command -v openssl"], capture_output=True)
            if probe.returncode == 0:
                return candidate
    return None


def generate(directory: Path) -> TlsConfig:
    bash = find_bash()
    if bash is None:
        pytest.skip("bash with openssl not available to run certs/gen_certs.sh")
    result = subprocess.run([bash, str(SCRIPT), str(directory)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return TlsConfig(
        enabled=True,
        ca=str(directory / "ca.pem"),
        cert=str(directory / "server.pem"),
        key=str(directory / "server.key"),
    )


@pytest.fixture(scope="session")
def pki(tmp_path_factory) -> TlsConfig:
    return generate(tmp_path_factory.mktemp("pki"))


@pytest.fixture(scope="session")
def other_pki(tmp_path_factory) -> TlsConfig:
    """A second, unrelated CA: certificates it signed must not be trusted by `pki` clients."""
    return generate(tmp_path_factory.mktemp("other_pki"))


@pytest.fixture
def tls_server(pki):
    observer = RecordingObserver()
    srv = ChatServer(host="127.0.0.1", port=0, ssl_context=tls.server_context(pki), observer=observer)
    srv.start()
    yield srv, observer
    srv.stop()


def tls_connect(port: int, ctx: ssl.SSLContext, hostname: str = "localhost") -> ssl.SSLSocket:
    raw = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        sock = ctx.wrap_socket(raw, server_hostname=hostname)
        # Same as the real client/bot: blocking after the handshake (see Channel.settimeout).
        sock.settimeout(None)
        return sock
    except BaseException:
        raw.close()
        raise


def join(sock, name: str) -> Channel:
    channel = Channel(sock, tls=True)
    channel.send(protocol.make(MsgType.HELLO, name, protocol.hello_content(name, "human")))
    while channel.recv().type is not MsgType.WELCOME:
        pass
    return channel


def test_script_issues_a_certificate_for_localhost_and_ip(pki):
    cert = ssl._ssl._test_decode_cert(pki.cert)
    assert ("DNS", "localhost") in cert["subjectAltName"]
    assert ("IP Address", "127.0.0.1") in cert["subjectAltName"]


def test_client_context_never_relaxes_verification(pki):
    ctx = tls.client_context(pki)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_contexts_are_none_when_tls_is_disabled():
    cfg = TlsConfig(enabled=False)
    assert tls.server_context(cfg) is None
    assert tls.client_context(cfg) is None


def test_tls_handshake_and_chat_over_an_encrypted_link(tls_server, pki):
    server, observer = tls_server
    sock = tls_connect(server.port, tls.client_context(pki))
    assert sock.version() in ("TLSv1.3", "TLSv1.2")
    channel = join(sock, "alice")

    assert [p.tls for p in server.participants()] == [True]
    channel.send(protocol.make(MsgType.MSG, "alice", "HELLO_WIRESHARK_123"))
    while True:
        msg = channel.recv()
        if msg.content == "HELLO_WIRESHARK_123":
            break
    handshakes = [text for level, text in observer.events if "Handshake TLS" in text and "concluído" in text]
    assert handshakes and sock.version() in handshakes[0]
    channel.close()


def test_plaintext_client_is_refused_by_a_tls_server_and_server_survives(tls_server, pki):
    server, observer = tls_server
    plain = Channel(socket.create_connection(("127.0.0.1", server.port), timeout=5))
    plain.send(protocol.make(MsgType.HELLO, "mallory", protocol.hello_content("mallory", "human")))
    with pytest.raises(OSError):
        while True:
            plain.recv()
    wait_for(lambda: any(level == "error" and "Handshake TLS" in text for level, text in observer.events))
    assert server.participants() == []

    secure = join(tls_connect(server.port, tls.client_context(pki)), "alice")
    assert [p.name for p in server.participants()] == ["alice"]
    secure.close()


def test_certificate_from_an_unknown_ca_is_rejected(tls_server, other_pki):
    server, _ = tls_server
    with pytest.raises(ssl.SSLCertVerificationError):
        tls_connect(server.port, tls.client_context(other_pki))


def test_hostname_must_match_the_certificate(tls_server, pki):
    server, _ = tls_server
    with pytest.raises(ssl.SSLCertVerificationError):
        tls_connect(server.port, tls.client_context(pki), hostname="example.com")


def test_tls_client_against_a_plaintext_server_fails_cleanly(pki):
    server = ChatServer(host="127.0.0.1", port=0)
    server.start()
    try:
        with pytest.raises(OSError):
            tls_connect(server.port, tls.client_context(pki))
    finally:
        server.stop()


def test_bot_serves_requests_over_tls(tls_server, pki):
    server, _ = tls_server
    bot = BotClient("127.0.0.1", server.port, "bot", StubLLM(), tls.client_context(pki))
    # The context verifies the hostname, so connect by the name in the certificate.
    bot.host = "localhost"
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    try:
        wait_for(lambda: any(p.role == "bot" and p.tls for p in server.participants()))
        alice = Peer(server, "alice")
        wait_for(lambda: alice.got(MsgType.WELCOME))
        alice.say("@bot isso está criptografado?")
        assert "criptografado" in alice.wait(MsgType.BOT_RESP).content
    finally:
        bot.stop()
        thread.join(timeout=3)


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


def test_gui_client_connects_over_tls(qapp, tls_server, pki):
    server, _ = tls_server
    states: list[str] = []
    conn = ChatConnection("localhost", server.port, "alice", tls.client_context(pki))
    conn.state_changed.connect(states.append)
    conn.start()
    pump(qapp, lambda: "connected" in states)
    assert [p.tls for p in server.participants()] == [True]
    conn.stop()


def test_gui_client_reports_an_untrusted_certificate(qapp, tls_server, other_pki):
    server, _ = tls_server
    reasons: list[str] = []
    conn = ChatConnection("localhost", server.port, "alice", tls.client_context(other_pki))
    conn.login_failed.connect(reasons.append)
    conn.start()
    pump(qapp, lambda: reasons)
    assert "certificado" in reasons[0]
    conn.stop()


def test_concurrent_senders_over_tls_never_corrupt_frames(tls_server, pki):
    """One reader plus several writers on SSL sockets: any record interleaving would break decoding."""
    server, _ = tls_server
    ctx = tls.client_context(pki)
    listener = join(tls_connect(server.port, ctx), "listener")
    senders = [join(tls_connect(server.port, ctx), f"s{i}") for i in range(6)]
    payload = "y" * 3000
    per_sender = 40

    def drain(channel: Channel) -> None:
        try:
            while True:
                channel.recv()
        except (OSError, protocol.ProtocolError):
            pass

    for channel in senders:
        threading.Thread(target=drain, args=(channel,), daemon=True).start()

    def blast(i: int) -> None:
        for n in range(per_sender):
            senders[i].send(protocol.make(MsgType.MSG, f"s{i}", f"{payload}{n}"))

    threads = [threading.Thread(target=blast, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    received = 0
    while received < 6 * per_sender:
        msg = listener.recv()
        if msg.type is MsgType.MSG and msg.content.startswith(payload):
            received += 1
    for t in threads:
        t.join()
    for channel in [listener, *senders]:
        channel.close()
