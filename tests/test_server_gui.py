import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from common import protocol
from common.protocol import MsgType
from server.core import ChatServer, ParticipantInfo
from server.gui.main_window import ALL_TYPES, ServerWindow
from server.gui.models import EventRow, EventsModel, MessageFilter, MessageRow, MessagesModel, ParticipantsModel

from conftest import Peer, wait_for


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
def window(qapp):
    win = ServerWindow(
        lambda bridge: ChatServer(host="127.0.0.1", port=0, observer=bridge),
        "127.0.0.1:0",
        tls_enabled=False,
    )
    win.show()
    win.start_server()
    yield win
    win.close()


def join(window: ServerWindow, qapp, name: str, role: str = "human") -> Peer:
    peer = Peer(window.server, name, role)
    wait_for(lambda: peer.got(MsgType.WELCOME))
    return peer


def names(window: ServerWindow) -> list[str]:
    return [window.participants.row_at(i).name for i in range(window.participants.rowCount())]


def test_event_model_is_capped_and_clearable():
    model = EventsModel()
    for i in range(5100):
        model.append(EventRow(float(i), "info", str(i)))
    assert model.rowCount() == 5000
    assert model.row_at(0).text == "100"
    model.clear()
    assert model.rowCount() == 0


def test_participants_model_updates_in_place_when_names_are_unchanged():
    model = ParticipantsModel()
    info = lambda sent: ParticipantInfo("alice", "human", "1.2.3.4:5", True, 0.0, sent)
    model.set_participants([info(0)])
    resets = []
    model.modelReset.connect(lambda: resets.append(1))
    model.set_participants([info(3)])
    assert not resets
    assert model.data(model.index(0, 5)) == "3"
    assert model.data(model.index(0, 3)) == "Sim"


def test_message_filter_by_type_and_user():
    source = MessagesModel()
    for msg in (
        protocol.make(MsgType.MSG, "alice", "oi"),
        protocol.make(MsgType.DM, "alice", "psiu", to="bob"),
        protocol.make(MsgType.BOT_REQ, "carol", "pergunta", to="bot", req_id="r1"),
    ):
        source.append(MessageRow(0.0, msg))
    proxy = MessageFilter()
    proxy.setSourceModel(source)
    assert proxy.rowCount() == 3
    proxy.set_type("DM")
    assert proxy.rowCount() == 1
    proxy.set_type(None)
    proxy.set_user("BOB")
    assert proxy.rowCount() == 1
    proxy.set_user("carol")
    assert proxy.rowCount() == 1
    proxy.set_user("nobody")
    assert proxy.rowCount() == 0


def test_participants_panel_follows_joins_and_leaves(qapp, window):
    alice = join(window, qapp, "alice")
    bot = join(window, qapp, "bot", "bot")
    pump(qapp, lambda: sorted(names(window)) == ["alice", "bot"])
    assert window.clients_label.text().count("2")

    alice.leave()
    pump(qapp, lambda: names(window) == ["bot"])
    bot.leave()


def test_messages_panel_shows_routed_traffic_and_bot_rows(qapp, window):
    alice = join(window, qapp, "alice")
    bot = join(window, qapp, "bot", "bot")
    alice.say("@bot o que é um socket?")
    request = bot.wait(MsgType.BOT_REQ)
    bot.reply(request.req_id, "Uma extremidade de comunicação.")
    alice.wait(MsgType.BOT_RESP)

    types = lambda: [window.messages.row_at(i).msg.type for i in range(window.messages.rowCount())]
    pump(qapp, lambda: MsgType.BOT_RESP in types() and MsgType.BOT_REQ in types())

    window.type_filter.setCurrentText("BOT_RESP")
    assert window.message_filter.rowCount() == 1
    window.type_filter.setCurrentText(ALL_TYPES)
    assert window.message_filter.rowCount() == window.messages.rowCount()


def test_file_transfers_show_up_as_one_row_per_file_and_can_be_filtered(qapp, window):
    from common.files import chunk_messages
    from common.protocol import FILE_CHUNK_BYTES

    alice = join(window, qapp, "alice")
    bot = join(window, qapp, "bot", "bot")
    for chunk in chunk_messages("alice", "f1", "ata.txt", "text/plain", bytes(FILE_CHUNK_BYTES * 3), to="bot"):
        alice.send(chunk)
    wait_for(lambda: len(bot.got(MsgType.FILE)) == 3)

    window.type_filter.setCurrentText("FILE")
    pump(qapp, lambda: window.message_filter.rowCount() == 1)  # three chunks, a single summary row
    row = window.messages.row_at(window.message_filter.mapToSource(window.message_filter.index(0, 0)).row())
    assert row.msg.type is MsgType.FILE and row.msg.content == "ata.txt (96 KB)"
    assert (row.msg.sender, row.msg.to) == ("alice", "bot")


def test_events_panel_logs_with_levels(qapp, window):
    join(window, qapp, "alice")
    pump(qapp, lambda: any("alice identificou-se" in window.events.row_at(i).text for i in range(window.events.rowCount())))


def test_kick_disconnects_the_selected_participant(qapp, window):
    alice = join(window, qapp, "alice")
    pump(qapp, lambda: names(window) == ["alice"])
    assert not window.kick_button.isEnabled()

    window.participants_view.selectRow(0)
    assert window.kick_button.isEnabled()
    window.kick_selected()
    wait_for(lambda: alice.channel.closed)
    pump(qapp, lambda: names(window) == [])


def test_stop_and_restart_from_the_toolbar(qapp, window):
    alice = join(window, qapp, "alice")
    pump(qapp, lambda: names(window) == ["alice"])

    window.toggle_server()
    pump(qapp, lambda: window.status_text.text() == "Parado")
    assert window.participants.rowCount() == 0
    assert window.toggle_button.text() == "Iniciar servidor"
    assert alice.channel.closed

    window.toggle_server()
    assert window.status_text.text() == "Em execução"
    join(window, qapp, "alice")
    pump(qapp, lambda: names(window) == ["alice"])


def test_start_failure_is_reported_in_events_not_raised(qapp, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(args))

    def broken(bridge):
        raise FileNotFoundError("certs/server.pem")

    win = ServerWindow(broken, "127.0.0.1:0", tls_enabled=True)
    win.start_server()
    assert shown
    assert win.server is None
    assert win.events.row_at(0).level == "error"
    win.close()
