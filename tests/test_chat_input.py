"""The message box marks `@bot` and `/enviar-historico @nome` with badges while they are typed."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from client.gui.chat_input import ChatInput
from common.commands import highlight_spans
from gui_common.theme import apply_theme


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


@pytest.fixture
def field(qapp):
    box = ChatInput("bot")
    box.resize(420, 38)
    box.show()
    qapp.processEvents()
    yield box
    box.close()


def kinds(box, text):
    box.setText(text)
    return [kind for _, kind in box.badge_rects()]


def lit_extent(box):
    """Where the text is really drawn: the first and last columns (in widget pixels) that hold light, text-coloured pixels.

    Measured on a render without badges, so the answer comes from what Qt paints and not from the widget's own arithmetic.
    """
    box.badges_enabled = False
    try:
        image = box.grab().toImage()
    finally:
        box.badges_enabled = True
    scale = image.devicePixelRatio() or 1.0
    columns = [
        x / scale
        for x in range(int(8 * scale), image.width() - int(8 * scale))  # inside the rounded border
        if any(image.pixelColor(x, y).lightness() > 150 for y in range(int(box.height() * 0.3 * scale), int(box.height() * 0.7 * scale)))
    ]
    return (min(columns), max(columns) + 1) if columns else None


def painted(box):
    return box.grab().toImage()


def tinted(image, rect, hue):
    """How many pixels inside `rect` lean towards a hue ('yellow' or 'blue'): the badge's translucent fill."""
    count = 0
    for x in range(int(rect.left()) + 3, int(rect.right()) - 3):
        for y in range(int(rect.top()) + 5, int(rect.bottom()) - 5):
            c = image.pixelColor(x, y)
            if hue == "yellow" and c.red() > c.blue() + 25 and c.green() > c.blue() + 20:
                count += 1
            if hue == "blue" and c.blue() > c.red() + 40:
                count += 1
    return count


def test_a_leading_at_bot_gets_a_badge_exactly_around_it(field):
    for text in ("@bot resuma a conversa", "@bot", "  @bot oi"):
        assert kinds(field, text) == ["mention"], text


def test_only_a_real_leading_mention_is_marked(field):
    for text in ("", "oi", "pergunte ao @bot isso", "@boty oi", "bot @bot", "@bo"):
        assert kinds(field, text) == [], text


def test_the_command_and_the_name_after_it_get_their_own_badges(field):
    assert kinds(field, "/enviar-historico @ana") == ["command", "mention"]
    assert kinds(field, "/enviar-historico") == ["command"]
    assert kinds(field, "/enviar-historico ana") == ["command"]  # no @: no name badge
    assert kinds(field, "/enviar-historico @ana @rui") == ["command", "mention"]
    assert kinds(field, "/enviar-historicos @ana") == []
    field.setText("/enviar-historico @ana")
    command, mention = field.badge_rects()
    assert command[0].right() <= mention[0].left() + 5  # side by side, the name after the command


def test_nothing_is_marked_in_a_private_conversation_except_the_command(qapp):
    private = [True]
    box = ChatInput("bot", private=lambda: private[0])
    box.resize(420, 38)
    box.show()
    box.setText("@bot oi")
    assert box.badge_rects() == []  # a private message never reaches the bot
    box.setText("/enviar-historico @ana")
    assert [kind for _, kind in box.badge_rects()] == ["command", "mention"]  # but a command is always public
    private[0] = False
    box.setText("@bot oi")
    assert [kind for _, kind in box.badge_rects()] == ["mention"]
    box.close()


def test_the_badges_follow_the_shared_rules(field):
    for text in ("@bot x", "/enviar-historico @a_b-c.d", "/enviar-historico @", "x /enviar-historico", " /enviar-historico @eu "):
        field.setText(text)
        assert [kind for _, kind in field.badge_rects()] == [kind for _, _, kind in highlight_spans(text, "bot")], text


