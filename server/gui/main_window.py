from __future__ import annotations

import ssl
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableView,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from common.paths import app_dir
from common.procs import spawn, terminate_tree
from gui_common.selectable import install_copy, selectable
from gui_common.theme import COLORS, color
from server.bridge import ServerBridge
from server.core import ChatServer
from server.gui.helpers import HelperProcess
from server.gui.models import (
    EventRow,
    EventsModel,
    MessageFilter,
    MessageRow,
    MessagesModel,
    ParticipantsModel,
)

ALL_TYPES = "Todos os tipos"
ROUTED_TYPES = ("MSG", "DM", "BOT_REQ", "BOT_RESP", "BOT_ERR", "FILE")


class HintTable(QTableView):
    """A table that paints a centered hint while it has no rows."""

    def __init__(self, hint: Callable[[], str]) -> None:
        super().__init__()
        self._hint = hint

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        model = self.model()
        if model is not None and model.rowCount() == 0:
            painter = QPainter(self.viewport())
            painter.setPen(color("muted"))
            painter.drawText(self.viewport().rect(), Qt.AlignCenter, self._hint())


def make_table(model, widths: tuple[int, ...], hint: Callable[[], str]) -> QTableView:
    """`widths` sizes every column but the last, which takes the remaining space."""
    view = HintTable(hint)
    view.setModel(model)
    # Spreadsheet-style selection, so any cell, range or the whole table can be selected and copied.
    view.setSelectionBehavior(QAbstractItemView.SelectItems)
    view.setSelectionMode(QAbstractItemView.ExtendedSelection)
    install_copy(view)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    view.setAlternatingRowColors(True)
    view.setShowGrid(False)
    view.setWordWrap(False)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    view.verticalHeader().setVisible(False)
    view.verticalHeader().setDefaultSectionSize(30)
    header = view.horizontalHeader()
    header.setStretchLastSection(True)
    header.setHighlightSections(False)
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setSectionResizeMode(QHeaderView.Interactive)
    for column, width in enumerate(widths):
        header.resizeSection(column, width)
    return view


def panel(title: str, body: QWidget, *header_widgets: QWidget) -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    header_row = QWidget()
    header_row.setFixedHeight(38)  # same height everywhere so titles line up across panels
    header = QHBoxLayout(header_row)
    header.setContentsMargins(0, 0, 0, 0)
    label = QLabel(title)
    label.setObjectName("title")
    selectable(label)
    header.addWidget(label)
    header.addStretch(1)
    for widget in header_widgets:
        header.addWidget(widget)
    layout.addWidget(header_row)
    layout.addWidget(body, 1)
    return box


def follow_tail(view: QTableView, model, enabled: QCheckBox) -> None:
    model.rowsInserted.connect(
        lambda *_: enabled.isChecked() and QTimer.singleShot(0, view.scrollToBottom)
    )


@dataclass
class Helper:
    """A program started from a button of the window: the bot or the web interface."""

    label: str  # the prefix of its lines in the events panel
    process: HelperProcess
    button: QPushButton
    command: Callable[[ChatServer], list[str]] | None
    texts: dict[str, str]
    action: object = None  # the toolbar action of its button


BOT_TEXTS = {
    "start": "Iniciar bot", "stop": "Parar bot", "started": "Bot iniciado", "ended": "Bot encerrado",
    "failed_title": "Falha ao iniciar o bot", "failed": "Não foi possível iniciar o bot",
    "crashed": "O bot encerrou com erro", "crashed_title": "O bot encerrou", "crashed_box": "O bot parou com erro",
    "silent": "O bot não escreveu nada antes de encerrar.",
    "tip_start": "Inicia o bot (bot.main) em outro processo, ligado a este servidor",
    "tip_stop": "Encerra o bot que esta janela iniciou",
}
WEB_TEXTS = {
    "start": "Iniciar web", "stop": "Parar web", "started": "Interface web iniciada", "ended": "Interface web encerrada",
    "failed_title": "Falha ao iniciar a interface web", "failed": "Não foi possível iniciar a interface web",
    "crashed": "A interface web encerrou com erro", "crashed_title": "A interface web encerrou",
    "crashed_box": "A interface web parou com erro",
    "silent": "A interface web não escreveu nada antes de encerrar.",
    "tip_start": "Inicia a interface web (python -m web): cada navegador vira um cliente deste servidor",
    "tip_stop": "Encerra a interface web que esta janela iniciou",
}


