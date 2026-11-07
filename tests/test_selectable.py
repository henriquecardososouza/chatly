"""Selectable and copyable text: the helper itself and its use in the server dashboard."""

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QLabel, QTableView

from common.protocol import MsgType
from gui_common.selectable import (
    COPY_ROLE,
    cell_text,
    copy_selection,
    install_copy,
    row_text,
    selectable,
    selection_text,
)
from server.core import ChatServer
from server.gui.main_window import ServerWindow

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


def small_table() -> QTableView:
    model = QStandardItemModel(3, 3)
    for row in range(3):
        for column in range(3):
            model.setItem(row, column, QStandardItem(f"r{row}c{column}"))
    view = QTableView()
    view.setModel(model)
    view.setSelectionBehavior(QAbstractItemView.SelectItems)
    view.setSelectionMode(QAbstractItemView.ExtendedSelection)
    install_copy(view)
    return view


def select(view, top, left, bottom, right):
    model = view.model()
    from PySide6.QtCore import QItemSelection

    view.selectionModel().select(
        QItemSelection(model.index(top, left), model.index(bottom, right)), QItemSelectionModel.ClearAndSelect
    )


def test_selected_cells_are_copied_as_tab_separated_lines(qapp):
    view = small_table()
    select(view, 0, 1, 1, 2)
    assert selection_text(view) == "r0c1\tr0c2\nr1c1\tr1c2"
    copy_selection(view)
    assert QApplication.clipboard().text() == "r0c1\tr0c2\nr1c1\tr1c2"


def test_a_whole_row_and_the_whole_table(qapp):
    view = small_table()
    assert row_text(view, 2) == "r2c0\tr2c1\tr2c2"
    view.selectAll()
    assert selection_text(view).count("\n") == 2 and selection_text(view).startswith("r0c0\tr0c1\tr0c2")


def test_ctrl_c_on_the_table_copies_the_selection(qapp):
    view = small_table()
    view.show()
    view.activateWindow()  # a WidgetShortcut only fires for the widget that has keyboard focus
    QTest.qWaitForWindowActive(view)
    view.setFocus()
    select(view, 1, 1, 1, 1)
    QApplication.clipboard().setText("antes")
    QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "r1c1"


def test_nothing_selected_copies_nothing(qapp):
    view = small_table()
    QApplication.clipboard().setText("intacto")
    copy_selection(view)
    assert QApplication.clipboard().text() == "intacto"


def test_models_can_provide_the_full_text_of_a_shortened_cell(qapp):
    model = QStandardItemModel(1, 1)
    item = QStandardItem("curto…")
    item.setData("texto completo e longo", COPY_ROLE)
    model.setItem(0, 0, item)
    assert cell_text(model.index(0, 0)) == "texto completo e longo"


def test_selectable_labels_accept_mouse_selection(qapp):
    label = QLabel("texto")
    assert not label.textInteractionFlags() & Qt.TextSelectableByMouse
    selectable(label)
    assert label.textInteractionFlags() & Qt.TextSelectableByMouse


# ---- the server dashboard -----------------------------------------------------------------


@pytest.fixture
def window(qapp):
    win = ServerWindow(lambda bridge: ChatServer(host="127.0.0.1", port=0, observer=bridge), "127.0.0.1:0", False)
    win.show()
    win.start_server()
    yield win
    win.close()


def join(window, name, role="human"):
    peer = Peer(window.server, name, role)
    wait_for(lambda: peer.got(MsgType.WELCOME))
    return peer


def test_every_table_uses_cell_selection_and_every_label_is_selectable(qapp, window):
    for view in (window.participants_view, window.messages_view, window.events_view):
        assert view.selectionBehavior() == QAbstractItemView.SelectItems
        assert view.selectionMode() == QAbstractItemView.ExtendedSelection
    for label in (window.status_text, window.clients_label, window.messages_label, window.pending_label):
        assert label.textInteractionFlags() & Qt.TextSelectableByMouse
    titles = [w for w in window.findChildren(QLabel) if w.objectName() == "title"]
    assert titles and all(t.textInteractionFlags() & Qt.TextSelectableByMouse for t in titles)


def test_copying_a_message_row_gives_the_full_text_not_the_one_line_preview(qapp, window):
    alice = join(window, "alice")
    long_text = "palavra " * 60
    alice.say(long_text)
    pump(qapp, lambda: any(
        window.messages.row_at(i).msg.content == long_text for i in range(window.messages.rowCount())
    ))
    window.messages_view.selectAll()
    copy_selection(window.messages_view)
    copied = QApplication.clipboard().text()
    assert long_text in copied  # the cell itself only shows 140 characters ending in "…"
    assert "…" not in copied
    line = next(line for line in copied.splitlines() if long_text in line)
    assert line.split("\t")[1:5] == ["MSG", "alice", "todos", ""]


def test_events_can_be_copied_whole(qapp, window):
    join(window, "alice")
    pump(qapp, lambda: any("alice identificou-se" in window.events.row_at(i).text for i in range(window.events.rowCount())))
    window.events_view.selectAll()
    copy_selection(window.events_view)
    assert "alice identificou-se como humano" in QApplication.clipboard().text()


def test_the_kick_button_needs_a_selection_within_one_participant(qapp, window):
    join(window, "alice")
    join(window, "bob")
    pump(qapp, lambda: window.participants.rowCount() == 2)
    assert not window.kick_button.isEnabled()

    select(window.participants_view, 0, 1, 0, 3)  # several cells, one participant
    assert window.kick_button.isEnabled()
    first = window.participants.row_at(0).name
    assert window._selected_name() == first

    select(window.participants_view, 0, 0, 1, 0)  # two participants
    assert not window.kick_button.isEnabled() and window._selected_name() is None

    window.participants_view.clearSelection()
    assert not window.kick_button.isEnabled()
