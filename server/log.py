from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass

QUOTE_CHARS = 200


@dataclass(frozen=True)
class LoggedMessage:
    id: str
    sender: str
    content: str
    ts: float
    # None = public (everyone saw it); otherwise only these names could see it (DMs, bot answers).
    audience: frozenset[str] | None = None


class MessageLog:
    """Bounded record of what was said, for replies (quote lookup) and for the bot's transcript."""

    def __init__(self, max_entries: int = 5000) -> None:
        self._max = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, LoggedMessage] = OrderedDict()

    def add(self, entry: LoggedMessage) -> None:
        with self._lock:
            self._entries[entry.id] = entry
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)

    def get(self, message_id: str) -> LoggedMessage | None:
        with self._lock:
            return self._entries.get(message_id)

    def public_tail(self, limit: int) -> list[LoggedMessage]:
        with self._lock:
            public = [e for e in self._entries.values() if e.audience is None]
        return public[-limit:]


def snippet(text: str, limit: int = QUOTE_CHARS) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
