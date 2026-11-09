from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem

from common.commands import (
    Completion,
    apply_completion,
    command_options,
    find_completion,
    highlight_spans,
    mention_options,
)
from gui_common.theme import COLORS, icon

# A badge is a translucent tint with a thin edge, painted over the text so the letters stay readable.
BADGES = {
    "mention": QColor(250, 204, 21),  # yellow: @bot, or the @name after /enviar-historico
    "command": QColor(91, 124, 250),  # the accent blue: the /command itself
}
PADDING = 1.5  # how far a badge extends past its text
MENU_ROWS = 6  # rows the suggestion menu shows before it scrolls
ROW_HEIGHT = 32


class ChatInput(QLineEdit):
    """The message box.

    - Text that will do something special is marked while it is typed: an `@bot` that asks the bot, and
      `/enviar-historico @nome` (the command and the name each get a badge).
    - Typing `/` or `@` opens a menu above the box with the commands or the people; Up/Down move through it,
      Enter (or Tab, or a click) picks one and Esc closes it. With the menu closed, Enter sends as usual.
    """

    def __init__(self, bot_name: str, private: Callable[[], bool] = lambda: False) -> None:
        super().__init__()
        self.bot_name = bot_name
        self._private = private  # in a private conversation a message never reaches the bot
        self.badges_enabled = True  # tests turn the painting off to measure where the plain text sits
        self._users: list[tuple[str, str]] = []
        self._me = ""
        self._menu: QListWidget | None = None
        self._completion: Completion | None = None
        self.textChanged.connect(self._refresh_menu)
        self.cursorPositionChanged.connect(self._refresh_menu)

    # ---- the people the menu can offer ------------------------------------------------------------

    def set_users(self, users: list[tuple[str, str]], me: str) -> None:
        self._users, self._me = list(users), me
        self._refresh_menu()

    # ---- the suggestion menu ----------------------------------------------------------------------

    @property
    def menu_visible(self) -> bool:
        return self._menu is not None and self._menu.isVisible()

    def menu_entries(self) -> list[str]:
        """What the open menu lists, as text (empty when it is closed)."""
        if not self.menu_visible:
            return []
        return [self._menu.item(i).text() for i in range(self._menu.count())]

    def _ensure_menu(self) -> QListWidget:
        if self._menu is None:
            # A child of the window (not a pop-up window of its own), so the box keeps the keyboard focus.
            menu = QListWidget(self.window())
            menu.setObjectName("suggestions")
            menu.setFocusPolicy(Qt.NoFocus)
            menu.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            menu.setVerticalScrollMode(QListWidget.ScrollPerPixel)
            menu.setStyleSheet(
                f"QListWidget#suggestions {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']};"
                f" border-radius: 10px; padding: 4px; outline: 0; }}"
                f"QListWidget#suggestions::item {{ padding: 4px 10px; border-radius: 6px; margin: 0; }}"
                f"QListWidget#suggestions::item:selected {{ background: {COLORS['surface_alt']}; color: {COLORS['text']};"
                f" border: 1px solid {COLORS['accent']}; }}"
            )
            menu.itemClicked.connect(lambda item: self._accept(item))
            menu.hide()
            self._menu = menu
        return self._menu

    def _options(self, completion: Completion) -> list[tuple[str, str, str]]:
        """(text shown, what to insert, icon name or "") for each suggestion."""
        if completion.kind == "command":
            return [(f"{c.name}   {c.hint}", c.name, "") for c in command_options(completion.query)]
        shown = []
        for name, role in mention_options(completion.query, self._users):
            label = f"{name} (você)" if name == self._me else name
            shown.append((label, name, "bot" if role == "bot" else "human"))
        return shown

    def _refresh_menu(self, *_: object) -> None:
        shown = self.isVisible() and self.isEnabled()
        completion = find_completion(self.text(), self.cursorPosition()) if shown else None
        options = self._options(completion) if completion else []
        if not options:
            self._close_menu()
            return
        menu = self._ensure_menu()
        self._completion = completion
        previous = menu.currentItem().data(Qt.UserRole) if menu.currentItem() else None
        menu.clear()
        for label, insert, icon_name in options:
            item = QListWidgetItem(label)
            if icon_name:
                item.setIcon(icon(icon_name))
            item.setData(Qt.UserRole, insert)
            menu.addItem(item)
        chosen = next((i for i in range(menu.count()) if menu.item(i).data(Qt.UserRole) == previous), 0)
        menu.setCurrentRow(chosen)
        self._place_menu()
        menu.show()
        menu.raise_()

    def _place_menu(self) -> None:
        menu = self._menu
        rows = min(menu.count(), MENU_ROWS)
        row_height = max(menu.sizeHintForRow(0), ROW_HEIGHT)  # the theme gives list items their own padding
        width = min(max(self.width(), 320), 520)
        height = rows * row_height + 2 * menu.frameWidth() + 10
        menu.setFixedSize(width, height)
        menu.move(self.mapTo(self.window(), QPoint(0, -height - 6)))

    def _close_menu(self) -> None:
        self._completion = None
        if self._menu is not None:
            self._menu.hide()

    def _move(self, step: int) -> None:
        menu = self._menu
        menu.setCurrentRow((menu.currentRow() + step) % menu.count())

    def _accept(self, item: QListWidgetItem | None = None) -> None:
        item = item or self._menu.currentItem()
        completion = self._completion
        if item is None or completion is None:
            return
        text, cursor = apply_completion(self.text(), completion, item.data(Qt.UserRole))
        self._close_menu()
        self.setText(text)
        self.setCursorPosition(cursor)  # may open the next menu (the people, after a command)
        self.setFocus()

    def keyPressEvent(self, event) -> None:
        if self.menu_visible:
            key = event.key()
            if key in (Qt.Key_Down, Qt.Key_Up):
                self._move(1 if key == Qt.Key_Down else -1)
                return
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                self._accept()  # picks the suggestion instead of sending the message
                return
            if key == Qt.Key_Escape:
                self._close_menu()
                return
        super().keyPressEvent(event)

    def focusNextPrevChild(self, next: bool) -> bool:
        return False if self.menu_visible else super().focusNextPrevChild(next)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._close_menu()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.menu_visible:
            self._place_menu()

    # ---- the badges -------------------------------------------------------------------------------

    def badge_rects(self) -> list[tuple[QRectF, str]]:
        """Where each badge is drawn, in widget coordinates (empty when the text has nothing special)."""
        text = self.text()
        spans = highlight_spans(text, self.bot_name, self._private())
        if not spans:
            return []
        metrics = self.fontMetrics()
        # The cursor tells where the text really starts, whatever the margins or the scrolling. `cursorRect()` is a
        # 10 px wide box centred on the cursor, so the cursor itself is at its centre, not at its left edge.
        cursor = self.cursorRect()
        origin = cursor.x() + cursor.width() / 2 - metrics.horizontalAdvance(text[: self.cursorPosition()])
        area = self.contentsRect()
        height = metrics.height() + 2 * PADDING
        top = area.center().y() - height / 2 + 1
        rects = []
        for start, end, kind in spans:
            left = origin + metrics.horizontalAdvance(text[:start]) - PADDING
            right = origin + metrics.horizontalAdvance(text[:end]) + PADDING
            rect = QRectF(left, top, right - left, height).intersected(QRectF(area))
            if rect.width() > 1:
                rects.append((rect, kind))
        return rects

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        rects = self.badge_rects() if self.badges_enabled else []
        if not rects:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for rect, kind in rects:
            colour = BADGES[kind]
            fill, edge = QColor(colour), QColor(colour)
            fill.setAlpha(80)
            edge.setAlpha(230)
            painter.setBrush(fill)
            painter.setPen(QPen(edge, 1))
            painter.drawRoundedRect(rect, 6, 6)
        painter.end()