def test_the_badge_is_painted_in_the_field(field):
    field.setText("oi")
    plain = painted(field)
    field.setText("@bot oi")
    (rect, kind), = field.badge_rects()
    image = painted(field)
    assert kind == "mention"
    assert tinted(image, rect, "yellow") > 40 and tinted(plain, rect, "yellow") == 0

    field.setText("/enviar-historico @ana")
    command, mention = field.badge_rects()
    image = painted(field)
    assert tinted(image, command[0], "blue") > 100
    assert tinted(image, mention[0], "yellow") > 40


def test_the_badge_stays_on_its_text_when_the_text_scrolls(field):
    field.setText("@bot " + "palavra " * 40)  # far wider than the box
    field.setCursorPosition(len(field.text()))
    QApplication.processEvents()
    assert field.badge_rects() == []  # scrolled out of view: nothing to draw
    QTest.keyClick(field, Qt.Key_Home)
    QApplication.processEvents()
    (rect, _), = field.badge_rects()
    assert rect.left() < 40


# ---- the suggestion menu ----------------------------------------------------------------------------

PEOPLE = [("ana", "human"), ("bob", "human"), ("bot", "bot"), ("beto", "human")]


@pytest.fixture
def typing(qapp):
    """A visible message box with some people online, inside a window like the real one."""
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    window = QWidget()
    layout = QVBoxLayout(window)
    layout.addStretch(1)
    box = ChatInput("bot")
    layout.addWidget(box)
    window.resize(500, 400)
    window.show()
    box.set_users(PEOPLE, "ana")
    sent = []
    box.returnPressed.connect(lambda: sent.append(box.text()))
    box.sent = sent
    qapp.processEvents()
    yield box
    window.close()


def type_text(box, text):
    QTest.keyClicks(box, text)


def test_typing_a_slash_opens_the_menu_with_the_commands(typing):
    assert not typing.menu_visible
    type_text(typing, "/")
    assert typing.menu_visible
    assert len(typing.menu_entries()) == 1 and typing.menu_entries()[0].startswith("/enviar-historico")
    type_text(typing, "env")
    assert typing.menu_visible
    type_text(typing, "x")  # nothing starts with "envx"
    assert not typing.menu_visible


def test_a_slash_in_the_middle_of_a_message_is_not_a_command(typing):
    type_text(typing, "veja /en")
    assert not typing.menu_visible


def test_typing_an_at_sign_lists_the_people_bot_first_and_filters_as_you_type(typing):
    type_text(typing, "@")
    assert typing.menu_entries() == ["bot", "ana (você)", "beto", "bob"]
    type_text(typing, "b")
    assert typing.menu_entries() == ["bot", "beto", "bob"]
    type_text(typing, "o")
    assert typing.menu_entries() == ["bot", "bob"]
    type_text(typing, "x")
    assert not typing.menu_visible


def test_an_at_sign_after_a_word_without_space_is_not_a_mention(typing):
    type_text(typing, "mail@b")
    assert not typing.menu_visible
    type_text(typing, " @b")
    assert typing.menu_visible


def test_the_arrow_keys_move_through_the_menu_and_wrap_around(typing):
    type_text(typing, "@")
    menu = typing._menu
    assert menu.currentRow() == 0
    QTest.keyClick(typing, Qt.Key_Down)
    assert menu.currentRow() == 1
    QTest.keyClick(typing, Qt.Key_Up)
    QTest.keyClick(typing, Qt.Key_Up)
    assert menu.currentRow() == 3  # wrapped to the last
    QTest.keyClick(typing, Qt.Key_Down)
    assert menu.currentRow() == 0


def test_enter_picks_the_highlighted_person_instead_of_sending(typing):
    type_text(typing, "oi @b")
    QTest.keyClick(typing, Qt.Key_Down)  # bot -> beto
    QTest.keyClick(typing, Qt.Key_Return)
    assert typing.text() == "oi @beto "
    assert typing.sent == []  # nothing was sent
    assert not typing.menu_visible
    QTest.keyClick(typing, Qt.Key_Return)  # with the menu closed, Enter sends
    assert typing.sent == ["oi @beto "]


