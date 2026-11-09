from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QBrush,
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetrics,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextTableFormat,
)
from PySide6.QtWidgets import QApplication, QListView, QMenu, QStyledItemDelegate, QStyleOptionViewItem

from common.files import format_size
from gui_common.theme import COLORS, color, icon

MessageRole = Qt.UserRole + 1

OWN, OTHER, BOT, SYSTEM, ERROR, THINKING = "own", "other", "bot", "system", "error", "thinking"
REPLIABLE = (OWN, OTHER, BOT)


@dataclass
class FileChip:
    name: str
    size: int
    path: str | None = None  # where the file was saved; None while unavailable


@dataclass
class ChatMessage:
    kind: str
    text: str
    sender: str = ""
    ts: float = 0.0
    private_to: str | None = None
    question: str | None = None  # the question a bot answer belongs to
    req_id: str | None = None
    id: str | None = None  # server message id, needed to reply to it
    quote: tuple[str, str] | None = None  # (sender, text) of the message this one replies to
    files: list[FileChip] = field(default_factory=list)
    placed: bool = False  # `ts` is the server's clock: the model keeps such messages in time order

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = time.time()

    @property
    def quote_text(self) -> str | None:
        if self.question:
            return self.question
        return f"{self.quote[0]}: {self.quote[1]}" if self.quote else None

    @property
    def repliable(self) -> bool:
        return self.kind in REPLIABLE and self.id is not None


class MessageModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[ChatMessage] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == MessageRole:
            return self._items[index.row()]
        if role == Qt.DisplayRole:
            return self._items[index.row()].text
        return None

    def append(self, msg: ChatMessage) -> None:
        self.insert(len(self._items), msg)

    def insert(self, row: int, msg: ChatMessage) -> int:
        self.beginInsertRows(QModelIndex(), row, row)
        self._items.insert(row, msg)
        self.endInsertRows()
        return row

    def place(self, msg: ChatMessage) -> int:
        """Add a message stamped by the server, where its time says it belongs; returns its row.

        What arrives live is the newest and goes last, as before. What the server replays (the history someone sent
        us, or what we received before) is older and lands among the older messages, as if we had been there. Local
        lines (errors, "Reconectado") carry our own clock and never take part in the ordering.
        """
        msg.placed = True
        newest = None
        for row in range(len(self._items) - 1, -1, -1):
            if self._items[row].placed:
                newest = row
                break
        if newest is None or self._items[newest].ts <= msg.ts:
            return self.insert(len(self._items), msg)
        target = None
        for row in range(newest, -1, -1):
            item = self._items[row]
            if item.placed:
                if item.ts <= msg.ts:
                    return self.insert(row + 1, msg)
                target = row  # the oldest placed message so far is still newer than this one
        return self.insert(target, msg)

    def find(self, message_id: str) -> ChatMessage | None:
        return next((m for m in self._items if m.id == message_id), None)

    def resolve_thinking(self, req_id: str, replacement: ChatMessage) -> None:
        for row, item in enumerate(self._items):
            if item.kind == THINKING and item.req_id == req_id:
                self._items[row] = replacement
                index = self.index(row)
                self.dataChanged.emit(index, index)
                return
        self.append(replacement)

    def has_thinking(self) -> bool:
        return any(item.kind == THINKING for item in self._items)

    def refresh_thinking(self) -> None:
        for row, item in enumerate(self._items):
            if item.kind == THINKING:
                index = self.index(row)
                self.dataChanged.emit(index, index)


