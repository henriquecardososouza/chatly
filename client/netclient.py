"""The chat client's network core, with no GUI in it: sockets, receiver and writer threads, reconnection.

Both front ends use it: the Qt window (through `client.connection.ChatConnection`, which turns the callbacks
into Qt signals) and the web module (one instance per browser session). Callbacks run on the receiver or the
writer thread, so a GUI must hand the data over to its own thread.
"""

from __future__ import annotations

import logging
import queue
import socket
import ssl
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from common import protocol
from common.files import FileTransferError, chunk_messages, guess_mime, new_file_id, safe_filename
from common.netio import Channel
from common.protocol import BANNED, SERVER, Message, MsgType, ProtocolError

log = logging.getLogger("netclient")

CONNECT_TIMEOUT = 5.0
HANDSHAKE_TIMEOUT = 10.0
MAX_BACKOFF = 10.0
# Messages the server stores and replays: the newest one we saw tells it where to resume after a reconnection.
STORED_TYPES = (MsgType.MSG, MsgType.DM, MsgType.BOT_REQ, MsgType.BOT_RESP, MsgType.BOT_ERR)


class Rejected(Exception):
    """The server answered HELLO with ERROR (e.g. name already taken)."""


def describe_error(exc: BaseException) -> str:
    """Short pt-BR explanation for the user, instead of raw OS error text."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"O certificado do servidor não pôde ser verificado ({exc.verify_message})."
    if isinstance(exc, ssl.SSLError):
        return "Falha na negociação TLS. O servidor está com TLS ativado e o certificado da CA está correto?"
    if isinstance(exc, ConnectionRefusedError):
        return "Conexão recusada. O servidor está em execução nesse endereço e porta?"
    if isinstance(exc, socket.gaierror):
        return "Servidor não encontrado. Confira o endereço."
    if isinstance(exc, TimeoutError):
        return "Tempo esgotado ao se comunicar com o servidor."
    return str(exc) or exc.__class__.__name__


@dataclass(frozen=True)
class UploadFile:
    """A file to send: either bytes already in memory (web) or a path read on the writer thread (Qt)."""

    name: str
    data: bytes | None = None
    path: Path | None = None


@dataclass
class _Upload:
    text: str
    files: list[tuple[UploadFile, str]]  # (file, file id)
    reply_to: str | None
    to: str | None  # where the files go: the bot's name, a person's name, or None for everyone
    as_dm: bool  # the message that follows is a private message to `to` instead of a public one


def _noop(*_: object) -> None:
    pass


def _is_stored(msg: Message) -> bool:
    """Whether the server keeps this message (and so can replay it). Its one-person notices have no id: they are not."""
    return msg.type in STORED_TYPES and not (msg.type is MsgType.MSG and msg.sender == SERVER and msg.id is None)


class NetClient:
    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        ssl_context: ssl.SSLContext | None = None,
        *,
        on_state: Callable[[str], None] = _noop,  # connecting | connected | reconnecting | disconnected
        on_message: Callable[[Message], None] = _noop,
        on_login_failed: Callable[[str], None] = _noop,  # the first attempt failed, or the name was banned; no retry
        on_send_failed: Callable[[str], None] = _noop,  # something we were asked to send could not be
    ) -> None:
        self.host, self.port, self.name = host, port, name
        self._ssl_context = ssl_context
        self._on_state, self._on_message = on_state, on_message
        self._on_login_failed, self._on_send_failed = on_login_failed, on_send_failed
        self._stop = threading.Event()
        self._channel: Channel | None = None
        self._ever_connected = False
        self._banned = False  # the server kicked us: never reconnect, go back to the login
        self._seen_until: float | None = None  # server timestamp of the newest chat message received
        self._outbox: queue.Queue[Message | _Upload | None] = queue.Queue()
        self._threads: list[threading.Thread] = []

    @property
    def uses_tls(self) -> bool:
        return self._ssl_context is not None

    @property
    def connected(self) -> bool:
        return self._channel is not None

    def start(self) -> None:
        self._stop.clear()
        for target, name in ((self._run, "receiver"), (self._write_loop, "writer")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        channel = self._channel
        if channel is not None:
            try:
                channel.send(protocol.make(MsgType.LEAVE, self.name))
            except OSError:
                pass
            channel.close()
        self._outbox.put(None)

    def join(self, timeout: float = 2.0) -> None:
        for thread in self._threads:
            thread.join(timeout)

    def send(self, msg: Message) -> bool:
        """Queue a message; the writer thread does the actual (possibly slow) socket write."""
        if self._channel is None:
            return False
        self._outbox.put(msg)
        return True

    def send_text(self, text: str, to: str | None = None, reply_to: str | None = None) -> bool:
        kind = MsgType.DM if to else MsgType.MSG
        return self.send(protocol.make(kind, self.name, text, to=to, reply_to=reply_to))

    def send_with_files(
        self,
        text: str,
        files: list[Path | UploadFile],
        reply_to: str | None = None,
        to: str | None = None,
        as_dm: bool = False,
    ) -> bool:
        """Send a message with attachments. Reading and chunking happen on the writer thread.

        `to` is where the files go: the bot's name (a question), a person's name (with `as_dm` the message is
        private too), or None to share them with everyone in the chat.
        """
        if self._channel is None:
            return False
        prepared = [
            (f if isinstance(f, UploadFile) else UploadFile(Path(f).name, path=Path(f)), new_file_id()) for f in files
        ]
        self._outbox.put(_Upload(text, prepared, reply_to, to, as_dm))
        return True

    def _notify(self, callback: Callable, *args: object) -> None:
        try:
            callback(*args)
        except Exception:  # a front end bug must not kill the network thread
            log.exception("callback failed")

    # ---- receiver thread -------------------------------------------------------------------

    def _run(self) -> None:
        delay = 1.0
        reason = ""
        self._notify(self._on_state, "connecting")
        while not self._stop.is_set():
            try:
                channel = self._open()
            except (Rejected, OSError, ProtocolError) as exc:
                reason = describe_error(exc)
                self._banned = reason == BANNED
            else:
                self._ever_connected = True
                delay = 1.0
                self._channel = channel
                self._notify(self._on_state, "connected")
                self._read_loop(channel)
                self._channel = None
                channel.close()
                reason = BANNED if self._banned else "conexão perdida"
            if self._stop.is_set():
                break
            if self._banned:  # kicked, or the name is banned: retrying would only be refused again
                self._notify(self._on_login_failed, BANNED)
                break
            if not self._ever_connected:
                self._notify(self._on_login_failed, reason)
                break
            self._notify(self._on_state, "reconnecting")
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, MAX_BACKOFF)
        self._notify(self._on_state, "disconnected")

    def _open(self) -> Channel:
        sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT)
        try:
            if self._ssl_context is not None:
                sock = self._ssl_context.wrap_socket(sock, server_hostname=self.host)
            channel = Channel(sock, f"{self.host}:{self.port}", self._ssl_context is not None)
            channel.settimeout(HANDSHAKE_TIMEOUT)
            # After a drop this window already shows the chat up to `_seen_until`: ask only for what came later.
            since = self._seen_until if self._ever_connected else None
            channel.send(protocol.make(MsgType.HELLO, self.name, protocol.hello_content(self.name, "human", since)))
            while True:
                reply = channel.recv()
                if reply.type is MsgType.WELCOME:
                    if self._seen_until is None:
                        self._seen_until = reply.ts  # the server's clock, so it is comparable with stored messages
                    break
                if reply.type is MsgType.ERROR:
                    raise Rejected(reply.content)
            channel.settimeout(None)
            return channel
        except BaseException:
            sock.close()
            raise

    def _read_loop(self, channel: Channel) -> None:
        try:
            while True:
                msg = channel.recv()
                if msg.type is MsgType.ERROR and msg.content == BANNED:
                    self._banned = True  # the connection is closed right after; `_run` sees the flag
                    continue
                if _is_stored(msg) and (self._seen_until is None or msg.ts > self._seen_until):
                    self._seen_until = msg.ts
                self._notify(self._on_message, msg)
        except (OSError, ProtocolError):
            pass

    # ---- writer thread ---------------------------------------------------------------------

    def _write_loop(self) -> None:
        while True:
            item = self._outbox.get()
            if item is None:
                return
            channel = self._channel
            if channel is None:
                continue
            try:
                if isinstance(item, _Upload):
                    self._send_upload(channel, item)
                else:
                    channel.send(item)
            except (OSError, ProtocolError):
                channel.close()

    def _send_upload(self, channel: Channel, upload: _Upload) -> None:
        """Stream every file, then the message that refers to them (TCP keeps that order for the recipients)."""
        declared = []
        for file, file_id in upload.files:
            name = safe_filename(file.name)
            try:
                data = file.data if file.data is not None else file.path.read_bytes()
                chunks = list(chunk_messages(self.name, file_id, name, guess_mime(name), data, to=upload.to))
            except (OSError, FileTransferError) as exc:
                reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
                self._notify(self._on_send_failed, f"Não consegui enviar '{file.name}': {reason}")
                return
            for chunk in chunks:
                channel.send(chunk)
            declared.append({"id": file_id, "name": name, "size": len(data), "mime": guess_mime(name)})
        kind, to = (MsgType.DM, upload.to) if upload.as_dm else (MsgType.MSG, None)
        channel.send(protocol.make(kind, self.name, upload.text, to=to, reply_to=upload.reply_to, files=declared))
