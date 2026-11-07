from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor

from common.protocol import Message, MsgType
from gui_common.selectable import COPY_ROLE
from gui_common.theme import COLORS, color, icon
from server.core import ParticipantInfo

MAX_LOG_ROWS = 5000


def clock(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def tinted(name: str, alpha: int) -> QColor:
    tint = QColor(COLORS[name])
    tint.setAlpha(alpha)
    return tint


class RowsModel(QAbstractTableModel):
    """Table model over a list of row objects; subclasses describe the columns."""

    columns: tuple[str, ...] = ()

    def __init__(self, max_rows: int | None = None, parent=None) -> None:
        super().__init__(parent)
        self._rows: list = []
        self._max_rows = max_rows

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == COPY_ROLE:
            return self.copy_text(self._rows[index.row()], index.column())
        return self.cell(self._rows[index.row()], index.column(), role)

    def cell(self, row, column: int, role: int):
        raise NotImplementedError

    def copy_text(self, row, column: int) -> str | None:
        """The full text of a cell when it differs from what is displayed (None: copy what is displayed)."""
        return None

    def row_at(self, row: int):
        return self._rows[row]

    def append(self, item) -> None:
        position = len(self._rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self._rows.append(item)
        self.endInsertRows()
        if self._max_rows and len(self._rows) > self._max_rows:
            excess = len(self._rows) - self._max_rows
            self.beginRemoveRows(QModelIndex(), 0, excess - 1)
            del self._rows[:excess]
            self.endRemoveRows()

    def clear(self) -> None:
        self.beginResetModel()
        self._rows.clear()
        self.endResetModel()


@dataclass(frozen=True)
class EventRow:
    ts: float
    level: str
    text: str


LEVEL_LABELS = {"info": "INFO", "warn": "AVISO", "error": "ERRO"}
LEVEL_COLORS = {"info": "text", "warn": "warn", "error": "error"}


class EventsModel(RowsModel):
    columns = ("Hora", "Nível", "Evento")

    def __init__(self, parent=None) -> None:
        super().__init__(MAX_LOG_ROWS, parent)

    def cell(self, row: EventRow, column: int, role: int):
        if role == Qt.DisplayRole:
            return (clock(row.ts), LEVEL_LABELS.get(row.level, row.level.upper()), row.text)[column]
        if role == Qt.ForegroundRole:
            return color(LEVEL_COLORS.get(row.level, "text")) if column else color("muted")
        if role == Qt.ToolTipRole and column == 2:
            return row.text
        return None


class ParticipantsModel(RowsModel):
    columns = ("Nome", "Papel", "Endereço", "TLS", "Conectado desde", "Enviadas")

    def set_participants(self, participants: list[ParticipantInfo]) -> None:
        same_layout = [p.name for p in participants] == [p.name for p in self._rows]
        if same_layout and participants:
            self._rows = list(participants)
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(self.columns) - 1))
            return
        self.beginResetModel()
        self._rows = list(participants)
        self.endResetModel()

    def cell(self, row: ParticipantInfo, column: int, role: int):
        if role == Qt.DisplayRole:
            return (
                row.name,
                "bot" if row.role == "bot" else "humano",
                row.address,
                "Sim" if row.tls else "Não",
                clock(row.connected_at),
                str(row.messages_sent),
            )[column]
        if role == Qt.DecorationRole and column == 1:
            return icon("bot" if row.role == "bot" else "human")
        if role == Qt.ForegroundRole and column == 3:
            return color("ok") if row.tls else color("warn")
        if role == Qt.TextAlignmentRole and column in (3, 5):
            return int(Qt.AlignCenter)
        return None


@dataclass(frozen=True)
class MessageRow:
    received_at: float
    msg: Message


BOT_TYPES = (MsgType.BOT_REQ, MsgType.BOT_RESP, MsgType.BOT_ERR)


class MessagesModel(RowsModel):
    columns = ("Hora", "Tipo", "De", "Para", "req_id", "Conteúdo")

    def __init__(self, parent=None) -> None:
        super().__init__(MAX_LOG_ROWS, parent)

    def copy_text(self, row: MessageRow, column: int) -> str | None:
        return row.msg.content if column == 5 else None  # the table shows a one-line preview

    def cell(self, row: MessageRow, column: int, role: int):
        msg = row.msg
        if role == Qt.DisplayRole:
            preview = " ".join(msg.content.split())
            if len(preview) > 140:
                preview = preview[:137] + "…"
            return (
                clock(row.received_at),
                msg.type.value,
                msg.sender,
                msg.to or "todos",
                msg.req_id or "",
                preview,
            )[column]
        if role == Qt.ToolTipRole and column == 5:
            return msg.content
        if role == Qt.BackgroundRole:
            if msg.type is MsgType.BOT_ERR:
                return tinted("error", 38)
            if msg.type in BOT_TYPES:
                return tinted("accent", 44)
        if role == Qt.ForegroundRole:
            if msg.type is MsgType.BOT_ERR:
                return color("error")
            if column == 0:
                return color("muted")
            if msg.type in BOT_TYPES and column == 1:
                return color("accent_hover")
        return None


class MessageFilter(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._type: str | None = None
        self._user = ""

    def set_type(self, type_name: str | None) -> None:
        self.beginFilterChange()
        self._type = type_name
        self.endFilterChange()

    def set_user(self, text: str) -> None:
        self.beginFilterChange()
        self._user = text.strip().casefold()
        self.endFilterChange()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        msg = self.sourceModel().row_at(source_row).msg
        if self._type and msg.type.value != self._type:
            return False
        if self._user:
            return self._user in msg.sender.casefold() or self._user in (msg.to or "").casefold()
        return True
