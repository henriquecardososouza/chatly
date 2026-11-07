import threading
import time

import pytest

from bot.bot_client import BotClient, BotRejected
from bot.llm import Delayed, LLMError, StubLLM
from common.protocol import MsgType
from server.core import ChatServer

from conftest import Peer, RecordingObserver, wait_for


@pytest.fixture
def live_server():
    srv = ChatServer(host="127.0.0.1", port=0, observer=RecordingObserver())
    srv.start()
    yield srv
    srv.stop()


class Harness:
    def __init__(self, server: ChatServer, llm, workers: int = 4) -> None:
        self.server = server
        self.client = BotClient("127.0.0.1", server.port, "bot", llm, workers=workers)
        self.thread = threading.Thread(target=self.client.serve_forever, daemon=True)
        self.thread.start()
        wait_for(lambda: any(p.role == "bot" for p in server.participants()))

    def stop(self) -> None:
        self.client.stop()
        self.thread.join(timeout=3)


@pytest.fixture
def start_bot(live_server):
    harnesses: list[Harness] = []

    def _start(llm, workers: int = 4) -> Harness:
        harness = Harness(live_server, llm, workers)
        harnesses.append(harness)
        return harness

    yield _start
    for harness in harnesses:
        harness.stop()


def human(server: ChatServer, name: str) -> Peer:
    peer = Peer(server, name)
    wait_for(lambda: peer.got(MsgType.WELCOME))
    return peer


def test_bot_registers_with_the_bot_role(live_server, start_bot):
    start_bot(StubLLM())
    assert [(p.name, p.role) for p in live_server.participants()] == [("bot", "bot")]


def test_question_is_answered_to_the_requester_only(live_server, start_bot):
    start_bot(StubLLM())
    alice, bob = human(live_server, "alice"), human(live_server, "bob")

    alice.say("@bot o que é TCP?")
    echo = alice.wait(MsgType.BOT_REQ)
    answer = alice.wait(MsgType.BOT_RESP)
    assert answer.req_id == echo.req_id
    assert "o que é TCP?" in answer.content
    assert answer.sender == "bot"

    bob.barrier(alice)
    assert not bob.got(MsgType.BOT_RESP)


def test_slow_llm_does_not_block_the_receiver_or_the_chat(live_server, start_bot):
    start_bot(Delayed(StubLLM(), 0.6, timeout=30), workers=4)
    users = [human(live_server, name) for name in ("a", "b", "c", "d")]
    watcher = human(live_server, "watcher")

    started = time.monotonic()
    for user in users:
        user.say("@bot pergunta")
    watcher.say("o chat continua funcionando")
    users[0].wait(MsgType.MSG, "o chat continua funcionando")
    chat_latency = time.monotonic() - started
    assert chat_latency < 0.4, "chat should not wait for the LLM"

    for user in users:
        user.wait(MsgType.BOT_RESP)
    total = time.monotonic() - started
    assert total < 1.5, f"4 requests on 4 workers should overlap, took {total:.2f}s"


def test_more_requests_than_workers_are_queued_and_all_answered(live_server, start_bot):
    start_bot(Delayed(StubLLM(), 0.1, timeout=30), workers=2)
    users = [human(live_server, f"u{i}") for i in range(6)]
    for user in users:
        user.say("@bot oi")
    for user in users:
        user.wait(MsgType.BOT_RESP)


class FailingLLM:
    def ask(self, user: str, question: str, **extras) -> str:
        if question == "crash":
            raise RuntimeError("boom")
        raise LLMError("Modelo indisponível")


def test_llm_failure_becomes_bot_err_with_the_same_req_id(live_server, start_bot):
    start_bot(FailingLLM())
    alice = human(live_server, "alice")
    alice.say("@bot qualquer coisa")
    request = alice.wait(MsgType.BOT_REQ)
    error = alice.wait(MsgType.BOT_ERR)
    assert (error.req_id, error.content) == (request.req_id, "Modelo indisponível")


def test_unexpected_exception_becomes_a_generic_bot_err(live_server, start_bot):
    start_bot(FailingLLM())
    alice = human(live_server, "alice")
    alice.say("@bot crash")
    assert alice.wait(MsgType.BOT_ERR).content == "Erro interno do bot"
    alice.say("@bot outra")
    alice.wait(MsgType.BOT_ERR, count=2)


def test_stub_fails_on_demand(live_server, start_bot):
    start_bot(StubLLM())
    alice = human(live_server, "alice")
    alice.say("@bot /erro")
    assert "simulada" in alice.wait(MsgType.BOT_ERR).content


def test_second_bot_is_rejected(live_server, start_bot):
    start_bot(StubLLM())
    duplicate = BotClient("127.0.0.1", live_server.port, "bot", StubLLM())
    with pytest.raises(BotRejected):
        duplicate.serve_forever()


def test_bot_reconnects_after_the_server_restarts(start_bot):
    server = ChatServer(host="127.0.0.1", port=0)
    server.start()
    port = server.port
    bot = BotClient("127.0.0.1", port, "bot", StubLLM())
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    wait_for(lambda: any(p.role == "bot" for p in server.participants()))

    server.stop()
    server = ChatServer(host="127.0.0.1", port=port)
    server.start()
    try:
        wait_for(lambda: any(p.role == "bot" for p in server.participants()), timeout=8)
        alice = human(server, "alice")
        alice.say("@bot voltou?")
        alice.wait(MsgType.BOT_RESP)
    finally:
        bot.stop()
        thread.join(timeout=3)
        server.stop()


def test_bot_waits_for_the_server_to_come_up():
    probe = ChatServer(host="127.0.0.1", port=0)
    probe.start()
    port = probe.port
    probe.stop()

    bot = BotClient("127.0.0.1", port, "bot", StubLLM())
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)
    server = ChatServer(host="127.0.0.1", port=port)
    server.start()
    try:
        wait_for(lambda: any(p.role == "bot" for p in server.participants()), timeout=8)
    finally:
        bot.stop()
        thread.join(timeout=3)
        server.stop()
