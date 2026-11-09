from __future__ import annotations

import contextlib
import sqlite3
import threading
import time

import pytest

from common import protocol
from common.protocol import MsgType
from server.core import ChatServer
from server.queue_manager import HISTORY_LIMIT, MEMORY, QueueManager


@pytest.fixture
def queue_manager():
    manager = QueueManager()
    manager.start()
    yield manager
    manager.stop()


def rows(path, sql):
    with contextlib.closing(sqlite3.connect(path)) as db:  # an open handle would stop the next start from deleting it
        return db.execute(sql).fetchall()


def msg(text, sender="ana", type=MsgType.MSG, **fields):
    return protocol.make(type, sender, text, id=fields.pop("id", text), **fields)


def texts(messages):
    return [m.content for m in messages]


def test_messages_get_increasing_numbers_and_are_all_stored(queue_manager):
    numbers = [queue_manager.put(msg(f"m{i}")) for i in range(5)]
    assert numbers == [1, 2, 3, 4, 5]
    assert queue_manager.last_seq() == 5
    assert queue_manager.count() == 5


def test_a_message_round_trips_with_all_its_fields(queue_manager):
    original = protocol.make(
        MsgType.DM, "ana", "oi ç ã 😀", to="rui", id="abc", reply_to="x", quote={"from": "rui", "content": "antes"},
        files=[{"id": "f1", "name": "a.txt", "size": 3, "mime": "text/plain"}],
    )
    queue_manager.put(original, {"ana", "rui"})
    queue_manager.member_joined("ana")
    [restored] = queue_manager.replay_for("rui", 1, queue_manager.last_seq())
    assert restored == original


def test_reads_wait_for_the_queue_to_drain(queue_manager):
    for i in range(300):  # more than one batch
        queue_manager.put(msg(f"m{i}"))
    assert len(queue_manager.public_before(10**9)) == 300  # no explicit flush: the read does it


def test_public_before_returns_only_public_messages_before_the_number_oldest_first(queue_manager):
    queue_manager.put(msg("um"))
    queue_manager.put(msg("segredo", type=MsgType.DM, to="rui"), {"ana", "rui"})
    queue_manager.put(msg("dois"))
    cut = queue_manager.put(msg("tres"))
    queue_manager.put(msg("quatro"))
    assert texts(queue_manager.public_before(cut)) == ["um", "dois"]


def test_public_before_keeps_the_newest_when_there_are_too_many(queue_manager):
    for i in range(10):
        queue_manager.put(msg(f"m{i}"))
    assert texts(queue_manager.public_before(100, limit=3)) == ["m7", "m8", "m9"]
    assert HISTORY_LIMIT >= 1000


def test_replay_for_includes_public_and_only_that_persons_private_messages(queue_manager):
    queue_manager.put(msg("publica"))
    queue_manager.put(msg("ana->rui", type=MsgType.DM, to="rui"), {"ana", "rui"})
    queue_manager.put(msg("ana->bia", sender="ana", type=MsgType.DM, to="bia"), {"ana", "bia"})
    queue_manager.put(msg("resposta do bot", sender="bot", type=MsgType.BOT_RESP, req_id="r1"), {"bia"})
    got = queue_manager.replay_for("rui", 1, queue_manager.last_seq())
    assert texts(got) == ["publica", "ana->rui"]


def test_replay_for_matches_names_exactly_and_ignores_case(queue_manager):
    queue_manager.put(msg("para a_b", type=MsgType.DM, to="a_b"), {"ana", "a_b"})
    queue_manager.put(msg("para axb", type=MsgType.DM, to="axb"), {"ana", "axb"})  # "_" is a wildcard in LIKE
    assert texts(queue_manager.replay_for("A_B", 1, 99)) == ["para a_b"]
    assert texts(queue_manager.replay_for("axb", 1, 99)) == ["para axb"]


def test_replay_for_respects_the_range_and_since(queue_manager):
    first = queue_manager.put(msg("antes"))
    time.sleep(0.01)
    middle = msg("meio")
    queue_manager.put(middle)
    last = queue_manager.put(msg("depois"))
    queue_manager.put(msg("fora"))
    assert texts(queue_manager.replay_for("rui", first + 1, last)) == ["meio", "depois"]
    assert texts(queue_manager.replay_for("rui", 1, last, since_ts=middle.ts)) == ["depois"]