def test_tab_also_picks_and_the_menu_is_gone_after_a_choice(typing):
    type_text(typing, "@an")
    QTest.keyClick(typing, Qt.Key_Tab)
    assert typing.text() == "@ana " and not typing.menu_visible


def test_picking_a_command_goes_on_to_the_list_of_people(typing):
    type_text(typing, "/")
    QTest.keyClick(typing, Qt.Key_Return)
    assert typing.text() == "/enviar-historico @"
    assert typing.menu_visible and typing.menu_entries() == ["bot", "ana (você)", "beto", "bob"]
    QTest.keyClick(typing, Qt.Key_Down)
    QTest.keyClick(typing, Qt.Key_Down)
    QTest.keyClick(typing, Qt.Key_Down)  # bob
    QTest.keyClick(typing, Qt.Key_Return)
    assert typing.text() == "/enviar-historico @bob "
    assert [kind for _, kind in typing.badge_rects()] == ["command", "mention"]  # the badges follow the choice
    assert typing.sent == []


def test_escape_closes_the_menu_and_enter_then_sends(typing):
    type_text(typing, "@b")
    QTest.keyClick(typing, Qt.Key_Escape)
    assert not typing.menu_visible
    QTest.keyClick(typing, Qt.Key_Return)
    assert typing.sent == ["@b"]


def test_clicking_a_suggestion_picks_it_and_keeps_the_focus_in_the_box(typing):
    typing.setFocus()
    type_text(typing, "@")
    menu = typing._menu
    menu.itemClicked.emit(menu.item(2))  # beto
    assert typing.text() == "@beto "


def test_the_menu_opens_above_the_box_and_never_covers_it(typing, qapp):
    type_text(typing, "@")
    menu = typing._menu
    below_menu = menu.geometry().bottom()
    box_top = typing.mapTo(typing.window(), typing.rect().topLeft()).y()
    assert below_menu < box_top and menu.geometry().height() > 0 and menu.parent() is typing.window()


def test_a_long_list_scrolls_instead_of_growing_forever(typing):
    typing.set_users([(f"user{i}", "human") for i in range(40)], "user0")
    type_text(typing, "@")
    assert len(typing.menu_entries()) == 40
    menu = typing._menu
    assert menu.height() < 40 * menu.sizeHintForRow(0)  # six rows or so, not forty
    assert menu.verticalScrollBar().maximum() > 0  # the rest is reached by scrolling


def test_the_menu_follows_the_people_online(typing):
    type_text(typing, "@")
    typing.set_users([("ana", "human")], "ana")
    assert typing.menu_entries() == ["ana (você)"]
    typing.set_users([], "ana")
    assert not typing.menu_visible


def test_a_disabled_box_shows_no_menu(typing):
    typing.setEnabled(False)
    typing.setText("@")
    assert not typing.menu_visible


def test_the_badges_sit_exactly_on_the_text_that_is_drawn(field):
    """The text is measured on a real render, so a badge shifted by the widget's own margins is caught."""
    for text in ("@bot", "/enviar-historico", "/enviar-historico @henry"):  # (no spaces at the ends: without fonts a space is drawn as a visible box)
        field.setText(text)
        field.setCursorPosition(len(text))
        QApplication.processEvents()
        first, last = lit_extent(field)
        rects = field.badge_rects()
        assert rects, text
        assert abs((rects[0][0].left() + 1.5) - first) <= 2.5, (text, rects[0][0].left(), first)  # starts where the text starts
        end_of_badges = rects[-1][0].right() - 1.5
        assert abs(end_of_badges - last) <= 2.5, (text, end_of_badges, last)  # ends where the last badged word ends


def test_the_badge_follows_the_text_when_the_cursor_is_elsewhere(field):
    field.setText("@bot resuma a conversa")
    field.setCursorPosition(0)
    left_at_start = field.badge_rects()[0][0].left()
    field.setCursorPosition(len(field.text()))
    assert abs(field.badge_rects()[0][0].left() - left_at_start) < 0.5  # it does not depend on where the cursor is
