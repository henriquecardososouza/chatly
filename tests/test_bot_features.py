"""The bot through a real server: conversation context, replies, attachments and generated files."""

import threading

import pytest

from bot import artifacts
from bot.bot_client import MAX_ANSWER_CHARS, BotClient
from bot.llm import StubLLM
from common import protocol
from common.files import FileAssembler, chunk_messages
from common.protocol import MsgType
from server.core import ChatServer

from conftest import Peer, RecordingObserver, wait_for


@pytest.fixture
def live_server():
    srv = ChatServer(host="127.0.0.1", port=0, observer=RecordingObserver())
    srv.start()
    yield srv
    srv.stop()


def start_bot(server, llm=None):
    bot = BotClient("127.0.0.1", server.port, "bot", llm or StubLLM())
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    wait_for(lambda: any(p.role == "bot" for p in server.participants()))
    return bot, thread


@pytest.fixture
def bot_for():
    started = []

    def _start(server, llm=None):
        bot, thread = start_bot(server, llm)
        started.append((bot, thread))
        return bot

    yield _start
    for bot, thread in started:
        bot.stop()
        thread.join(timeout=3)


def human(server, name):
    peer = Peer(server, name)
    wait_for(lambda: peer.got(MsgType.WELCOME))
    return peer


def say(peer, text, **fields):
    peer.send(protocol.make(MsgType.MSG, peer.name, text, **fields))


def upload(peer, data, file_id="f1", name="notas.txt", mime="text/plain"):
    for chunk in chunk_messages(peer.name, file_id, name, mime, data, to="bot"):
        peer.send(chunk)
    return {"id": file_id, "name": name, "size": len(data), "mime": mime}


