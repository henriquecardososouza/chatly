"""Make text selectable and copyable: labels (mouse selection) and item views (Ctrl+C, context menu)."""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QPoint, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QAbstractItemView, QApplication, QLabel, QMenu

# Models can answer this role with the full text of a cell (a table shows only a shortened preview).
COPY_ROLE = Qt.UserRole + 10


def selectable(*labels: QLabel) -> None:
    for label in labels:
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setCursor(Qt.IBeamCursor)


def cell_text(index: QModelIndex) -> str:
    full = index.data(COPY_ROLE)
    return str(full if full is not None else index.data(Qt.DisplayRole) or "")


def selection_text(view: QAbstractItemView) -> str:
    """The selected cells as tab-separated text, one line per row (pastes cleanly into a spreadsheet)."""
    lines: list[str] = []
    current_row: int | None = None
    cells: list[str] = []
    for index in sorted(view.selectedIndexes(), key=lambda i: (i.row(), i.column())):
        if index.row() != current_row:
            if cells:
                lines.append("\t".join(cells))
            current_row, cells = index.row(), []
        cells.append(cell_text(index))
    if cells:
        lines.append("\t".join(cells))
    return "\n".join(lines)


def row_text(view: QAbstractItemView, row: int) -> str:
    model = view.model()
    return "\t".join(cell_text(model.index(row, column)) for column in range(model.columnCount()))


def copy_selection(view: QAbstractItemView) -> None:
    text = selection_text(view)
    if text:
        QApplication.clipboard().setText(text)


def install_copy(view: QAbstractItemView) -> None:
    """Ctrl+C and a right-click menu that copy the selection (the full text, not the table preview)."""
    shortcut = QShortcut(QKeySequence.Copy, view)
    shortcut.setContext(Qt.WidgetShortcut)
    shortcut.activated.connect(lambda: copy_selection(view))
    view.setContextMenuPolicy(Qt.CustomContextMenu)
    view.customContextMenuRequested.connect(lambda pos: _context_menu(view, pos))


def _context_menu(view: QAbstractItemView, pos: QPoint) -> None:
    index = view.indexAt(pos)
    if index.isValid() and index not in view.selectedIndexes():
        view.setCurrentIndex(index)
    menu = QMenu(view)
    copy = menu.addAction("Copiar")
    copy.setEnabled(bool(view.selectedIndexes()))
    copy_row = menu.addAction("Copiar linha inteira")
    copy_row.setEnabled(index.isValid())
    select_all = menu.addAction("Selecionar tudo")
    select_all.setEnabled(view.model() is not None and view.model().rowCount() > 0)
    chosen = menu.exec(view.viewport().mapToGlobal(pos))
    if chosen is copy:
        copy_selection(view)
    elif chosen is copy_row:
        QApplication.clipboard().setText(row_text(view, index.row()))
    elif chosen is select_all:
        view.selectAll()