def test_a_question_without_an_answer_is_not_replayed(queue_manager):
    audience = {"rui"}
    queue_manager.put(msg("q1", sender="rui", type=MsgType.BOT_REQ, to="bot", req_id="r1"), audience)
    queue_manager.put(msg("a1", sender="bot", type=MsgType.BOT_RESP, req_id="r1"), audience)
    queue_manager.put(msg("q2", sender="rui", type=MsgType.BOT_REQ, to="bot", req_id="r2"), audience)  # never answered
    queue_manager.put(msg("q3", sender="rui", type=MsgType.BOT_REQ, to="bot", req_id="r3"), audience)
    queue_manager.put(msg("falhou", sender="server", type=MsgType.BOT_ERR, req_id="r3"), audience)
    assert texts(queue_manager.replay_for("rui", 1, 99)) == ["q1", "a1", "q3", "falhou"]


def test_members_are_recognised_by_name_without_case(queue_manager):
    queue_manager.put(msg("antes"))
    member, known = queue_manager.member_joined("Ana")
    assert not known and member.first_seq == 2 and not member.history_sent
    again, known = queue_manager.member_joined("ana")
    assert known and again == member
    assert queue_manager.member("ANA") == member
    assert queue_manager.member("rui") is None


def test_marking_the_history_as_sent_sticks(queue_manager):
    queue_manager.member_joined("ana")
    queue_manager.mark_history_sent("Ana")
    assert queue_manager.member("ana").history_sent
    queue_manager.mark_history_sent("ghost")  # unknown names are ignored


def test_many_threads_putting_at_once_lose_nothing(queue_manager):
    def worker(n):
        for i in range(100):
            queue_manager.put(msg(f"t{n}-{i}"))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert queue_manager.count() == 800
    assert queue_manager.last_seq() == 800


def test_the_database_file_is_created_and_a_new_start_discards_the_old_one(tmp_path):
    path = tmp_path / "data" / "chat.db"  # the folder does not exist yet
    events = []
    first = QueueManager(path, on_event=lambda level, text: events.append(text))
    first.start()
    first.put(msg("da sessao 1"))
    first.member_joined("ana")
    assert first.count() == 1
    first.stop()
    assert path.exists()
    assert rows(path, "SELECT json_extract(body, '$.content') FROM messages") == [("da sessao 1",)]  # the file really holds the message, readable by any SQLite tool

    second = QueueManager(path, on_event=lambda level, text: events.append(text))
    second.start()
    try:
        assert second.count() == 0 and second.last_seq() == 0
        assert second.member("ana") is None
        assert any("anterior foi apagado" in e for e in events)
    finally:
        second.stop()
    assert rows(path, "SELECT COUNT(*) FROM messages") == [(0,)]


def test_stop_writes_what_is_still_queued(tmp_path):
    path = tmp_path / "chat.db"
    manager = QueueManager(path)
    manager.start()
    for i in range(500):
        manager.put(msg(f"m{i}"))
    manager.stop()
    assert rows(path, "SELECT COUNT(*) FROM messages") == [(500,)]


def test_a_manager_can_be_started_again_after_stopping(tmp_path):
    manager = QueueManager(tmp_path / "chat.db")
    manager.start()
    manager.start()  # a second start is a no-op, not a second session
    manager.put(msg("a"))
    manager.stop()
    manager.stop()
    manager.start()
    assert manager.count() == 0
    manager.put(msg("b"))
    assert texts(manager.public_before(10)) == ["b"]
    manager.stop()


def test_without_a_path_everything_stays_in_memory():
    manager = QueueManager()
    assert manager.path == MEMORY
    manager.start()
    manager.put(msg("a"))
    assert manager.count() == 1
    manager.stop()


def test_a_server_starts_a_new_database_every_time_it_starts(tmp_path):
    path = tmp_path / "chat.db"
    server = ChatServer("127.0.0.1", 0, db_path=path)
    server.start()
    server.queue.put(msg("antiga"))
    server.queue.flush()
    server.stop()
    assert path.exists()

    server = ChatServer("127.0.0.1", 0, db_path=path)
    server.start()
    try:
        assert server.queue.count() == 0
    finally:
        server.stop()


def test_a_failure_to_bind_does_not_leave_the_database_running(tmp_path):
    server = ChatServer("999.999.999.999", 0, db_path=tmp_path / "chat.db")  # not an address: bind fails
    with pytest.raises(OSError):
        server.start()
    assert not server.queue.running
