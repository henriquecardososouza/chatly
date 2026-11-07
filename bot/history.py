from __future__ import annotations

import threading
from collections import deque


class History:
    """Bounded conversation memory, one deque per user, never shared between users.

    `turns` question/answer pairs are kept (default 3 = 6 messages). Pairs are appended in a
    single critical section so concurrent requests from the same user cannot split a pair.
    """

    def __init__(self, turns: int = 3) -> None:
        self._maxlen = turns * 2
        self._lock = threading.Lock()
        self._by_user: dict[str, deque[dict[str, str]]] = {}

    def snapshot(self, user: str) -> list[dict[str, str]]:
        with self._lock:
            return [dict(message) for message in self._by_user.get(user, ())]

    def add_turn(self, user: str, question: str, answer: str) -> None:
        with self._lock:
            messages = self._by_user.setdefault(user, deque(maxlen=self._maxlen))
            messages.append({"role": "user", "content": question})
            messages.append({"role": "assistant", "content": answer})

    def clear(self, user: str) -> None:
        with self._lock:
            self._by_user.pop(user, None)