class Scripted:
    """An LLM that returns a fixed answer and records what it was asked."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def ask(self, user, question, **extras):
        self.calls.append((user, question, extras))
        return self.answer


# ---- conversation context -----------------------------------------------------------------


def test_bot_sees_the_public_chat_that_happened_before_it_connected(live_server, bot_for):
    alice, bob = human(live_server, "alice"), human(live_server, "bob")
    say(alice, "a reunião é às 15h")
    say(bob, "eu levo o relatório")
    alice.dm("bob", "segredo entre nós")
    bob.wait(MsgType.DM)
    bob.wait(MsgType.MSG, "a reunião é às 15h")

    bot_for(live_server)
    say(alice, "@bot /contexto")
    context = alice.wait(MsgType.BOT_RESP).content
    assert "alice: a reunião é às 15h" in context and "bob: eu levo o relatório" in context
    assert "segredo" not in context
    assert "conversando com: alice" in context


def test_bot_sees_messages_sent_while_it_is_running_and_the_askers_own_questions_stay_private(live_server, bot_for):
    bot_for(live_server)
    alice, bob = human(live_server, "alice"), human(live_server, "bob")
    say(bob, "mensagem pública do bob")
    bob.wait(MsgType.MSG, "mensagem pública do bob")
    say(alice, "@bot guarde: pergunta privada da alice")
    alice.wait(MsgType.BOT_RESP)

    say(bob, "@bot /contexto")
    context = bob.wait(MsgType.BOT_RESP).content
    assert "bob: mensagem pública do bob" in context
    assert "pergunta privada da alice" not in context  # other users' bot conversations are not in the shared chat
    assert "Pessoas no chat agora: alice, bob" in context


def test_the_quoted_message_reaches_the_model(live_server, bot_for):
    llm = Scripted("ok")
    bot_for(live_server, llm)
    alice, bob = human(live_server, "alice"), human(live_server, "bob")
    say(bob, "o prazo é sexta")
    original = alice.wait(MsgType.MSG, "o prazo é sexta")
    say(alice, "@bot isso é viável?", reply_to=original.id)
    alice.wait(MsgType.BOT_RESP)
    assert llm.calls[0][2]["quote"] == ("bob", "o prazo é sexta")


# ---- attachments in -----------------------------------------------------------------------


def test_attachments_reach_the_model_with_their_bytes(live_server, bot_for):
    llm = Scripted("li o arquivo")
    bot_for(live_server, llm)
    alice = human(live_server, "alice")
    entry = upload(alice, "linha um\nlinha dois".encode(), name="notas.txt")
    say(alice, "@bot resuma o anexo", files=[entry])
    assert alice.wait(MsgType.BOT_RESP).content == "li o arquivo"
    (attachment,) = llm.calls[0][2]["attachments"]
    assert (attachment.name, attachment.mime, attachment.data) == ("notas.txt", "text/plain", b"linha um\nlinha dois")


def test_stub_acknowledges_attachments_and_replies(live_server, bot_for):
    bot_for(live_server)
    alice = human(live_server, "alice")
    entry = upload(alice, b"abc", name="a.txt")
    say(alice, "@bot ", files=[entry])  # an explicit mention with a file and nothing else
    assert "a.txt (3 B)" in alice.wait(MsgType.BOT_RESP).content


def test_a_missing_attachment_becomes_a_clear_bot_error(live_server, bot_for):
    bot = bot_for(live_server)
    alice = human(live_server, "alice")
    entry = upload(alice, b"conteudo", name="a.txt")
    wait_for(lambda: ("alice", "f1") in bot._files._done)  # the bot has the whole file...
    bot._files.discard_sender("alice")  # ...until it is lost, e.g. the transfer expired on the bot
    say(alice, "@bot veja", files=[entry])
    assert "não chegou completo" in alice.wait(MsgType.BOT_ERR).content


# ---- files out ----------------------------------------------------------------------------


def receive_files(peer, expected):
    wait_for(lambda: len({m.id for m in peer.got(MsgType.FILE)}) >= expected)
    assembler, done = FileAssembler(), {}
    for chunk in peer.got(MsgType.FILE):
        received = assembler.feed(chunk)
        if received:
            done[received.id] = received
    return done


def test_generated_pdf_is_delivered_as_a_file_and_declared_in_the_answer(live_server, bot_for):
    bot_for(live_server)
    alice, bob = human(live_server, "alice"), human(live_server, "bob")
    say(alice, "decidimos usar TLS")
    alice.wait(MsgType.MSG, "decidimos usar TLS")
    say(alice, "@bot /arquivo")

    answer = alice.wait(MsgType.BOT_RESP)
    assert answer.content == "Aqui está o arquivo de teste."
    (declared,) = answer.files
    assert declared["name"] == "teste.pdf" and declared["mime"] == "application/pdf"
    files = receive_files(alice, 1)
    assert files[declared["id"]].data.startswith(b"%PDF-") and len(files[declared["id"]].data) == declared["size"]

    bob.barrier(alice)
    assert not bob.got(MsgType.FILE)  # generated files go only to the person who asked


def test_the_conversation_placeholder_is_expanded_with_the_exact_transcript(live_server, bot_for):
    llm = Scripted('Ata pronta.\n<arquivo nome="ata.md">\n# Ata\n\n{{conversa}}\n\n## Resumo\nDecidimos tudo.\n</arquivo>')
    bot_for(live_server, llm)
    alice, bob = human(live_server, "alice"), human(live_server, "bob")
    say(alice, "vamos usar TLS em tudo")
    say(bob, "e o bot responde em pt-BR")
    bob.wait(MsgType.MSG, "vamos usar TLS em tudo")
    say(alice, "@bot gere a ata")

    alice.wait(MsgType.BOT_RESP)
    (file,) = receive_files(alice, 1).values()
    text = file.data.decode()
    assert file.name == "ata.md"
    assert "alice:** vamos usar TLS em tudo" in text and "bob:** e o bot responde em pt-BR" in text
    assert text.index("# Ata") < text.index("vamos usar TLS") < text.index("## Resumo")


def test_an_answer_that_is_only_a_file_still_gets_a_sentence(live_server, bot_for):
    bot_for(live_server, Scripted('<arquivo nome="a.txt">conteúdo</arquivo>'))
    alice = human(live_server, "alice")
    say(alice, "@bot um arquivo")
    assert alice.wait(MsgType.BOT_RESP).content == "Segue o arquivo."


def test_a_file_that_cannot_be_built_is_reported_but_the_answer_arrives(live_server, bot_for, monkeypatch):
    monkeypatch.setattr(artifacts, "render_pdf", lambda text, title=None: (_ for _ in ()).throw(RuntimeError("sem fonte")))
    bot_for(live_server, Scripted('Aqui.\n<arquivo nome="x.pdf"># x</arquivo>'))
    alice = human(live_server, "alice")
    say(alice, "@bot pdf")
    answer = alice.wait(MsgType.BOT_RESP)
    assert answer.files is None
    assert answer.content.startswith("Aqui.") and "Não consegui gerar 'x.pdf': sem fonte" in answer.content


def test_the_text_shown_in_chat_is_capped_but_files_are_not(live_server, bot_for):
    long_answer = "palavra " * 5000 + '\n<arquivo nome="grande.txt">' + "dados " * 8000 + "</arquivo>"
    bot_for(live_server, Scripted(long_answer))
    alice = human(live_server, "alice")
    say(alice, "@bot muito texto")
    answer = alice.wait(MsgType.BOT_RESP)
    assert len(answer.content) == MAX_ANSWER_CHARS and answer.content.endswith("…")
    (file,) = receive_files(alice, 1).values()
    assert len(file.data) == len(("dados " * 8000).strip())  # surrounding whitespace is trimmed


def test_two_users_asking_for_files_at_once_each_get_their_own(live_server, bot_for):
    bot_for(live_server, Scripted('Pronto.\n<arquivo nome="r.md">conteúdo</arquivo>'))
    alice, bob = human(live_server, "alice"), human(live_server, "bob")
    say(alice, "@bot um")
    say(bob, "@bot dois")
    for peer in (alice, bob):
        peer.wait(MsgType.BOT_RESP)
        (file,) = receive_files(peer, 1).values()
        assert file.name == "r.md"
