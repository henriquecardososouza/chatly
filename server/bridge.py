from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from common.protocol import Message
from server.core import ParticipantInfo, ServerObserver


class ServerBridge(QObject, ServerObserver):
    """Server threads call the observer methods; Qt queues the signals onto the GUI thread."""

    event = Signal(float, str, str)
    participants_changed = Signal(object)
    routed = Signal(object)
    stats_changed = Signal(int, int, int)

    def __init__(self, parent: QObject | None = None) -> None:
        QObject.__init__(self, parent)

    def on_event(self, ts: float, level: str, text: str) -> None:
        self.event.emit(ts, level, text)

    def on_participants(self, participants: list[ParticipantInfo]) -> None:
        self.participants_changed.emit(participants)

    def on_routed(self, msg: Message) -> None:
        self.routed.emit(msg)

    def on_stats(self, clients: int, messages: int, pending: int) -> None:
        self.stats_changed.emit(clients, messages, pending)
