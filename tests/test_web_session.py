"""WebSession: the same behavior as the Qt window, expressed as JSON events, against a real server and bot."""

import threading
import time

import pytest

from bot.bot_client import BotClient
from bot.llm import StubLLM
from common import protocol
from common.files import chunk_messages
from common.protocol import MAX_FILE_BYTES, MAX_FILES_PER_MESSAGE, MsgType
from server.core import ChatServer
from web import session as session_module
from web.session import UploadRefused, WebSession

from conftest import Peer, RecordingObserver, wait_for


class Events:
    """Collects what a session emits (called from network threads)."""

    def __init__(self):
        self.items = []
        self._lock = threading.Lock()

    def __call__(self, event):
        with self._lock:
            self.items.append(event)

    def of(self, kind):
        with self._lock:
            return [e for e in self.items if e["t"] == kind]

    def messages(self):
        return [e["m"] for e in self.of("msg")]

    def find(self, text):
        return next((m for m in self.messages() if m["text"] == text), None)

    def wait_msg(self, text, timeout=4.0):
        wait_for(lambda: self.find(text) is not None, timeout)
        return self.find(text)


@pytest.fixture
def server():
    srv = ChatServer(host="127.0.0.1", port=0, observer=RecordingObserver())
    srv.start()
    yield srv
    srv.stop()


class Scripted:
    def __init__(self, answer="ok"):
        self.answer, self.calls = answer, []

    def ask(self, user, question, **extras):
        self.calls.append((user, question, extras))
        return self.answer


@pytest.fixture
def start_bot(server):
    started = []

    def _start(llm=None):
        bot = BotClient("127.0.0.1", server.port, "bot", llm or StubLLM())
        thread = threading.Thread(target=bot.serve_forever, daemon=True)
        thread.start()
        started.append((bot, thread))
        wait_for(lambda: any(p.role == "bot" for p in server.participants()))
        return bot

    yield _start
    for bot, thread in started:
        bot.stop()
        thread.join(timeout=3)


@pytest.fixture
def open_session(server):
    sessions = []

    def _open(name, **kwargs):
        events = Events()
        session = WebSession(name, "127.0.0.1", server.port, None, "bot", events, **kwargs)
        session.start()
        sessions.append(session)
        return session, events

    yield _open
    for session in sessions:
        session.close()


def connected(open_session, name):
    session, events = open_session(name)
    wait_for(lambda: events.of("ready"))
    wait_for(lambda: events.of("users"))
    return session, events


def human(server, name):
    peer = Peer(server, name)
    wait_for(lambda: peer.got(MsgType.WELCOME))
    return peer


# ---- connecting ---------------------------------------------------------------------------


def test_connecting_emits_state_ready_and_the_user_list(open_session):
    session, events = connected(open_session, "alice")
    assert [e["state"] for e in events.of("state")][:2] == ["connecting", "connected"]
    (ready,) = events.of("ready")
    assert ready["name"] == "alice" and ready["bot"] == "bot" and ready["tls"] is False
    assert ready["session"] == session.id and len(session.id) == 32
    assert ready["limits"] == {"max_file": MAX_FILE_BYTES, "max_files": MAX_FILES_PER_MESSAGE}
    users = events.of("users")[-1]
    assert users["me"] == "alice" and {"name": "alice", "role": "human"} in users["users"]


def test_a_refused_connection_reports_login_failed(server, open_session):
    port = server.port
    server.stop()
    events = Events()
    session = WebSession("alice", "127.0.0.1", port, None, "bot", events)
    session.start()
    wait_for(lambda: events.of("login_failed"))
    assert "recusada" in events.of("login_failed")[0]["reason"]
    session.close()


def test_a_taken_name_reports_login_failed(server, open_session):
    connected(open_session, "alice")
    _, events = open_session("alice")
    wait_for(lambda: events.of("login_failed"))
    assert "em uso" in events.of("login_failed")[0]["reason"]


def test_a_replacing_session_waits_for_the_old_name_to_be_freed(server, open_session):
    old, _ = connected(open_session, "alice")
    _, events = open_session("alice", retry_taken_name=True)  # as after a page reload
    time.sleep(0.2)
    assert not events.of("login_failed")
    old.close()
    wait_for(lambda: events.of("ready"))
    assert not events.of("login_failed")


