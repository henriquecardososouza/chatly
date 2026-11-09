"""The message queue manager: stays online with the server and keeps what was said during this server session.

Routing threads never touch the database. They hand each message to `QueueManager.put`, which numbers it and
queues it; one worker thread drains the queue into a SQLite file in batches. Reads (history for a returning
member, or `/enviar-historico`) first wait for the queue to drain, so they always see everything put before them.

The file belongs to one server session: `start()` deletes whatever a previous session left behind and creates a
new database. `QueueManager()` with no path keeps everything in memory (used by tests and short-lived servers).

Two kinds of records are kept:

- `messages`: every chat message that was delivered (public ones, private ones with the names allowed to see
  them, and each person's questions and answers with the bot), as the same JSON the protocol puts on the wire.
- `members`: every human that joined, with the sequence number at which they joined and whether they already
  received the history from before they joined.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from common import protocol
from common.protocol import Message, MsgType, ProtocolError

MEMORY = ":memory:"
HISTORY_LIMIT = 5000  # most messages one replay will carry (the newest ones)
BATCH = 200  # rows the worker writes in one transaction

SCHEMA = """
CREATE TABLE messages (
    seq      INTEGER PRIMARY KEY,
    ts       REAL    NOT NULL,
    type     TEXT    NOT NULL,
    sender   TEXT    NOT NULL,
    req_id   TEXT,
    audience TEXT,
    body     TEXT    NOT NULL
);
CREATE TABLE banned (
    key       TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    banned_at REAL NOT NULL
);
CREATE TABLE members (
    key          TEXT PRIMARY KEY,
    name         TEXT    NOT NULL,
    first_seq    INTEGER NOT NULL,
    history_sent INTEGER NOT NULL DEFAULT 0,
    joined_at    REAL    NOT NULL
);
"""


@dataclass(frozen=True)
class Member:
    name: str
    key: str  # the name in lower case: "Ana" and "ana" are the same person
    first_seq: int  # messages before this number were said before the person first joined
    history_sent: bool  # they already received that earlier history (so a returning member gets it again)


def name_key(name: str) -> str:
    return name.casefold()


def _audience_text(audience: Iterable[str] | None) -> str | None:
    """`|ana|rui|`: names are letters, digits and _.-, so the bars make a name match exactly."""
    if audience is None:
        return None
    return "|" + "|".join(sorted(name_key(n) for n in audience)) + "|"


class QueueManager:
    def __init__(self, path: str | Path | None = None, on_event: Callable[[str, str], None] | None = None) -> None:
        self._path = str(path) if path else MEMORY
        # Where its events go. A server sets it to its own when it starts using this manager.
        self.on_event: Callable[[str, str], None] = on_event or (lambda level, text: None)
        self._state_lock = threading.Lock()
        self._running = False
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._db: sqlite3.Connection | None = None
        self._db_lock = threading.RLock()
        self._seq_lock = threading.Lock()
        self._next_seq = 1
        self._members_lock = threading.Lock()
        self._members: dict[str, Member] = {}
        self._banned: dict[str, str] = {}  # key -> name, for as long as the manager runs
        self._failed: Exception | None = None
        self._idle = threading.Condition()  # signalled when every queued item has been written
        self._unfinished = 0

    # ---- lifecycle -------------------------------------------------------------------------

    @property
    def path(self) -> str:
        return self._path

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Begin a new session: drop the old database file (if any), create a fresh one, start the worker."""
        with self._state_lock:
            if self._running:
                return
            removed = self._discard_old_files()
            if self._path != MEMORY:
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
            if self._path != MEMORY:
                # The data is thrown away at the next start, so durability is not worth the disk waits.
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=OFF")
            db.executescript(SCHEMA)
            self._db = db
            self._queue = queue.Queue()
            self._failed = None
            with self._idle:
                self._unfinished = 0
            with self._seq_lock:
                self._next_seq = 1
            with self._members_lock:
                self._members.clear()
                self._banned.clear()
            self._running = True
            self._worker = threading.Thread(target=self._work, name="queue-manager", daemon=True)
            self._worker.start()
        if self._path == MEMORY:
            self.on_event("info", "Gerenciador de fila de mensagens iniciado (em memória)")
        else:
            old = " (o banco da sessão anterior foi apagado)" if removed else ""
            self.on_event("info", f"Gerenciador de fila de mensagens iniciado: {self._path}{old}")

    def stop(self) -> None:
        """Write what is still queued, then close the database. The file stays until the next start."""
        with self._state_lock:
            if not self._running:
                return
            self._running = False
            self._queue.put(None)
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.join(timeout=10)
        with self._db_lock:
            if self._db is not None:
                self._db.close()
                self._db = None
        self.on_event("info", "Gerenciador de fila de mensagens encerrado")

    def _discard_old_files(self) -> bool:
        if self._path == MEMORY:
            return False
        removed = False
        for suffix in ("", "-wal", "-shm", "-journal"):
            target = Path(self._path + suffix)
            if target.exists():
                target.unlink()  # a PermissionError here means another server is using the file: let it surface
                removed = removed or suffix == ""
        return removed

    # ---- writing (called from routing threads, never blocks on the database) ---------------

    def put(self, msg: Message, audience: Iterable[str] | None = None) -> int:
        """Queue a delivered message and return its sequence number. `audience` None = public."""
        body = json.dumps(msg.to_dict(), ensure_ascii=False, separators=(",", ":"))
        with self._seq_lock:
            seq = self._next_seq
            self._next_seq += 1
            self._enqueue(
                ("message", (seq, msg.ts, msg.type.value, msg.sender, msg.req_id, _audience_text(audience), body))
            )
        return seq

    def _enqueue(self, item: tuple) -> None:
        with self._idle:
            self._unfinished += 1
        self._queue.put(item)

    def member_joined(self, name: str) -> tuple[Member, bool]:
        """Record that a human joined; returns their record and whether the server had seen the name before."""
        key = name_key(name)
        with self._members_lock:
            known = self._members.get(key)
            if known is not None:
                return known, True
            with self._seq_lock:
                member = Member(name, key, self._next_seq, False)
                self._enqueue(("member", (key, name, member.first_seq, time.time())))
            self._members[key] = member
            return member, False

    def mark_history_sent(self, name: str) -> None:
        key = name_key(name)
        with self._members_lock:
            member = self._members.get(key)
            if member is None or member.history_sent:
                return
            self._members[key] = replace(member, history_sent=True)
            self._enqueue(("history", (key,)))

    def ban(self, name: str) -> None:
        """Keep this name out until the program is started again (the names are compared without regard to case)."""
        key = name_key(name)
        with self._members_lock:
            if key in self._banned:
                return
            self._banned[key] = name
        self._enqueue(("ban", (key, name, time.time())))

    def unban(self, name: str) -> bool:
        key = name_key(name)
        with self._members_lock:
            if self._banned.pop(key, None) is None:
                return False
        self._enqueue(("unban", (key,)))
        return True

    def is_banned(self, name: str) -> bool:
        with self._members_lock:
            return name_key(name) in self._banned

    def banned(self) -> list[str]:
        with self._members_lock:
            return sorted(self._banned.values(), key=str.lower)

    def member(self, name: str) -> Member | None:
        with self._members_lock:
            return self._members.get(name_key(name))

    def last_seq(self) -> int:
        """The number of the last message put so far (0 if none)."""
        with self._seq_lock:
            return self._next_seq - 1

    # ---- the worker ------------------------------------------------------------------------

    def _work(self) -> None:
        while True:
            item = self._queue.get()
            batch = [item]
            while len(batch) < BATCH and item is not None:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                batch.append(item)
            stop = batch[-1] is None
            try:
                self._write([entry for entry in batch if entry is not None])
            except Exception as exc:  # a full disk must not kill the chat; the history just stops growing
                if self._failed is None:
                    self.on_event("error", f"Falha ao gravar no banco de mensagens: {exc}")
                self._failed = exc
            finally:
                with self._idle:
                    self._unfinished -= sum(entry is not None for entry in batch)
                    if self._unfinished <= 0:
                        self._idle.notify_all()
            if stop:
                return

    def _write(self, entries: list[tuple]) -> None:
        with self._db_lock:
            db = self._db
            if db is None or not entries:
                return
            db.execute("BEGIN")
            try:
                for kind, row in entries:
                    if kind == "message":
                        db.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?)", row)
                    elif kind == "ban":
                        db.execute("INSERT OR IGNORE INTO banned VALUES (?,?,?)", row)
                    elif kind == "unban":
                        db.execute("DELETE FROM banned WHERE key = ?", row)
                    elif kind == "member":
                        db.execute("INSERT OR IGNORE INTO members (key, name, first_seq, joined_at) VALUES (?,?,?,?)", row)
                    else:
                        db.execute("UPDATE members SET history_sent = 1 WHERE key = ?", row)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until everything put so far has been written. False if the worker did not catch up in time."""
        with self._idle:
            return self._idle.wait_for(lambda: self._unfinished <= 0 or not self._running, timeout)

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    # ---- reading ---------------------------------------------------------------------------

    def count(self) -> int:
        self.flush()
        with self._db_lock:
            return self._db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] if self._db else 0

    def public_before(self, seq: int, limit: int = HISTORY_LIMIT) -> list[Message]:
        """The public messages said before `seq` (oldest first): the history sent with `/enviar-historico`."""
        self.flush()
        with self._db_lock:
            if self._db is None:
                return []
            rows = self._db.execute(
                "SELECT body FROM messages WHERE audience IS NULL AND seq < ? ORDER BY seq DESC LIMIT ?", (seq, limit)
            ).fetchall()
        return _decode(reversed(rows))

    def recent_public(self, limit: int = HISTORY_LIMIT) -> list[Message]:
        """The newest public messages, oldest first (a server that starts again takes them back as its own log)."""
        return self.public_before(2**62, limit)

    def replay_for(
        self, name: str, start_seq: int, upto_seq: int, since_ts: float | None = None, limit: int = HISTORY_LIMIT
    ) -> list[Message]:
        """What `name` received from `start_seq` to `upto_seq`: the public chat plus their own private traffic.

        `since_ts` keeps only newer messages (a client that was just disconnected already has the older ones).
        A question to the bot is kept only if its answer is there too: a question that never got one would show
        "pensando…" forever.
        """
        self.flush()
        with self._db_lock:
            if self._db is None:
                return []
            rows = self._db.execute(
                "SELECT body FROM messages WHERE seq >= ? AND seq <= ? AND ts > ? "
                "AND (audience IS NULL OR instr(audience, ?) > 0) ORDER BY seq DESC LIMIT ?",
                (start_seq, upto_seq, since_ts if since_ts is not None else -1.0, f"|{name_key(name)}|", limit),
            ).fetchall()
        messages = _decode(reversed(rows))
        answered = {m.req_id for m in messages if m.type in (MsgType.BOT_RESP, MsgType.BOT_ERR) and m.req_id}
        return [m for m in messages if m.type is not MsgType.BOT_REQ or m.req_id in answered]


def _decode(rows: Iterable[tuple]) -> list[Message]:
    messages = []
    for (body,) in rows:
        try:
            messages.append(protocol.decode(body.encode("utf-8")))
        except ProtocolError:
            continue  # cannot happen for rows this module wrote, but a bad row must not stop a replay
    return messages
