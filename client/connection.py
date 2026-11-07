from __future__ import annotations

import ssl
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from client.netclient import NetClient, Rejected, describe_error  # noqa: F401  (re-exported for callers)
from common.protocol import Message


class ChatConnection(QObject):
    """The Qt face of `NetClient`: every callback of the network threads becomes a Qt Signal."""

    state_changed = Signal(str)  # connecting | connected | reconnecting | disconnected
    received = Signal(object)  # protocol.Message
    login_failed = Signal(str)  # first connection attempt failed; no retry
    send_failed = Signal(str)  # something we were asked to send could not be (e.g. unreadable file)

    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        ssl_context: ssl.SSLContext | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.host, self.port, self.name = host, port, name
        self._net = NetClient(
            host,
            port,
            name,
            ssl_context,
            on_state=self.state_changed.emit,
            on_message=self.received.emit,
            on_login_failed=self.login_failed.emit,
            on_send_failed=self.send_failed.emit,
        )

    @property
    def uses_tls(self) -> bool:
        return self._net.uses_tls

    def start(self) -> None:
        self._net.start()

    def stop(self) -> None:
        self._net.stop()

    def send(self, msg: Message) -> bool:
        return self._net.send(msg)

    def send_text(self, text: str, to: str | None = None, reply_to: str | None = None) -> bool:
        return self._net.send_text(text, to, reply_to)

    def send_with_files(
        self,
        text: str,
        paths: list[Path],
        reply_to: str | None = None,
        to: str | None = None,
        as_dm: bool = False,
    ) -> bool:
        return self._net.send_with_files(text, list(paths), reply_to, to, as_dm)