def test_the_retry_gives_up_if_the_name_never_frees_up(server, open_session, monkeypatch):
    monkeypatch.setattr(session_module, "RETRY_DELAY", 0.05)
    monkeypatch.setattr(session_module, "MAX_NAME_RETRIES", 3)
    connected(open_session, "alice")
    _, events = open_session("alice", retry_taken_name=True)
    wait_for(lambda: events.of("login_failed"))


# ---- messages -----------------------------------------------------------------------------


def test_public_messages_are_mapped_to_own_other_and_system_bubbles(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    joined = events.wait_msg("bob entrou no chat")
    assert joined["kind"] == "system" and joined["reply"] is None

    bob.say("oi alice")
    other = events.wait_msg("oi alice")
    assert (other["kind"], other["sender"], other["private_to"]) == ("other", "bob", None)
    assert other["id"] and other["reply"] == {"dm": None, "bot": False}

    session.handle_command({"t": "send", "text": "oi bob"})
    own = events.wait_msg("oi bob")
    assert own["kind"] == "own" and own["sender"] == "alice"


def test_private_messages_know_who_to_reply_to(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    bob.dm("alice", "psiu")
    incoming = events.wait_msg("psiu")
    assert (incoming["kind"], incoming["private_to"]) == ("other", "alice")
    assert incoming["reply"] == {"dm": "bob", "bot": False}

    session.handle_command({"t": "send", "text": "oi", "dm": "bob"})
    outgoing = events.wait_msg("oi")
    assert (outgoing["kind"], outgoing["private_to"]) == ("own", "bob")
    assert outgoing["reply"] == {"dm": "bob", "bot": False}  # replying to our own DM continues with the same person


def test_a_reply_carries_the_servers_quote(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    bob.say("o prazo é sexta")
    original = events.wait_msg("o prazo é sexta")
    session.handle_command({"t": "send", "text": "confirmado", "reply_to": original["id"]})
    reply = events.wait_msg("confirmado")
    assert reply["quote"] == {"from": "bob", "text": "o prazo é sexta"}


def test_bot_questions_show_a_thinking_placeholder_that_is_resolved(server, open_session, start_bot):
    llm = Scripted("A resposta")
    start_bot(llm)
    session, events = connected(open_session, "alice")
    session.handle_command({"t": "send", "text": "@bot qual a capital?"})

    own = events.wait_msg("@bot qual a capital?")
    assert own["kind"] == "own"
    thinking = next(m for m in events.messages() if m["kind"] == "thinking")
    assert thinking["question"] == "qual a capital?" and thinking["req_id"]

    wait_for(lambda: events.of("resolve"))
    resolved = events.of("resolve")[0]
    assert resolved["req_id"] == thinking["req_id"]
    answer = resolved["m"]
    assert (answer["kind"], answer["text"], answer["question"]) == ("bot", "A resposta", "qual a capital?")
    assert answer["private_to"] == "alice" and answer["reply"] == {"dm": None, "bot": True}


def test_a_bot_error_resolves_the_placeholder_with_an_error(server, open_session, start_bot):
    start_bot()
    session, events = connected(open_session, "alice")
    session.handle_command({"t": "send", "text": "@bot /erro"})
    wait_for(lambda: events.of("resolve"))
    assert events.of("resolve")[0]["m"]["kind"] == "error"
    assert "simulada" in events.of("resolve")[0]["m"]["text"]


def test_asking_the_bot_with_it_offline_shows_the_error(server, open_session):
    session, events = connected(open_session, "alice")
    session.handle_command({"t": "send", "text": "@bot alguém?"})
    wait_for(lambda: any(m["kind"] == "error" and "offline" in m["text"] for m in events.messages()))


def test_replying_to_a_bot_answer_asks_the_bot_without_typing_the_mention(server, open_session, start_bot):
    llm = Scripted("resposta")
    start_bot(llm)
    session, events = connected(open_session, "alice")
    session.handle_command({"t": "send", "text": "@bot primeira"})
    wait_for(lambda: events.of("resolve"))
    answer_id = events.of("resolve")[0]["m"]["id"]

    session.handle_command({"t": "send", "text": "explique melhor", "reply_to": answer_id})
    wait_for(lambda: len(llm.calls) == 2)
    assert llm.calls[1][1] == "explique melhor" and llm.calls[1][2]["quote"] == ("bot", "resposta")


def test_connection_loss_is_reported_and_pending_questions_are_abandoned():
    events = Events()
    session = WebSession("alice", "127.0.0.1", 1, None, "bot", events)  # never started: states are fed by hand
    session._on_state("connected")
    session._on_message(protocol.Message(MsgType.BOT_REQ, "alice", "pergunta", req_id="r1", ts=1.0, to="bot"))
    session._on_state("reconnecting")
    assert events.find("Conexão perdida. Tentando reconectar…")["kind"] == "error"
    abandoned = next(e for e in events.of("resolve") if e["req_id"] == "r1")
    assert abandoned["m"]["kind"] == "error" and abandoned["m"]["question"] == "pergunta"
    session._on_state("connected")
    assert events.find("Reconectado")["kind"] == "system"
    assert len(events.of("ready")) == 1  # the page is told once


def test_a_session_that_never_connected_stays_quiet_when_it_reconnects():
    events = Events()
    session = WebSession("alice", "127.0.0.1", 1, None, "bot", events)
    session._on_state("reconnecting")
    assert events.find("Conexão perdida. Tentando reconectar…") is None


# ---- attachments --------------------------------------------------------------------------


def test_upload_validation():
    session = WebSession("alice", "127.0.0.1", 1, None, "bot", Events())
    with pytest.raises(UploadRefused):
        session.add_upload("vazio.txt", b"")
    with pytest.raises(UploadRefused):
        session.add_upload("enorme.bin", bytes(MAX_FILE_BYTES + 1))
    info = session.add_upload("../../etc/passwd", b"x")
    assert info["name"] == "passwd" and info["size"] == 1 and info["mime"] == "application/octet-stream"
    for i in range(MAX_FILES_PER_MESSAGE - 1):
        session.add_upload(f"f{i}.txt", b"x")
    with pytest.raises(UploadRefused, match="no máximo"):
        session.add_upload("sexto.txt", b"x")


def test_pending_uploads_have_a_total_size_limit():
    session = WebSession("alice", "127.0.0.1", 1, None, "bot", Events())
    big = bytes(MAX_FILE_BYTES)
    for i in range(MAX_FILES_PER_MESSAGE):
        session.add_upload(f"f{i}.bin", big)
    session.remove_upload(next(iter(session._uploads)))
    session.add_upload("de-novo.bin", big)  # removing frees the room
    assert len(session._uploads) == MAX_FILES_PER_MESSAGE


def test_attachments_can_be_removed_by_command():
    session = WebSession("alice", "127.0.0.1", 1, None, "bot", Events())
    info = session.add_upload("a.txt", b"x")
    session.handle_command({"t": "unattach", "id": info["id"]})
    assert not session._uploads


def test_files_without_a_mention_are_shared_and_never_call_the_bot(server, open_session, start_bot):
    llm = Scripted("não deveria ser chamado")
    start_bot(llm)
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    info = session.add_upload("ata.txt", "ata da reunião".encode())

    session.handle_command({"t": "send", "text": "segue a ata", "uploads": [info["id"]]})
    shared = wait_for_msg(bob, "segue a ata")
    assert shared.files[0]["name"] == "ata.txt"
    chunk = bob.wait(MsgType.FILE)
    assert (chunk.sender, chunk.to) == ("alice", None)
    own = events.wait_msg("segue a ata")
    size = len("ata da reunião".encode())
    assert own["kind"] == "own" and own["files"] == [{"name": "ata.txt", "size": size, "url": None, "state": "own"}]
    time.sleep(0.3)
    assert llm.calls == [] and not session._uploads


def wait_for_msg(peer, text):
    return peer.wait(MsgType.MSG, text)


def test_a_mention_hands_the_files_to_the_bot(server, open_session, start_bot):
    llm = Scripted("li")
    start_bot(llm)
    session, events = connected(open_session, "alice")
    info = session.add_upload("notas.md", b"# titulo")
    session.handle_command({"t": "send", "text": "@bot resuma", "uploads": [info["id"]]})
    wait_for(lambda: events.of("resolve"))
    (attachment,) = llm.calls[0][2]["attachments"]
    assert (attachment.name, attachment.mime, attachment.data) == ("notas.md", "text/markdown", b"# titulo")


def test_a_bare_mention_with_a_file_asks_about_the_file(server, open_session, start_bot):
    llm = Scripted("ok")
    start_bot(llm)
    session, events = connected(open_session, "alice")
    info = session.add_upload("a.txt", b"abc")
    session.handle_command({"t": "send", "text": "@bot", "uploads": [info["id"]]})
    wait_for(lambda: len(llm.calls) == 1)
    assert llm.calls[0][1] == "" and llm.calls[0][2]["attachments"][0].name == "a.txt"


def test_files_in_a_private_conversation_stay_private(server, open_session):
    session, events = connected(open_session, "alice")
    bob, carol = human(server, "bob"), human(server, "carol")
    info = session.add_upload("segredo.txt", b"so bob")
    session.handle_command({"t": "send", "text": "olha", "dm": "bob", "uploads": [info["id"]]})
    dm = bob.wait(MsgType.DM, "olha")
    assert dm.files[0]["name"] == "segredo.txt"
    time.sleep(0.3)
    assert not carol.got(MsgType.FILE) and not carol.got(MsgType.DM)


def test_a_missing_attachment_is_reported_and_nothing_is_sent(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    session.handle_command({"t": "send", "text": "olha", "uploads": ["inexistente"]})
    wait_for(lambda: any(m["kind"] == "error" and "anexo" in m["text"] for m in events.messages()))
    time.sleep(0.2)
    assert not bob.got(MsgType.MSG, "olha")


def test_sending_while_disconnected_is_refused():
    events = Events()
    session = WebSession("alice", "127.0.0.1", 1, None, "bot", events)
    session.handle_command({"t": "send", "text": "oi"})
    assert events.find("Sem conexão com o servidor. Aguarde a reconexão.")["kind"] == "error"


def test_empty_sends_and_unknown_commands_are_ignored(server, open_session):
    session, events = connected(open_session, "alice")
    events.wait_msg("alice entrou no chat")  # everything the connection itself produces has arrived
    before = len(events.items)
    session.handle_command({"t": "send", "text": "   "})
    session.handle_command({"t": "inexistente"})
    session.handle_command({"t": "send", "text": 5, "dm": 7, "reply_to": [], "uploads": "x"})
    time.sleep(0.2)
    assert len(events.items) == before


# ---- files received -----------------------------------------------------------------------


def test_files_shared_by_others_become_downloads(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    data = "conteúdo do arquivo".encode()
    for chunk in chunk_messages("bob", "f1", "relatório.txt", "text/plain", data, to=None):
        bob.send(chunk)
    bob.send(protocol.make(MsgType.MSG, "bob", "segue", files=[
        {"id": "f1", "name": "relatório.txt", "size": len(data), "mime": "text/plain"}
    ]))
    message = events.wait_msg("segue")
    (chip,) = message["files"]
    assert chip["state"] == "ready" and chip["url"].startswith(f"/download/{session.id}/")
    stored = session.download(chip["url"].rsplit("/", 1)[1])
    assert (stored.name, stored.data) == ("relatório.txt", data)


def test_a_file_that_never_arrived_is_marked_missing(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    bob.send(protocol.make(MsgType.MSG, "bob", "falhou", files=[]))
    session._on_message(protocol.Message(
        MsgType.MSG, "bob", "sem arquivo", ts=1.0, id="x",
        files=[{"id": "nunca", "name": "a.pdf", "size": 10, "mime": "application/pdf"}],
    ))
    assert events.find("sem arquivo")["files"] == [{"name": "a.pdf", "size": 10, "url": None, "state": "missing"}]


def test_bot_generated_files_arrive_as_downloads(server, open_session, start_bot):
    start_bot()
    session, events = connected(open_session, "alice")
    session.handle_command({"t": "send", "text": "@bot /arquivo"})
    wait_for(lambda: events.of("resolve"))
    answer = events.of("resolve")[0]["m"]
    (chip,) = answer["files"]
    assert chip["name"] == "teste.pdf" and chip["state"] == "ready"
    assert session.download(chip["url"].rsplit("/", 1)[1]).data.startswith(b"%PDF-")


def test_received_files_are_capped_per_session_keeping_the_newest(server, open_session, monkeypatch):
    monkeypatch.setattr(session_module, "MAX_STORED_BYTES", 150)
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    tokens = []
    for i in range(3):
        data = bytes([i]) * 100
        for chunk in chunk_messages("bob", f"f{i}", f"f{i}.bin", "application/octet-stream", data, to=None):
            bob.send(chunk)
        bob.send(protocol.make(MsgType.MSG, "bob", f"arquivo {i}", files=[
            {"id": f"f{i}", "name": f"f{i}.bin", "size": 100, "mime": "application/octet-stream"}
        ]))
        tokens.append(events.wait_msg(f"arquivo {i}")["files"][0]["url"].rsplit("/", 1)[1])
    assert session.download(tokens[0]) is None and session.download(tokens[2]) is not None


# ---- closing ------------------------------------------------------------------------------


def test_closing_leaves_the_chat_and_silences_the_session(server, open_session):
    session, events = connected(open_session, "alice")
    bob = human(server, "bob")
    info = session.add_upload("a.txt", b"x")
    session.close()
    bob.wait(MsgType.MSG, "alice saiu do chat")
    assert [p.name for p in server.participants() if p.role == "human"] == ["bob"]
    assert not session._uploads
    count = len(events.items)
    bob.say("alguém aí?")
    time.sleep(0.3)
    assert len(events.items) == count
    session.close()  # idempotent
    assert info["id"]


# ---- history and returning names ----------------------------------------------------------
def test_the_history_command_goes_out_as_a_public_message_even_in_a_private_conversation(server, open_session):
    alice, alice_events = connected(open_session, "alice")
    alice.handle_command({"t": "send", "text": "mensagem antiga", "dm": None, "reply_to": None, "uploads": []})
    alice_events.wait_msg("mensagem antiga")
    bob = human(server, "bob")
    alice.handle_command({"t": "send", "text": "/enviar-historico @bob", "dm": "bob", "reply_to": None, "uploads": []})
    bob.wait(MsgType.MSG, "alice enviou o histórico da conversa para bob")
    assert "mensagem antiga" in [m.content for m in bob.got(MsgType.MSG)]
    assert not bob.got(MsgType.DM)  # it was not sent to bob as a private message
    badge = alice_events.wait_msg("alice enviou o histórico da conversa para bob")  # everyone sees it
    assert badge["kind"] == "system" and badge["placed"]


def test_a_session_with_the_same_name_gets_back_the_messages_of_the_one_before(server, open_session):
    first, first_events = connected(open_session, "alice")
    bob = human(server, "bob")
    bob.say("oi alice")
    first_events.wait_msg("oi alice")
    bob.dm("alice", "só para você")
    wait_for(lambda: any(m["private_to"] for m in first_events.messages()))
    first.close()  # the page was reloaded or closed
    bob.say("alice, você saiu?")

    second, events = connected(open_session, "alice")
    wait_for(lambda: any(m["text"].startswith("Bem-vindo(a) de volta, alice!") for m in events.messages()))
    texts = [m["text"] for m in events.messages()]
    assert {"oi alice", "só para você", "alice, você saiu?"} <= set(texts)
    private = events.find("só para você")
    assert private["private_to"] == "alice" and private["kind"] == "other"
    notice = next(t for t in texts if t.startswith("Bem-vindo(a) de volta, alice!"))
    assert events.find(notice)["kind"] == "system"
    assert texts.index("oi alice") < texts.index(notice)  # the recovered messages come first
    assert events.find("oi alice")["placed"] and events.find("só para você")["placed"]  # the page puts them in place by time
    assert not events.find(notice)["placed"] or events.find(notice)["ts"] >= events.find("oi alice")["ts"]
