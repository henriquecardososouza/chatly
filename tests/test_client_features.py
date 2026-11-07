"""The chat window: replies, attachments, received files and Markdown, against a real server and bot."""

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from bot.bot_client import BotClient
from bot.llm import StubLLM
from client.connection import ChatConnection
from client.gui import chat_window as chat_window_module
from client.gui.chat_window import ChatWindow
from client.gui.widgets import BOT, ERROR, MessageRole, OTHER, OWN, ChatMessage
from common import protocol
from common.protocol import MAX_FILE_BYTES, MsgType
from server.core import ChatServer

from conftest import RecordingObserver, wait_for


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def pump(qapp, predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        qapp.processEvents()
        time.sleep(0.01)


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
def open_window(qapp, server, tmp_path):
    windows = []

    def _open(name):
        conn = ChatConnection("127.0.0.1", server.port, name)
        window = ChatWindow(conn, download_dir=tmp_path / f"downloads-{name}")
        window.show()
        conn.start()
        pump(qapp, lambda: window.status_text.text() == "Conectado")
        windows.append(window)
        return window

    yield _open
    for window in windows:
        window.conn.stop()


def messages(window):
    return [window.model.data(window.model.index(i), MessageRole) for i in range(window.model.rowCount())]


def find(window, text):
    return next((m for m in messages(window) if m.text == text), None)


def type_and_send(window, text):
    window.input.setText(text)
    window._send()


# ---- replies ------------------------------------------------------------------------------


def test_replying_to_a_public_message_shows_the_quote_to_everyone(qapp, open_window):
    alice, bob = open_window("alice"), open_window("bob")
    type_and_send(alice, "o prazo é sexta")
    pump(qapp, lambda: find(bob, "o prazo é sexta") is not None)

    bob.start_reply(find(bob, "o prazo é sexta"))
    assert bob.reply_bar.isVisible() and "Respondendo a alice" in bob.reply_label.text()
    type_and_send(bob, "confirmado")
    pump(qapp, lambda: find(alice, "confirmado") is not None)

    assert find(alice, "confirmado").quote == ("alice", "o prazo é sexta")
    assert find(bob, "confirmado").kind == OWN and find(alice, "confirmado").kind == OTHER
    assert not bob.reply_bar.isVisible()  # the reply is consumed by sending


def test_the_reply_can_be_cancelled_and_does_not_leak_into_the_next_message(qapp, open_window):
    alice, bob = open_window("alice"), open_window("bob")
    type_and_send(alice, "original")
    pump(qapp, lambda: find(bob, "original") is not None)
    bob.start_reply(find(bob, "original"))
    bob.cancel_reply()
    type_and_send(bob, "mensagem solta")
    pump(qapp, lambda: find(alice, "mensagem solta") is not None)
    assert find(alice, "mensagem solta").quote is None


def test_replying_to_a_private_message_continues_the_private_conversation(qapp, open_window):
    alice, bob = open_window("alice"), open_window("bob")
    alice._set_target("bob")
    type_and_send(alice, "segredo")
    pump(qapp, lambda: find(bob, "segredo") is not None)
    alice._set_target(None)

    bob.start_reply(find(bob, "segredo"))
    assert bob._dm_target == "alice" and bob.target_bar.isVisible()
    type_and_send(bob, "entendi")
    pump(qapp, lambda: find(alice, "entendi") is not None)
    reply = find(alice, "entendi")
    assert reply.private_to == "alice" and reply.quote == ("alice", "segredo")


def test_replying_to_the_bot_answer_asks_the_bot_with_that_answer_as_context(qapp, open_window, start_bot):
    llm = Scripted("A resposta do bot")
    start_bot(llm)
    alice = open_window("alice")
    type_and_send(alice, "@bot primeira pergunta")
    pump(qapp, lambda: any(m.kind == BOT for m in messages(alice)))

    answer = next(m for m in messages(alice) if m.kind == BOT)
    alice.start_reply(answer)
    assert alice._dm_target is None
    type_and_send(alice, "explique melhor")  # no @bot typed: replying to the bot implies it
    pump(qapp, lambda: len(llm.calls) == 2)
    assert llm.calls[1][1] == "explique melhor"
    assert llm.calls[1][2]["quote"] == ("bot", "A resposta do bot")


def test_system_and_error_messages_cannot_be_replied_to(qapp, open_window):
    alice = open_window("alice")
    system = next(m for m in messages(alice) if "entrou no chat" in m.text)
    assert system.id and not system.repliable
    alice.start_reply(system)
    alice.start_reply(ChatMessage(ERROR, "falha"))
    assert alice._reply is None and not alice.reply_bar.isVisible()


# ---- attachments --------------------------------------------------------------------------


def test_attachment_validation(qapp, open_window, tmp_path):
    alice = open_window("alice")
    good = tmp_path / "ok.txt"
    good.write_text("conteúdo")
    empty = tmp_path / "vazio.txt"
    empty.write_bytes(b"")
    huge = tmp_path / "enorme.bin"
    huge.write_bytes(bytes(MAX_FILE_BYTES + 1))

    alice.add_attachments([good, good, empty, huge, tmp_path / "inexistente.txt", tmp_path])
    assert alice._attachments == [good]  # duplicate ignored, bad ones refused
    errors = [m.text for m in messages(alice) if m.kind == ERROR]
    assert any("vazio.txt" in e for e in errors) and any("enorme.bin" in e and "limite" in e for e in errors)
    assert any("inexistente.txt" in e for e in errors)


def test_at_most_five_attachments(qapp, open_window, tmp_path):
    alice = open_window("alice")
    paths = []
    for i in range(7):
        path = tmp_path / f"f{i}.txt"
        path.write_text("x")
        paths.append(path)
    alice.add_attachments(paths)
    assert len(alice._attachments) == 5
    assert any("no máximo 5" in m.text for m in messages(alice))


def test_attachment_chips_can_be_removed_and_change_the_placeholder(qapp, open_window, tmp_path):
    alice = open_window("alice")
    path = tmp_path / "a.txt"
    path.write_text("x")
    alice.add_attachments([path])
    assert alice.attachments_bar.isVisible() and "anexos" in alice.input.placeholderText()
    alice.remove_attachment(path)
    assert not alice.attachments_bar.isVisible() and "anexos" not in alice.input.placeholderText()


def test_files_without_a_mention_are_shared_with_everyone_and_never_call_the_bot(
    qapp, open_window, start_bot, tmp_path
):
    llm = Scripted("não deveria ser chamado")
    start_bot(llm)
    alice, bob = open_window("alice"), open_window("bob")
    original = tmp_path / "ata.txt"
    original.write_bytes("ata da reunião".encode())

    alice.add_attachments([original])
    type_and_send(alice, "segue a ata")  # no @bot
    pump(qapp, lambda: find(bob, "segue a ata") is not None)

    received = find(bob, "segue a ata")
    assert received.kind == OTHER and received.sender == "alice"
    (chip,) = received.files
    assert chip.name == "ata.txt" and chip.path.startswith(str(bob.download_dir))
    with open(chip.path, "rb") as fh:
        assert fh.read() == "ata da reunião".encode()
    mine = find(alice, "segue a ata")
    assert mine.kind == OWN and mine.files[0].path == str(original)  # opens the original on our side
    assert not alice._attachments

    time.sleep(0.3)
    assert llm.calls == [] and not any(m.kind == "thinking" for m in messages(alice))


def test_a_file_alone_can_be_shared_without_any_text(qapp, open_window, tmp_path):
    alice, bob = open_window("alice"), open_window("bob")
    path = tmp_path / "foto.txt"
    path.write_bytes(b"conteudo")
    alice.add_attachments([path])
    type_and_send(alice, "")
    pump(qapp, lambda: any(m.files for m in messages(bob)))
    assert next(m for m in messages(bob) if m.files).files[0].name == "foto.txt"


def test_in_a_private_conversation_files_stay_private(qapp, open_window, tmp_path):
    alice, bob, carol = open_window("alice"), open_window("bob"), open_window("carol")
    path = tmp_path / "segredo.txt"
    path.write_bytes(b"so para o bob")
    alice.add_attachments([path])
    alice._set_target("bob")
    type_and_send(alice, "olha isso")
    pump(qapp, lambda: find(bob, "olha isso") is not None)

    received = find(bob, "olha isso")
    assert received.private_to == "bob" and received.files[0].path
    assert os.path.exists(received.files[0].path)
    time.sleep(0.3)
    assert find(carol, "olha isso") is None and not os.path.exists(carol.download_dir)


def test_the_attachment_hint_says_where_the_files_will_go(qapp, open_window, tmp_path):
    alice, _ = open_window("alice"), open_window("bob")
    path = tmp_path / "a.txt"
    path.write_bytes(b"x")
    alice.add_attachments([path])
    assert "compartilhados com todos" in alice.attachment_hint.text()
    alice.input.setText("@bot resuma")
    assert "ao bot" in alice.attachment_hint.text()
    alice.input.setText("")
    alice._set_target("bob")
    assert "só para bob" in alice.attachment_hint.text()


def test_received_files_do_not_stay_in_memory(qapp, open_window, tmp_path):
    alice, bob = open_window("alice"), open_window("bob")
    path = tmp_path / "a.txt"
    path.write_bytes(b"x" * 1000)
    alice.add_attachments([path])
    type_and_send(alice, "arquivo")
    pump(qapp, lambda: find(bob, "arquivo") is not None)
    assert find(bob, "arquivo").files[0].path  # it was saved to disk...
    assert not bob._assembler._done and not bob._assembler._partial  # ...and released from memory


def test_sending_attachments_delivers_the_files_to_the_bot(qapp, open_window, start_bot, tmp_path):
    llm = Scripted("li o arquivo")
    start_bot(llm)
    alice = open_window("alice")
    notes = tmp_path / "notas.md"
    notes.write_bytes("# Reunião\n\nficou decidido usar TLS".encode())  # exact bytes: no Windows newline translation
    data = tmp_path / "dados.csv"
    data.write_bytes(b"a,b\n1,2")

    alice.add_attachments([notes, data])
    type_and_send(alice, "@bot resuma os anexos")  # the explicit mention is what hands the files to the bot
    pump(qapp, lambda: any(m.kind == BOT for m in messages(alice)))

    user, question, extras = llm.calls[0]
    assert (user, question) == ("alice", "resuma os anexos")
    assert [(a.name, a.mime) for a in extras["attachments"]] == [("notas.md", "text/markdown"), ("dados.csv", "text/csv")]
    assert extras["attachments"][0].data.decode() == "# Reunião\n\nficou decidido usar TLS"
    own = next(m for m in messages(alice) if m.text == "@bot resuma os anexos")
    assert [(c.name, c.path) for c in own.files] == [("notas.md", str(notes)), ("dados.csv", str(data))]
    assert alice._attachments == [] and not alice.attachments_bar.isVisible()


def test_a_bare_mention_with_a_file_asks_the_bot_about_the_file(qapp, open_window, start_bot, tmp_path):
    llm = Scripted("ok")
    start_bot(llm)
    alice = open_window("alice")
    path = tmp_path / "a.txt"
    path.write_text("abc")
    alice.add_attachments([path])
    type_and_send(alice, "@bot")  # just the mention: the files are the question
    pump(qapp, lambda: len(llm.calls) == 1)
    assert llm.calls[0][1] == "" and llm.calls[0][2]["attachments"][0].name == "a.txt"


def test_an_unreadable_attachment_is_reported_and_nothing_is_sent(qapp, open_window, start_bot, tmp_path):
    llm = Scripted("ok")
    start_bot(llm)
    alice = open_window("alice")
    path = tmp_path / "some.txt"
    path.write_text("x")
    alice.add_attachments([path])
    path.unlink()  # vanishes between attaching and sending
    type_and_send(alice, "olha")
    pump(qapp, lambda: any("Não consegui enviar 'some.txt'" in m.text for m in messages(alice)))
    assert llm.calls == []


def test_sending_with_files_while_disconnected_is_refused(qapp, tmp_path):
    conn = ChatConnection("127.0.0.1", 1, "alice")
    assert conn.send_with_files("x", [tmp_path / "a.txt"]) is False


# ---- files received -----------------------------------------------------------------------


def test_bot_generated_files_are_saved_and_shown_as_clickable_chips(qapp, open_window, start_bot, monkeypatch):
    start_bot()
    alice = open_window("alice")
    type_and_send(alice, "decidimos usar TLS")
    type_and_send(alice, "@bot /arquivo")
    pump(qapp, lambda: any(m.kind == BOT for m in messages(alice)))

    answer = next(m for m in messages(alice) if m.kind == BOT)
    (chip,) = answer.files
    assert chip.name == "teste.pdf" and chip.path and chip.path.startswith(str(alice.download_dir))
    with open(chip.path, "rb") as fh:
        assert fh.read().startswith(b"%PDF-")

    opened = []
    monkeypatch.setattr(ChatWindow, "_open_file", staticmethod(lambda path: opened.append(path)))
    alice.view.file_clicked.disconnect()
    alice.view.file_clicked.connect(alice._open_file)
    index = alice.model.index(messages(alice).index(answer))
    alice.view.scrollTo(index)
    qapp.processEvents()
    rect, _ = alice.delegate.layout_for(answer, alice.view.font(), alice.view.viewport().width()).chips[0]
    item_top_left = alice.view.visualRect(index).topLeft()
    QTest.mouseClick(alice.view.viewport(), Qt.LeftButton, pos=item_top_left + rect.center().toPoint())
    assert opened == [chip.path]


def test_clicking_outside_a_chip_does_nothing(qapp, open_window, start_bot, monkeypatch):
    start_bot()
    alice = open_window("alice")
    type_and_send(alice, "@bot /arquivo")
    pump(qapp, lambda: any(m.kind == BOT for m in messages(alice)))
    answer = next(m for m in messages(alice) if m.kind == BOT)
    width = alice.view.viewport().width()
    assert alice.delegate.chip_at(answer, alice.view.font(), width, QPoint(1, 1)) is None


def test_two_files_with_the_same_name_do_not_overwrite_each_other(qapp, open_window, start_bot):
    start_bot()
    alice = open_window("alice")
    for _ in range(2):
        type_and_send(alice, "@bot /arquivo")
    pump(qapp, lambda: sum(m.kind == BOT for m in messages(alice)) == 2)
    paths = sorted(c.path for m in messages(alice) if m.kind == BOT for c in m.files)
    assert [os.path.basename(p) for p in paths] == ["teste (2).pdf", "teste.pdf"]


def test_a_file_that_failed_to_arrive_is_shown_as_unavailable(qapp, open_window):
    alice = open_window("alice")
    alice.handle_message(
        protocol.Message(
            MsgType.BOT_RESP, "bot", "Aqui está", to="alice", req_id="x", id="b1", ts=1.0,
            files=[{"id": "nunca-chegou", "name": "perdido.pdf", "size": 10, "mime": "application/pdf"}],
        )
    )
    answer = next(m for m in messages(alice) if m.kind == BOT)
    assert answer.files[0].path is None


def test_saving_failures_are_reported(qapp, open_window, start_bot, tmp_path):
    start_bot()
    alice = open_window("alice")
    blocker = tmp_path / "ocupado"
    blocker.write_text("sou um arquivo, não uma pasta")
    alice.download_dir = blocker / "dentro"
    type_and_send(alice, "@bot /arquivo")
    pump(qapp, lambda: any("Não consegui salvar 'teste.pdf'" in m.text for m in messages(alice)))


# ---- markdown and layout ------------------------------------------------------------------


def test_bot_answers_render_markdown_but_human_messages_stay_literal(qapp, open_window):
    alice = open_window("alice")
    width = alice.view.viewport().width()
    bot = ChatMessage(BOT, "## Título\n\nTexto com **negrito** e `código`.", "bot", private_to="alice")
    human = ChatMessage(OTHER, "texto com **asteriscos** e # hash", "bob")
    bot_text = alice.delegate.layout_for(bot, alice.view.font(), width).body_doc.toPlainText()
    human_text = alice.delegate.layout_for(human, alice.view.font(), width).body_doc.toPlainText()
    assert "##" not in bot_text and "**" not in bot_text and "Título" in bot_text and "negrito" in bot_text
    assert human_text == "texto com **asteriscos** e # hash"


def test_markdown_tables_and_code_blocks_are_rendered(qapp, open_window):
    alice = open_window("alice")
    text = "| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint('oi')\n```"
    doc = alice.delegate.layout_for(ChatMessage(BOT, text, "bot"), alice.view.font(), 700).body_doc
    plain = doc.toPlainText()
    assert "print('oi')" in plain and "|---|" not in plain
    assert doc.rootFrame().childFrames()  # the table is a real table, not text


def test_layouts_are_cached_per_width(qapp, open_window):
    alice = open_window("alice")
    msg = ChatMessage(BOT, "## x\n\ncorpo", "bot")
    delegate, font = alice.delegate, alice.view.font()
    first = delegate.layout_for(msg, font, 700)
    assert delegate.layout_for(msg, font, 700) is first
    assert delegate.layout_for(msg, font, 500) is not first


def test_long_unbreakable_code_lines_stay_inside_the_bubble(qapp, open_window):
    alice = open_window("alice")
    layout = alice.delegate.layout_for(ChatMessage(BOT, "```\n" + "x" * 400 + "\n```", "bot"), alice.view.font(), 700)
    assert layout.bubble.right() <= 700


def test_quotes_and_file_chips_make_bubbles_taller(qapp, open_window):
    alice = open_window("alice")
    plain = ChatMessage(OTHER, "oi", "bob")
    decorated = ChatMessage(OTHER, "oi", "bob", quote=("alice", "algo antigo"))
    from client.gui.widgets import FileChip

    with_file = ChatMessage(BOT, "oi", "bot", files=[FileChip("a.pdf", 10, "/tmp/a.pdf")])
    heights = [alice.delegate.layout_for(m, alice.view.font(), 700).height for m in (plain, decorated, with_file)]
    assert heights[1] > heights[0] and heights[2] > heights[0]