class ChatView(QListView):
    """The message list. Bubbles are painted, so text selection (drag, double-click, Ctrl+C) is implemented here.

    A position is (row, character offset inside that bubble's text document). The selection runs from
    `_anchor` to `_focus` and may span several bubbles.
    """

    reply_requested = Signal(object)  # ChatMessage
    file_clicked = Signal(str)  # path

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("chat")
        self.setSelectionMode(QListView.NoSelection)
        self.setFocusPolicy(Qt.ClickFocus)  # so Ctrl+C works after selecting
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setResizeMode(QListView.Adjust)
        self.setUniformItemSizes(False)
        self.setSpacing(0)
        self.setMouseTracking(True)  # for the hand/I-beam cursors
        self._anchor: tuple[int, int] | None = None
        self._focus: tuple[int, int] | None = None
        self._dragging = False

    def setModel(self, model) -> None:
        super().setModel(model)
        model.dataChanged.connect(self._on_data_changed)

    def setItemDelegate(self, delegate) -> None:
        super().setItemDelegate(delegate)
        if isinstance(delegate, BubbleDelegate):
            delegate.selection_provider = self.selection_range

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Bubble heights depend on the viewport width, so every row must be re-measured.
        self.scheduleDelayedItemsLayout()

    def at_bottom(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum() - 40

    # ---- selection -------------------------------------------------------------------------

    def _ordered(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._anchor is None or self._focus is None or self._anchor == self._focus:
            return None
        first, last = sorted([self._anchor, self._focus])
        return first, last

    def selection_range(self, row: int, doc: QTextDocument) -> tuple[int, int] | None:
        """The selected character range inside one bubble (used by the delegate to paint the highlight)."""
        ordered = self._ordered()
        if ordered is None:
            return None
        (first_row, first_pos), (last_row, last_pos) = ordered
        if not first_row <= row <= last_row:
            return None
        start = first_pos if row == first_row else 0
        end = last_pos if row == last_row else doc.characterCount() - 1
        return (start, end) if start < end else None

    def has_selection(self) -> bool:
        return self._ordered() is not None

    def clear_selection(self) -> None:
        if self._anchor is not None or self._focus is not None:
            self._anchor = self._focus = None
            self.viewport().update()

    def _message_at(self, row: int) -> ChatMessage:
        return self.model().data(self.model().index(row), MessageRole)

    def _body_doc(self, row: int) -> QTextDocument:
        delegate = self.itemDelegate()
        return delegate.layout_for(self._message_at(row), self.font(), self.viewport().width()).body_doc

    def select_all(self) -> None:
        rows = self.model().rowCount()
        if rows:
            self._anchor = (0, 0)
            self._focus = (rows - 1, self._body_doc(rows - 1).characterCount() - 1)
            self.viewport().update()

    def selected_text(self) -> str:
        ordered = self._ordered()
        if ordered is None:
            return ""
        parts: list[tuple[str, str]] = []
        for row in range(ordered[0][0], ordered[1][0] + 1):
            doc = self._body_doc(row)
            span = self.selection_range(row, doc)
            if span is None:
                continue
            cursor = QTextCursor(doc)
            cursor.setPosition(span[0])
            cursor.setPosition(span[1], QTextCursor.KeepAnchor)
            text = cursor.selectedText().replace(" ", "\n").replace(" ", "\n")
            parts.append((self._message_at(row).sender, text))
        if len(parts) == 1:
            return parts[0][1]
        return "\n".join(f"{sender}: {text}" if sender else text for sender, text in parts)

    def copy_selection(self) -> None:
        text = self.selected_text()
        if text:
            QApplication.clipboard().setText(text)

    def _hit(self, pos: QPoint, dragging: bool = False) -> tuple[int, int] | None:
        """The text position under `pos`. While dragging, positions outside the bubbles clamp to the nearest edge."""
        model = self.model()
        index = self.indexAt(pos)
        if not index.isValid():
            if not dragging or model.rowCount() == 0:
                return None
            row = 0 if pos.y() < self.viewport().height() / 2 else model.rowCount() - 1
            return (row, 0) if row == 0 else (row, self._body_doc(row).characterCount() - 1)
        rect = self.visualRect(index)
        offset = self.itemDelegate().text_pos_at(
            index.data(MessageRole), self.font(), rect.width(), pos - rect.topLeft(), clamp=dragging
        )
        return (index.row(), offset) if offset is not None else None

    def _autoscroll(self, pos: QPoint) -> None:
        bar, height = self.verticalScrollBar(), self.viewport().height()
        if pos.y() < 0:
            bar.setValue(bar.value() + pos.y() // 2 - 4)
        elif pos.y() > height:
            bar.setValue(bar.value() + (pos.y() - height) // 2 + 4)

    def _on_data_changed(self, top: QModelIndex, bottom: QModelIndex, *_: object) -> None:
        ordered = self._ordered()
        if ordered and not (bottom.row() < ordered[0][0] or top.row() > ordered[1][0]):
            self.clear_selection()  # a selected bubble changed under us (e.g. "Pensando…" became the answer)

    # ---- mouse and keyboard ----------------------------------------------------------------

    def _chip_at(self, pos: QPoint) -> FileChip | None:
        index = self.indexAt(pos)
        delegate = self.itemDelegate()
        if not index.isValid() or not isinstance(delegate, BubbleDelegate):
            return None
        rect = self.visualRect(index)
        return delegate.chip_at(index.data(MessageRole), self.font(), rect.width(), pos - rect.topLeft())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            hit = None if self._chip_at(pos) else self._hit(pos)
            self._anchor = self._focus = hit
            self._dragging = hit is not None
            self.viewport().update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if self._dragging and event.buttons() & Qt.LeftButton:
            hit = self._hit(pos, dragging=True)
            if hit is not None:
                self._focus = hit
            self._autoscroll(pos)
            self.viewport().update()
        else:
            chip = self._chip_at(pos)
            if chip and chip.path:
                cursor = Qt.PointingHandCursor
            else:
                cursor = Qt.IBeamCursor if self._hit(pos) is not None else Qt.ArrowCursor
            self.viewport().setCursor(cursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._dragging = False
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if self._anchor == self._focus:  # a plain click, not a drag
                self.clear_selection()
                chip = self._chip_at(pos)
                if chip and chip.path:
                    self.file_clicked.emit(chip.path)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        hit = self._hit(event.position().toPoint()) if event.button() == Qt.LeftButton else None
        if hit is None:
            super().mouseDoubleClickEvent(event)
            return
        row, offset = hit
        cursor = QTextCursor(self._body_doc(row))
        cursor.setPosition(offset)
        cursor.select(QTextCursor.WordUnderCursor)
        self._anchor, self._focus = (row, cursor.selectionStart()), (row, cursor.selectionEnd())
        self.viewport().update()

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.Copy):
            self.copy_selection()
        elif event.matches(QKeySequence.SelectAll):
            self.select_all()
        elif event.key() == Qt.Key_Escape:
            self.clear_selection()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        index = self.indexAt(event.pos())
        if not index.isValid():
            return
        msg: ChatMessage = index.data(MessageRole)
        menu = QMenu(self)
        reply = menu.addAction("Responder")
        reply.setEnabled(msg.repliable)
        copy_selection = menu.addAction("Copiar seleção")
        copy_selection.setEnabled(self.has_selection())
        copy = menu.addAction("Copiar mensagem inteira")
        copy.setEnabled(bool(msg.text))
        chosen = menu.exec(event.globalPos())
        if chosen is reply:
            self.reply_requested.emit(msg)
        elif chosen is copy_selection:
            self.copy_selection()
        elif chosen is copy:
            QApplication.clipboard().setText(msg.text)


@dataclass
class _Layout:
    bubble: QRectF
    height: int
    header: str
    header_pos: QPointF | None
    quote_doc: QTextDocument | None
    quote_pos: QPointF | None
    body_doc: QTextDocument
    body_pos: QPointF
    chips: list[tuple[QRectF, FileChip]]
    stamp: str
    stamp_pos: QPointF


PAD_X, PAD_Y, GAP, MARGIN, RADIUS = 14, 9, 4, 14, 14
CHIP_H, CHIP_GAP = 28, 6
HEADING_SCALE = {1: 1.35, 2: 1.2, 3: 1.1}
CODE_FONTS = ["Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "Courier New", "monospace"]
CACHE_LIMIT = 400


class BubbleDelegate(QStyledItemDelegate):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.frame = 0
        # Asked for the selected character range of a bubble: (row, its text document) -> (start, end) or None.
        self.selection_provider: Callable[[int, QTextDocument], tuple[int, int] | None] | None = None
        # Laying out a bubble (especially parsing Markdown) is far too slow to repeat on every repaint.
        self._cache: dict[int, tuple[ChatMessage, int, int, _Layout]] = {}

    def _fonts(self, base: QFont) -> tuple[QFont, QFont, QFont]:
        small = QFont(base)
        small.setPointSizeF(base.pointSizeF() * 0.82)
        bold = QFont(small)
        bold.setBold(True)
        italic = QFont(small)
        italic.setItalic(True)
        return small, bold, italic

    @staticmethod
    def _doc(text: str, font: QFont, width: float, markdown: bool = False) -> QTextDocument:
        doc = QTextDocument()
        doc.setDocumentMargin(0)
        doc.setDefaultFont(font)
        if markdown:
            doc.setMarkdown(text)
            BubbleDelegate._style_markdown(doc)
        else:
            doc.setPlainText(text)
        doc.setTextWidth(width)
        return doc

    @staticmethod
    def _style_markdown(doc: QTextDocument) -> None:
        """Make Qt's Markdown fit a chat bubble: smaller headings, a shaded code block, readable tables."""
        base_size = doc.defaultFont().pointSizeF()
        code_font = QTextCharFormat()
        code_font.setFontFamilies(CODE_FONTS)
        code_font.setFontFixedPitch(True)
        code_font.setFontPointSize(base_size * 0.95)
        cursor = QTextCursor(doc)
        block = doc.begin()
        while block.isValid():
            fmt = block.blockFormat()
            level = fmt.headingLevel()
            cursor.setPosition(block.position())
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            if level:
                char = QTextCharFormat()
                char.setFontPointSize(base_size * HEADING_SCALE.get(level, 1.05))
                char.setFontWeight(QFont.Bold)
                cursor.mergeCharFormat(char)
            elif fmt.hasProperty(QTextBlockFormat.BlockCodeFence) or fmt.nonBreakableLines():
                shaded = QTextBlockFormat(fmt)
                shaded.setBackground(QColor(COLORS["bg"]))
                shaded.setLeftMargin(8)
                shaded.setRightMargin(8)
                shaded.setNonBreakableLines(False)  # long lines wrap instead of running out of the bubble
                cursor.mergeBlockFormat(shaded)
                cursor.mergeCharFormat(code_font)
            else:  # inline `code` inside a paragraph
                fragment = block.begin()
                while not fragment.atEnd():
                    piece = fragment.fragment()
                    if piece.charFormat().fontFixedPitch():
                        cursor.setPosition(piece.position())
                        cursor.setPosition(piece.position() + piece.length(), QTextCursor.KeepAnchor)
                        cursor.mergeCharFormat(code_font)
                    fragment += 1
            block = block.next()
        BubbleDelegate._style_tables(doc)

    @staticmethod
    def _style_tables(doc: QTextDocument) -> None:
        for frame in doc.rootFrame().childFrames():
            if not hasattr(frame, "cellAt"):
                continue
            fmt = QTextTableFormat(frame.format())
            fmt.setBorder(1)
            fmt.setBorderBrush(QBrush(QColor(COLORS["border"])))
            fmt.setBorderCollapse(True)
            fmt.setCellPadding(6)
            frame.setFormat(fmt)

    def layout_for(self, msg: ChatMessage, font: QFont, view_width: int) -> _Layout:
        frame = self.frame % 3 if msg.kind == THINKING else 0
        cached = self._cache.get(id(msg))
        if cached and cached[0] is msg and cached[1] == view_width and cached[2] == frame:
            return cached[3]
        layout = self._layout(font, msg, view_width)
        if len(self._cache) > CACHE_LIMIT:
            self._cache.clear()
        self._cache[id(msg)] = (msg, view_width, frame, layout)
        return layout

    def _layout(self, font: QFont, msg: ChatMessage, view_width: int) -> _Layout:
        small, bold, italic = self._fonts(font)
        # An error that answers a question reads like a bot reply (left, with the quote), not a banner.
        centered = msg.kind in (SYSTEM, ERROR) and not msg.question
        max_bubble = max(200.0, view_width * (0.82 if centered else 0.68))
        inner = max_bubble - 2 * PAD_X

        text = msg.text
        if msg.kind == THINKING:
            text = "Pensando" + "." * (1 + self.frame % 3)
        body_font = small if centered else font
        has_body = bool(text.strip()) or msg.kind == THINKING
        body = self._doc(text, body_font, inner, markdown=msg.kind == BOT)
        content_w = math.ceil(body.idealWidth())
        if msg.kind == THINKING:
            # Reserve the widest frame so the bubble does not jitter while the dots animate.
            content_w = max(content_w, QFontMetrics(font).horizontalAdvance("Pensando..."))

        small_fm, bold_fm = QFontMetrics(small), QFontMetrics(bold)
        header = ""
        if msg.kind in (OTHER, BOT, THINKING):
            header = msg.sender or "bot"
        elif msg.kind == ERROR and msg.question:
            header = "Erro ao consultar o bot"
        if msg.private_to:
            tag = "privada" if msg.kind != OWN else f"privada para {msg.private_to}"
            header = f"{header} · {tag}" if header else tag
        header_h = bold_fm.height() if header else 0
        if header:
            content_w = max(content_w, bold_fm.horizontalAdvance(header))

        quote_doc = None
        quote_h = 0
        quote = msg.quote_text
        if quote:
            q = quote if len(quote) <= 140 else quote[:137] + "…"
            quote_doc = self._doc(f"↳ {q}", italic, inner - 10)
            quote_h = math.ceil(quote_doc.size().height())
            content_w = max(content_w, math.ceil(quote_doc.idealWidth()) + 10)

        chip_widths = [small_fm.horizontalAdvance(f"{c.name} · {format_size(c.size)}") + 46 for c in msg.files]
        if chip_widths:
            content_w = max(content_w, min(int(inner), max(chip_widths)))
        chips_h = len(msg.files) * (CHIP_H + CHIP_GAP)

        stamp = time.strftime("%H:%M", time.localtime(msg.ts))
        stamp_h = 0 if centered else small_fm.height()
        if not centered:
            content_w = max(content_w, small_fm.horizontalAdvance(stamp))

        # Lay the body out at the final width, so backgrounds (code blocks) end at the bubble edge.
        content_w = min(content_w, math.ceil(inner))
        body.setTextWidth(content_w)
        # A message that is only a file has no text line: do not leave an empty one above its file button.
        body_h = math.ceil(body.size().height()) if has_body else 0

        bubble_w = content_w + 2 * PAD_X
        bubble_h = (
            PAD_Y * 2
            + (header_h + GAP if header else 0)
            + (quote_h + GAP if quote_doc else 0)
            + body_h
            + (GAP + chips_h if chips_h else 0)
            + (GAP + stamp_h if stamp_h else 0)
        )

        if msg.kind == OWN:
            x = view_width - MARGIN - bubble_w
        elif centered:
            x = (view_width - bubble_w) / 2
        else:
            x = MARGIN
        bubble = QRectF(x, 4, bubble_w, bubble_h)

        y = bubble.top() + PAD_Y
        left = bubble.left() + PAD_X
        header_pos = quote_pos = None
        if header:
            header_pos = QPointF(left, y)
            y += header_h + GAP
        if quote_doc:
            quote_pos = QPointF(left + 10, y)
            y += quote_h + GAP
        body_pos = QPointF(left + ((content_w - body.idealWidth()) / 2 if centered else 0), y)
        y += body_h + GAP
        chips = []
        for chip in msg.files:
            chips.append((QRectF(left, y, content_w, CHIP_H), chip))
            y += CHIP_H + CHIP_GAP
        stamp_pos = QPointF(bubble.right() - PAD_X - small_fm.horizontalAdvance(stamp), y)
        return _Layout(
            bubble, math.ceil(bubble_h) + 8, header, header_pos, quote_doc, quote_pos, body, body_pos, chips,
            "" if centered else stamp, stamp_pos,
        )

    def text_pos_at(
        self, msg: ChatMessage, font: QFont, width: int, pos: QPoint, clamp: bool = False
    ) -> int | None:
        """The character offset in the bubble's text under `pos` (relative to the row). None if `pos` is outside the
        bubble, unless `clamp` asks for the nearest position."""
        lay = self.layout_for(msg, font, width)
        if not clamp and not lay.bubble.contains(QPointF(pos)):
            return None
        size = lay.body_doc.size()
        point = QPointF(pos) - lay.body_pos
        x = min(max(point.x(), 0.0), max(size.width() - 1, 0.0))
        y = min(max(point.y(), 0.0), max(size.height() - 1, 0.0))
        hit = lay.body_doc.documentLayout().hitTest(QPointF(x, y), Qt.FuzzyHit)
        return hit if hit >= 0 else 0

    def chip_at(self, msg: ChatMessage, font: QFont, width: int, pos: QPoint) -> FileChip | None:
        if not msg.files:
            return None
        for rect, chip in self.layout_for(msg, font, width).chips:
            if rect.contains(QPointF(pos)):
                return chip
        return None

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        msg: ChatMessage = index.data(MessageRole)
        width = option.widget.viewport().width() if option.widget else 600
        return QSize(width, self.layout_for(msg, option.font, width).height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        msg: ChatMessage = index.data(MessageRole)
        width = option.rect.width()
        lay = self.layout_for(msg, option.font, width)
        small, bold, italic = self._fonts(option.font)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.translate(option.rect.topLeft())

        fill, text_color, muted = self._palette(msg.kind)
        path = QPainterPath()
        path.addRoundedRect(lay.bubble, RADIUS, RADIUS)
        painter.fillPath(path, fill)
        if msg.kind in (BOT, THINKING):
            painter.setPen(QPen(color("accent"), 1.2))
            painter.drawPath(path)
        elif msg.kind == ERROR:
            painter.setPen(QPen(color("error"), 1))
            painter.drawPath(path)

        if lay.header_pos is not None:
            painter.setFont(bold)
            if msg.kind in (BOT, THINKING):
                painter.setPen(color("accent"))
            else:
                painter.setPen(color("error") if msg.kind == ERROR else muted)
            fm = QFontMetrics(bold)
            painter.drawText(QPointF(lay.header_pos.x(), lay.header_pos.y() + fm.ascent()), lay.header)

        if lay.quote_doc is not None and lay.quote_pos is not None:
            bar_x = lay.quote_pos.x() - 7
            painter.fillRect(
                QRectF(bar_x, lay.quote_pos.y(), 2.5, lay.quote_doc.size().height()),
                color("error") if msg.kind == ERROR else color("accent"),
            )
            self._draw_doc(painter, lay.quote_doc, lay.quote_pos, muted)

        selection = self.selection_provider(index.row(), lay.body_doc) if self.selection_provider else None
        self._draw_doc(
            painter, lay.body_doc, lay.body_pos, muted if msg.kind in (SYSTEM, THINKING) else text_color,
            selection, msg.kind,
        )
        for rect, chip in lay.chips:
            self._draw_chip(painter, rect, chip, small, msg.kind)

        if lay.stamp:
            painter.setFont(small)
            painter.setPen(muted)
            fm = QFontMetrics(small)
            painter.drawText(QPointF(lay.stamp_pos.x(), lay.stamp_pos.y() + fm.ascent()), lay.stamp)
        painter.restore()

    @staticmethod
    def _draw_chip(painter: QPainter, rect: QRectF, chip: FileChip, font: QFont, kind: str) -> None:
        painter.save()
        on_accent = kind == OWN
        fill = QColor(255, 255, 255, 38) if on_accent else QColor(COLORS["bg"])
        border = color("on_accent") if on_accent else color("accent")
        path = QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        painter.fillPath(path, fill)
        painter.setPen(QPen(border, 1))
        painter.drawPath(path)
        icon("attach").paint(painter, int(rect.left()) + 8, int(rect.top()) + 6, 16, 16)
        painter.setFont(font)
        painter.setPen(color("on_accent") if on_accent else color("text") if chip.path else color("muted"))
        label = f"{chip.name} · {format_size(chip.size)}" + ("" if chip.path or on_accent else " (indisponível)")
        text_rect = rect.adjusted(32, 0, -8, 0)
        elided = QFontMetrics(font).elidedText(label, Qt.ElideMiddle, int(text_rect.width()))
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()

    @staticmethod
    def _draw_doc(
        painter: QPainter,
        doc: QTextDocument,
        pos: QPointF,
        text_color: QColor,
        selection: tuple[int, int] | None = None,
        kind: str = OTHER,
    ) -> None:
        painter.save()
        painter.translate(pos)
        ctx = QAbstractTextDocumentLayout.PaintContext()
        ctx.palette.setColor(QPalette.Text, text_color)
        ctx.palette.setColor(QPalette.Link, color("accent_hover"))
        if selection:
            cursor = QTextCursor(doc)
            cursor.setPosition(selection[0])
            cursor.setPosition(selection[1], QTextCursor.KeepAnchor)
            marked = QTextCharFormat()
            if kind == OWN:  # the bubble is already the accent color: darken instead
                marked.setBackground(QColor(0, 0, 0, 90))
            else:
                marked.setBackground(color("accent"))
                marked.setForeground(color("on_accent"))
            highlight = QAbstractTextDocumentLayout.Selection()
            highlight.cursor = cursor
            highlight.format = marked
            ctx.selections = [highlight]
        doc.documentLayout().draw(painter, ctx)
        painter.restore()

    @staticmethod
    def _palette(kind: str) -> tuple[QColor, QColor, QColor]:
        if kind == OWN:
            on = color("on_accent")
            return color("accent"), on, QColor(on.red(), on.green(), on.blue(), 170)
        if kind == SYSTEM:
            return QColor(COLORS["surface"]), color("muted"), color("muted")
        if kind == ERROR:
            bg = QColor(COLORS["error"])
            bg.setAlpha(36)
            return bg, color("error"), color("error")
        return color("surface_alt"), color("text"), color("muted")
