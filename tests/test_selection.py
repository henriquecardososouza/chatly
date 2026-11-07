"""Selecting and copying text from the painted chat bubbles."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QFontMetrics, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from client.connection import ChatConnection
from client.gui.chat_window import ChatWindow
from client.gui.widgets import MessageRole
from common import protocol
from common.protocol import MsgType
from gui_common.theme import apply_theme


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


@pytest.fixture
def window(qapp):
    win = ChatWindow(ChatConnection("127.0.0.1", 1, "alice"))  # never started: messages are fed in by hand
    win.resize(900, 640)
    win.show()
    win._on_state("connected")
    qapp.processEvents()
    yield win
    win.close()


def feed(window, sender, text, kind=MsgType.MSG, **fields):
    window.handle_message(protocol.make(kind, sender, text, id=f"id-{window.model.rowCount()}", **fields))
    QApplication.processEvents()


def point(window, row, dx=0.0, dy=2.0):
    """A viewport coordinate inside the text of bubble `row` (dx/dy relative to where its text starts)."""
    view = window.view
    index = window.model.index(row)
    rect = view.visualRect(index)
    lay = window.delegate.layout_for(index.data(MessageRole), view.font(), view.viewport().width())
    return QPoint(int(rect.left() + lay.body_pos.x() + dx), int(rect.top() + lay.body_pos.y() + dy))


def mouse(window, kind, where, buttons=Qt.LeftButton, button=Qt.LeftButton):
    p = QPointF(where)
    event = QMouseEvent(kind, p, window.view.viewport().mapToGlobal(p), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(window.view.viewport(), event)


def drag(window, start, end):
    mouse(window, QEvent.MouseButtonPress, start)
    mouse(window, QEvent.MouseMove, end)
    mouse(window, QEvent.MouseButtonRelease, end, buttons=Qt.NoButton)


def last_row(window):
    return window.model.rowCount() - 1


def test_dragging_across_a_bubble_selects_its_text(window):
    feed(window, "bob", "olá mundo")
    row = last_row(window)
    drag(window, point(window, row, dx=-6), point(window, row, dx=400))
    assert window.view.selected_text() == "olá mundo"


def test_a_partial_drag_selects_only_part_of_the_text(window):
    feed(window, "bob", "olá mundo cruel")
    row = last_row(window)
    advance = QFontMetrics(window.view.font()).horizontalAdvance("olá mundo")
    drag(window, point(window, row, dx=0), point(window, row, dx=advance))
    selected = window.view.selected_text()
    assert selected.startswith("olá") and "cruel" not in selected and len(selected) < len("olá mundo cruel")


def test_dragging_backwards_works_too(window):
    feed(window, "bob", "texto para selecionar")
    row = last_row(window)
    end_of_text = QFontMetrics(window.view.font()).horizontalAdvance("texto para selecionar")
    drag(window, point(window, row, dx=end_of_text - 2), point(window, row, dx=-6))
    assert window.view.selected_text() == "texto para selecionar"


def test_a_press_outside_any_bubble_does_not_start_a_selection(window):
    feed(window, "bob", "curto")
    row = last_row(window)
    far_right = point(window, row, dx=500)  # the viewport is wide; the bubble is not
    drag(window, far_right, point(window, row, dx=-6))
    assert not window.view.has_selection()


def test_double_click_selects_a_word(window):
    feed(window, "bob", "olá mundo cruel")
    row = last_row(window)
    advance = QFontMetrics(window.view.font()).horizontalAdvance("olá mu")
    where = point(window, row, dx=advance)
    mouse(window, QEvent.MouseButtonPress, where)
    mouse(window, QEvent.MouseButtonRelease, where, buttons=Qt.NoButton)
    mouse(window, QEvent.MouseButtonDblClick, where)
    mouse(window, QEvent.MouseButtonRelease, where, buttons=Qt.NoButton)
    assert window.view.selected_text() == "mundo"


def test_a_selection_can_span_several_bubbles_and_names_the_speakers(window):
    feed(window, "bob", "primeira mensagem")
    feed(window, "alice", "segunda mensagem")
    feed(window, "bob", "terceira mensagem")
    first = last_row(window) - 2
    drag(window, point(window, first, dx=-6), point(window, last_row(window), dx=400))
    assert window.view.selected_text() == "bob: primeira mensagem\nalice: segunda mensagem\nbob: terceira mensagem"


def test_dragging_past_the_last_bubble_selects_to_its_end(window):
    feed(window, "bob", "primeira")
    feed(window, "bob", "última mensagem")
    start = point(window, last_row(window) - 1, dx=-6)
    below = QPoint(start.x(), window.view.viewport().height() - 1)
    drag(window, start, below)
    assert window.view.selected_text().endswith("última mensagem")


def test_ctrl_c_copies_and_ctrl_a_selects_everything(window):
    feed(window, "bob", "uma")
    feed(window, "alice", "duas")
    window.view.setFocus()
    QTest.keyClick(window.view, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(window.view, Qt.Key_C, Qt.ControlModifier)
    copied = QApplication.clipboard().text()
    assert copied == "bob: uma\nalice: duas"


def test_a_plain_click_and_escape_clear_the_selection(window):
    feed(window, "bob", "selecione-me")
    row = last_row(window)
    drag(window, point(window, row, dx=-6), point(window, row, dx=400))
    assert window.view.has_selection()
    mouse(window, QEvent.MouseButtonPress, point(window, row, dx=10))
    mouse(window, QEvent.MouseButtonRelease, point(window, row, dx=10), buttons=Qt.NoButton)
    assert not window.view.has_selection()

    drag(window, point(window, row, dx=-6), point(window, row, dx=400))
    QTest.keyClick(window.view, Qt.Key_Escape)
    assert not window.view.has_selection()


def test_markdown_bubbles_copy_the_rendered_text_not_the_markup(window):
    window.handle_message(
        protocol.make(MsgType.BOT_RESP, "bot", "## Título\n\nUm **negrito** aqui", to="alice", req_id="r", id="b1")
    )
    QApplication.processEvents()
    window.view.select_all()
    text = window.view.selected_text()
    assert "Título" in text and "negrito" in text and "**" not in text and "##" not in text


def test_the_highlight_is_really_painted(window):
    feed(window, "bob", "texto bem visível")
    row = last_row(window)
    before = window.view.viewport().grab().toImage()
    drag(window, point(window, row, dx=-6), point(window, row, dx=400))
    QApplication.processEvents()
    assert window.view.viewport().grab().toImage() != before


def test_the_selection_is_dropped_when_the_selected_bubble_changes(window):
    window.handle_message(
        protocol.make(MsgType.BOT_REQ, "alice", "pergunta", to="bot", req_id="r1")
    )
    QApplication.processEvents()
    thinking_row = last_row(window)
    window.view._anchor, window.view._focus = (thinking_row, 0), (thinking_row, 3)
    assert window.view.has_selection()
    window.handle_message(protocol.make(MsgType.BOT_RESP, "bot", "resposta", to="alice", req_id="r1", id="b1"))
    assert not window.view.has_selection()


def test_other_selectable_text_in_the_window(window):
    from PySide6.QtWidgets import QLabel

    labels = [label for label in window.findChildren(QLabel) if label.text() in ("Chatly", "usuário: alice")]
    assert labels and all(label.textInteractionFlags() & Qt.TextSelectableByMouse for label in labels)
    assert window.status_text.textInteractionFlags() & Qt.TextSelectableByMouse