class ServerWindow(QMainWindow):
    _stop_finished = Signal()

    def __init__(
        self,
        make_server: Callable[[ServerBridge], ChatServer],
        address: str,
        tls_enabled: bool,
        client_command: Callable[[ChatServer], list[str]] | None = None,
        client_cwd: Path | None = None,
        bot_command: Callable[[ChatServer], list[str]] | None = None,
        web_command: Callable[[ChatServer], list[str]] | None = None,
    ) -> None:
        super().__init__()
        self._make_server = make_server
        # How to start a client (`client.main`) connected to the running server; None hides the button.
        self._client_command = client_command
        self._client_cwd = client_cwd or app_dir()
        self._clients: list[subprocess.Popen] = []
        # The bot and the web interface are processes of their own too, started and stopped from the window.
        # A command of None hides that button.
        self.bot_helper = Helper("bot", HelperProcess(self), QPushButton(), bot_command, BOT_TEXTS)
        self.web_helper = Helper("web", HelperProcess(self), QPushButton(), web_command, WEB_TEXTS)
        self._helpers = (self.bot_helper, self.web_helper)
        self._resume: list[Helper] = []  # what was running when the server was stopped, to start again with it
        self.server: ChatServer | None = None
        self.setWindowTitle("Chatly — Servidor")
        self.resize(1360, 800)
        self.setMinimumSize(1240, 600)  # the toolbar, with its three buttons, needs about 1200 px

        self.bridge: ServerBridge | None = None
        self.participants = ParticipantsModel(parent=self)
        self.messages = MessagesModel(self)
        self.events = EventsModel(self)
        self.message_filter = MessageFilter(self)
        self.message_filter.setSourceModel(self.messages)
        self._stop_finished.connect(self._on_stopped)
        for helper in self._helpers:
            helper.process.line.connect(lambda text, h=helper: self._on_helper_line(h, text))
            helper.process.ended.connect(lambda code, stopped, h=helper: self._on_helper_ended(h, code, stopped))

        self._build_toolbar(address, tls_enabled)
        self._build_body()
        self._set_running(False)
        self._on_stats(0, 0, 0)

    # ---- layout ----------------------------------------------------------------------------

    def _build_toolbar(self, address: str, tls_enabled: bool) -> None:
        bar = QToolBar()
        bar.setMovable(False)
        bar.setFloatable(False)
        self.addToolBar(bar)

        self.toggle_button = QPushButton()
        self.toggle_button.clicked.connect(self.toggle_server)
        self.status_dot = QLabel("●")
        self.status_text = QLabel()
        endpoint = QLabel(f"{address} · {'TLS' if tls_enabled else 'texto simples'}")
        endpoint.setObjectName("muted")

        self.clients_label = QLabel()
        self.messages_label = QLabel()
        self.pending_label = QLabel()
        selectable(self.status_text, endpoint, self.clients_label, self.messages_label, self.pending_label)

        self.kick_button = QPushButton("Expulsar")
        self.kick_button.setObjectName("danger")
        self.kick_button.setToolTip("Desconecta o participante selecionado e bane o nome até o programa ser iniciado de novo")
        self.kick_button.clicked.connect(self.kick_selected)

        self.bot_button, self.web_button = self.bot_helper.button, self.web_helper.button
        for helper in self._helpers:
            helper.button.clicked.connect(lambda _=False, h=helper: self._toggle_helper(h))

        self.client_button = QPushButton("Conectar novo usuário")
        self.client_button.setToolTip(
            "Abre uma nova janela de cliente (client.main) ligada a este servidor, com a tela de login"
        )
        self.client_button.clicked.connect(self.connect_new_user)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        spacer.setStyleSheet("background: transparent;")
        for widget in (self.toggle_button, self.status_dot, self.status_text, endpoint, spacer):
            bar.addWidget(widget)
        for widget in (self.clients_label, self.messages_label, self.pending_label):
            bar.addWidget(widget)
        # A toolbar shows or hides its widgets through their actions, not through the widgets themselves.
        for helper in self._helpers:
            helper.action = bar.addWidget(helper.button)
            helper.action.setVisible(helper.command is not None)
        self.bot_action, self.web_action = self.bot_helper.action, self.web_helper.action
        self.client_action = bar.addWidget(self.client_button)
        self.client_action.setVisible(self._client_command is not None)
        bar.addWidget(self.kick_button)

    def _build_body(self) -> None:
        self.participants_view = make_table(
            self.participants,
            (75, 95, 120, 50, 125),
            lambda: "Nenhum participante conectado." if self.server else "Servidor parado.",
        )
        self.participants_view.selectionModel().selectionChanged.connect(self._sync_kick_button)

        self.type_filter = QComboBox()
        self.type_filter.addItems((ALL_TYPES, *ROUTED_TYPES))
        self.type_filter.currentTextChanged.connect(
            lambda text: self.message_filter.set_type(None if text == ALL_TYPES else text)
        )
        self.user_filter = QLineEdit()
        self.user_filter.setPlaceholderText("Filtrar por usuário…")
        self.user_filter.setClearButtonEnabled(True)
        self.user_filter.setFixedWidth(190)
        self.user_filter.textChanged.connect(self.message_filter.set_user)
        self.messages_follow = QCheckBox("Rolagem automática")
        self.messages_follow.setChecked(True)
        self.messages_view = make_table(
            self.message_filter,
            (70, 80, 75, 75, 80),
            lambda: "Nenhuma mensagem corresponde ao filtro."
            if self.messages.rowCount()
            else "Nenhuma mensagem roteada ainda.",
        )
        follow_tail(self.messages_view, self.message_filter, self.messages_follow)

        self.events_follow = QCheckBox("Rolagem automática")
        self.events_follow.setChecked(True)
        clear = QPushButton("Limpar")
        clear.setObjectName("secondary")
        clear.clicked.connect(self.events.clear)
        self.events_view = make_table(self.events, (80, 80), lambda: "Nenhum evento.")
        follow_tail(self.events_view, self.events, self.events_follow)

        top = QSplitter(Qt.Horizontal)
        top.addWidget(panel("Participantes", self.participants_view))
        top.addWidget(
            panel("Mensagens roteadas", self.messages_view, self.type_filter, self.user_filter, self.messages_follow)
        )
        top.setSizes([575, 753])
        top.setChildrenCollapsible(False)

        root = QSplitter(Qt.Vertical)
        root.addWidget(top)
        root.addWidget(panel("Eventos", self.events_view, self.events_follow, clear))
        root.setSizes([480, 260])
        root.setChildrenCollapsible(False)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.addWidget(root)
        self.setCentralWidget(container)

    # ---- server control --------------------------------------------------------------------

    def toggle_server(self) -> None:
        if self.server is None:
            self.start_server()
        else:
            self.stop_server()

    def _new_bridge(self) -> ServerBridge:
        # One bridge per run: late signals from threads of a stopped server must not leak into the next run.
        if self.bridge is not None:
            self.bridge.blockSignals(True)
        bridge = ServerBridge(self)
        bridge.event.connect(self._on_event)
        bridge.participants_changed.connect(self._on_participants)
        bridge.routed.connect(lambda msg: self.messages.append(MessageRow(time.time(), msg)))
        bridge.stats_changed.connect(self._on_stats)
        self.bridge = bridge
        return bridge

    def start_server(self) -> None:
        self.participants.set_participants([])
        try:
            server = self._make_server(self._new_bridge())
            server.start()
        except (OSError, ssl.SSLError) as exc:
            self.events.append(EventRow(time.time(), "error", f"Não foi possível iniciar o servidor: {exc}"))
            QMessageBox.critical(self, "Falha ao iniciar", f"Não foi possível iniciar o servidor:\n\n{exc}")
            return
        self.server = server
        self._set_running(True)
        resume, self._resume = self._resume, []
        for helper in resume:  # the bot and the web page that were up when the server was stopped come back with it
            self.events.append(EventRow(time.time(), "info", f"Retomando: {helper.texts['start'].removeprefix('Iniciar ')}"))
            self._start_helper(helper)

    def stop_server(self) -> None:
        server, self.server = self.server, None
        if server is None:
            return
        self.toggle_button.setEnabled(False)
        self._resume = [helper for helper in self._helpers if helper.process.running]
        # stop() joins threads, so keep it off the GUI thread.
        threading.Thread(target=lambda: (server.stop(), self._stop_finished.emit()), daemon=True).start()

    # ---- the bot and the web interface ---------------------------------------------------------

    @property
    def bot_running(self) -> bool:
        return self.bot_helper.process.running

    @property
    def web_running(self) -> bool:
        return self.web_helper.process.running

    @property
    def _bot(self) -> subprocess.Popen | None:
        return self.bot_helper.process.process

    def toggle_bot(self) -> None:
        self._toggle_helper(self.bot_helper)

    def start_bot(self) -> None:
        self._start_helper(self.bot_helper)

    def stop_bot(self) -> None:
        self.bot_helper.process.stop()

    def toggle_web(self) -> None:
        self._toggle_helper(self.web_helper)

    def start_web(self) -> None:
        self._start_helper(self.web_helper)

    def stop_web(self) -> None:
        self.web_helper.process.stop()

    def _toggle_helper(self, helper: Helper) -> None:
        if helper.process.running:
            helper.process.stop()
        else:
            self._start_helper(helper)

    def _start_helper(self, helper: Helper) -> None:
        """Start the program in a process of its own, aimed at this server; what it prints goes to the events."""
        server = self.server
        if server is None or helper.command is None or helper.process.running:
            return
        texts = helper.texts
        try:
            process = helper.process.start(helper.command(server), cwd=self._client_cwd)
        except OSError as exc:
            self.events.append(EventRow(time.time(), "error", f"{texts['failed']}: {exc}"))
            QMessageBox.critical(self, texts["failed_title"], f"{texts['failed']}:\n\n{exc}")
            return
        self.events.append(EventRow(time.time(), "info", f"{texts['started']} (processo {process.pid})"))
        self._sync_helper_button(helper)

    def _on_helper_line(self, helper: Helper, text: str) -> None:
        self.events.append(EventRow(time.time(), "info", f"{helper.label}: {text}"))

    def _on_helper_ended(self, helper: Helper, code: int, stopped: bool) -> None:
        texts = helper.texts
        self._sync_helper_button(helper)
        if stopped or code == 0:
            self.events.append(EventRow(time.time(), "info", texts["ended"]))
            return
        self.events.append(EventRow(time.time(), "error", f"{texts['crashed']} (código {code})"))
        # With no console, this window is the only place the reason can be seen.
        reason = "\n".join(helper.process.tail) or texts["silent"]
        QMessageBox.warning(self, texts["crashed_title"], f"{texts['crashed_box']} (código {code}):\n\n{reason}")

    def _sync_helper_button(self, helper: Helper) -> None:
        running = helper.process.running
        texts = helper.texts
        # A bot may also have connected on its own, from another place: then this button has nothing to start.
        elsewhere = helper is self.bot_helper and not running and any(
            self.participants.row_at(i).role == "bot" for i in range(self.participants.rowCount())
        )
        button = helper.button
        button.setText(texts["stop"] if running else texts["start"])
        button.setObjectName("danger" if running else "")
        button.style().unpolish(button)
        button.style().polish(button)
        button.setEnabled(self.server is not None and not elsewhere)
        button.setToolTip("Já há um bot conectado a este servidor" if elsewhere else texts["tip_stop"] if running else texts["tip_start"])

    def _sync_bot_button(self) -> None:
        self._sync_helper_button(self.bot_helper)

    def _sync_helper_buttons(self) -> None:
        for helper in self._helpers:
            self._sync_helper_button(helper)

    def connect_new_user(self) -> None:
        """Start a client in a new process; its login screen asks for the name and it connects to this server."""
        server = self.server
        if server is None or self._client_command is None:
            return
        try:
            process = spawn(self._client_command(server), cwd=self._client_cwd)  # no console window beside its own
        except OSError as exc:
            self.events.append(EventRow(time.time(), "error", f"Não foi possível abrir o cliente: {exc}"))
            QMessageBox.critical(self, "Falha ao abrir o cliente", f"Não foi possível abrir o cliente:\n\n{exc}")
            return
        self._clients = [p for p in self._clients if p.poll() is None] + [process]
        self.events.append(EventRow(time.time(), "info", f"Novo cliente aberto (processo {process.pid}); aguardando o login"))

    def close_clients(self) -> None:
        """What this window started goes with it: without the server, the clients and the bot could only keep retrying."""
        for helper in self._helpers:
            helper.process.kill()
        clients, self._clients = self._clients, []
        for process in clients:
            terminate_tree(process)
        for process in clients:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()

    def kick_selected(self) -> None:
        name = self._selected_name()
        if name is None or self.server is None:
            return
        threading.Thread(target=self.server.kick, args=(name,), daemon=True).start()

    def closeEvent(self, event: QCloseEvent) -> None:
        server, self.server = self.server, None
        if server is not None:
            server.stop()
        self.close_clients()
        super().closeEvent(event)

    # ---- slots -----------------------------------------------------------------------------

    def _on_event(self, ts: float, level: str, text: str) -> None:
        self.events.append(EventRow(ts, level, text))

    def _on_participants(self, participants: list) -> None:
        if self.server is None:
            return
        selected = self._selected_name()
        self.participants.set_participants(participants)
        self._sync_bot_button()  # a bot may have connected, or left, on its own
        if selected:
            for row in range(self.participants.rowCount()):
                if self.participants.row_at(row).name == selected:
                    self.participants_view.selectRow(row)
                    break
        self._sync_kick_button()

    def _on_stats(self, clients: int, messages: int, pending: int) -> None:
        self.clients_label.setText(_chip("Clientes", clients))
        self.messages_label.setText(_chip("Mensagens", messages))
        self.pending_label.setText(_chip("Pedidos ao bot pendentes", pending))

    def _on_stopped(self) -> None:
        for helper in self._helpers:
            helper.process.stop()  # with no server to talk to, the bot and the web page have nothing to do
        self._set_running(False)
        self.participants.set_participants([])
        self._on_stats(0, self.messages.rowCount(), 0)

    def _set_running(self, running: bool) -> None:
        self.toggle_button.setEnabled(True)
        self.toggle_button.setText("Parar servidor" if running else "Iniciar servidor")
        self.toggle_button.setObjectName("danger" if running else "")
        self.toggle_button.style().unpolish(self.toggle_button)
        self.toggle_button.style().polish(self.toggle_button)
        self.status_text.setText("Em execução" if running else "Parado")
        self.status_dot.setStyleSheet(f"color: {COLORS['ok' if running else 'error']};")
        self.client_button.setEnabled(running)
        self._sync_helper_buttons()
        self._sync_kick_button()

    def _selected_name(self) -> str | None:
        """The participant whose cells are selected, or None unless the selection is within a single row."""
        rows = {index.row() for index in self.participants_view.selectionModel().selectedIndexes()}
        return self.participants.row_at(rows.pop()).name if len(rows) == 1 else None

    def _sync_kick_button(self, *_: object) -> None:
        self.kick_button.setEnabled(self.server is not None and self._selected_name() is not None)


def _chip(label: str, value: int) -> str:
    return f"<span style='color:{COLORS['muted']}'>{label}</span>&nbsp;<b>{value}</b>"
