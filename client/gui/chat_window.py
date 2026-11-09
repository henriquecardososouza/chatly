from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QDragEnterEvent, QDropEvent, QTextDocument
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from client.connection import ChatConnection
from client.gui.chat_input import ChatInput
from client.gui.widgets import (
    BOT,
    ERROR,
    OTHER,
    OWN,
    SYSTEM,
    THINKING,
    BubbleDelegate,
    ChatMessage,
    ChatView,
    FileChip,
    MessageModel,
)
from common import protocol
from common.commands import is_history_command
from common.files import FileAssembler, FileTransferError, format_size, safe_filename
from common.paths import app_dir
from common.protocol import MAX_FILE_BYTES, MAX_FILES_PER_MESSAGE, SERVER, Message, MsgType
from gui_common.selectable import install_copy, selectable
from gui_common.theme import COLORS, icon

STATE_LABELS = {
    "connecting": ("Conectando…", "warn"),
    "connected": ("Conectado", "ok"),
    "reconnecting": ("Reconectando…", "warn"),
    "disconnected": ("Desconectado", "error"),
}


def default_download_dir() -> Path:
    """Where received files are saved: an `assets` folder in the app's own folder (next to the .exe when compiled)."""
    return app_dir() / "assets"


def unique_path(directory: Path, name: str) -> Path:
    candidate = directory / name
    stem, suffix, counter = candidate.stem, candidate.suffix, 1
    while candidate.exists():
        counter += 1
        candidate = directory / f"{stem} ({counter}){suffix}"
    return candidate


def quote_of(msg: Message) -> tuple[str, str] | None:
    return (msg.quote["from"], msg.quote["content"]) if msg.quote else None


class ChatWindow(QMainWindow):
    closed = Signal()

    def __init__(self, connection: ChatConnection, bot_name: str = "bot", download_dir: Path | None = None) -> None:
        super().__init__()
        self.conn = connection
        self.bot_name = bot_name
        self.download_dir = download_dir or default_download_dir()
        self._dm_target: str | None = None
        self._reply: ChatMessage | None = None
        self._attachments: list[Path] = []
        self._outgoing_paths: dict[str, str] = {}  # attachment name -> local path, to open our own files
        self._questions: dict[str, str] = {}
        self._assembler = FileAssembler()
        self._saved: dict[tuple[str, str], str] = {}  # (sender, file id) -> path of a file received from the bot
        self._was_connected = False
        self._connection_lost = False

        self.setWindowTitle(f"Chatly — {connection.name}")
        self.resize(900, 640)
        self.setMinimumSize(640, 480)
        self.setAcceptDrops(True)

        self.model = MessageModel(self)
        self.delegate = BubbleDelegate(self)
        self.view = ChatView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(self.delegate)
        self.view.reply_requested.connect(self.start_reply)
        self.view.file_clicked.connect(self._open_file)

        self.status_dot = QLabel("●")
        self.status_text = QLabel()
        self.status_text.setObjectName("muted")
        title = QLabel("Chatly")
        title.setObjectName("title")
        user = QLabel(f"usuário: {connection.name}")
        user.setObjectName("muted")
        security = QLabel("Criptografado (TLS)" if connection.uses_tls else "Sem criptografia")
        security.setStyleSheet(f"color: {COLORS['ok' if connection.uses_tls else 'warn']};")
        selectable(title, user, security, self.status_text)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(title)
        header.addWidget(user)
        header.addStretch(1)
        header.addWidget(security)
        header.addSpacing(12)
        header.addWidget(self.status_dot)
        header.addWidget(self.status_text)

        self.target_label = QLabel()
        self.target_label.setObjectName("accent")
        selectable(self.target_label)
        self.clear_target = QPushButton("Voltar ao chat público")
        self.clear_target.setObjectName("secondary")
        self.clear_target.clicked.connect(lambda: self._set_target(None))
        self.target_bar = self._bar(self.target_label, self.clear_target)

        self.reply_label = QLabel()
        self.reply_label.setObjectName("muted")
        self.reply_label.setTextFormat(Qt.PlainText)
        selectable(self.reply_label)
        cancel_reply = QPushButton("Cancelar resposta")
        cancel_reply.setObjectName("secondary")
        cancel_reply.clicked.connect(self.cancel_reply)
        self.reply_bar = self._bar(self.reply_label, cancel_reply)

        self.attachment_hint = QLabel()
        self.attachment_hint.setObjectName("muted")
        self.attachment_hint.setWordWrap(True)
        selectable(self.attachment_hint)
        self.attachments_row = QHBoxLayout()
        self.attachments_row.setContentsMargins(0, 0, 0, 0)
        self.attachments_row.setSpacing(6)
        chips_holder = QWidget()
        chips_holder.setLayout(self.attachments_row)
        chips_scroll = QScrollArea()  # up to five chips must never push the window wider
        chips_scroll.setWidget(chips_holder)
        chips_scroll.setWidgetResizable(True)
        chips_scroll.setFrameShape(QFrame.NoFrame)
        chips_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        chips_scroll.setFixedHeight(50)
        attachments_layout = QVBoxLayout()
        attachments_layout.setContentsMargins(0, 0, 0, 0)
        attachments_layout.setSpacing(4)
        attachments_layout.addWidget(self.attachment_hint)
        attachments_layout.addWidget(chips_scroll)
        self.attachments_bar = QWidget()
        self.attachments_bar.setLayout(attachments_layout)
        self.attachments_bar.setVisible(False)

        self.attach_button = QPushButton()
        self.attach_button.setObjectName("secondary")
        self.attach_button.setIcon(icon("attach"))
        self.attach_button.setToolTip(
            "Anexar arquivos: são compartilhados com todos (ou só com a pessoa da conversa privada). "
            f"Comece a mensagem com @{bot_name} para o bot analisá-los. Você também pode arrastá-los para cá."
        )
        self.attach_button.clicked.connect(self._pick_files)
        self.input = ChatInput(bot_name, private=lambda: self._dm_target is not None)
        self.input.setPlaceholderText(f"Mensagem para todos — ou pergunte ao bot com “@{bot_name} …”")
        self.input.returnPressed.connect(self._send)
        self.input.textChanged.connect(lambda _: self._refresh_attachment_hint())
        self.send_button = QPushButton("Enviar")
        self.send_button.clicked.connect(self._send)
        input_row = QHBoxLayout()
        input_row.addWidget(self.attach_button)
        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.send_button)

        left = QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(self.view, 1)
        left.addWidget(self.target_bar)
        left.addWidget(self.reply_bar)
        left.addWidget(self.attachments_bar)
        left.addLayout(input_row)

        self.users = QListWidget()
        self.users.setFixedWidth(210)
        self.users.setToolTip("Clique duas vezes em uma pessoa para enviar uma mensagem privada")
        self.users.itemDoubleClicked.connect(self._on_user_double_clicked)
        install_copy(self.users)
        self.online_label = QLabel("Online")
        self.online_label.setObjectName("muted")
        selectable(self.online_label)
        side = QVBoxLayout()
        side.setSpacing(6)
        side.addWidget(self.online_label)
        side.addWidget(self.users, 1)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addLayout(left, 1)
        body.addLayout(side)

        root = QVBoxLayout()
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(12)
        root.addLayout(header)
        root.addLayout(body, 1)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        self.thinking_timer = QTimer(self)
        self.thinking_timer.setInterval(400)
        self.thinking_timer.timeout.connect(self._animate_thinking)

        self.conn.state_changed.connect(self._on_state)
        self.conn.received.connect(self.handle_message)
        self.conn.send_failed.connect(lambda text: self._add(ChatMessage(ERROR, text)))
        self._on_state("connecting")

    @staticmethod
    def _bar(label: QLabel, button: QPushButton) -> QWidget:
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label, 1)
        layout.addWidget(button)
        bar.setVisible(False)
        return bar

    # ---- connection events -----------------------------------------------------------------

    def _on_state(self, state: str) -> None:
        text, tone = STATE_LABELS[state]
        self.status_text.setText(text)
        self.status_dot.setStyleSheet(f"color: {COLORS[tone]};")
        connected = state == "connected"
        self.input.setEnabled(connected)
        self.send_button.setEnabled(connected)
        self.attach_button.setEnabled(connected)
        if connected:
            if self._connection_lost:
                self._add(ChatMessage(SYSTEM, "Reconectado"))
            self._connection_lost = False
            self._was_connected = True
            self.input.setFocus()
        elif state == "reconnecting" and self._was_connected:
            self._was_connected = False
            self._connection_lost = True
            self._add(ChatMessage(ERROR, "Conexão perdida. Tentando reconectar…"))
            self._abandon_bot_requests("A conexão caiu antes de o bot responder")
            self._set_target(None)
            self.cancel_reply()
        self._refresh_placeholder()

    def handle_message(self, msg: Message) -> None:
        me = self.conn.name
        if msg.type is MsgType.USERS:
            self._update_users(protocol.parse_users(msg.content))
        elif msg.type is MsgType.MSG:
            kind = SYSTEM if msg.sender == SERVER else OWN if msg.sender == me else OTHER
            self._place(
                ChatMessage(
                    kind, msg.content, msg.sender, msg.ts, id=msg.id, quote=quote_of(msg), files=self._chips(msg)
                )
            )
        elif msg.type is MsgType.DM:
            outgoing = msg.sender == me
            self._place(
                ChatMessage(
                    OWN if outgoing else OTHER, msg.content, msg.sender, msg.ts,
                    private_to=msg.to, id=msg.id, quote=quote_of(msg), files=self._chips(msg),
                )
            )
        elif msg.type is MsgType.BOT_REQ:
            self._questions[msg.req_id] = msg.content or "(anexos)"
            chips = self._chips(msg)
            text = f"@{self.bot_name} {msg.content}".rstrip()
            row = self._place(ChatMessage(OWN, text, me, msg.ts, quote=quote_of(msg), files=chips))
            # right under the question, which for a replayed conversation is not at the end
            self._place_at(row + 1, ChatMessage(THINKING, "", self.bot_name, req_id=msg.req_id, question=self._questions[msg.req_id]))
            self.thinking_timer.start()
        elif msg.type is MsgType.FILE:
            self._receive_file(msg)
        elif msg.type is MsgType.BOT_RESP:
            self._resolve(msg, BOT)
        elif msg.type is MsgType.BOT_ERR:
            self._resolve(msg, ERROR)
        elif msg.type is MsgType.ERROR:
            self._add(ChatMessage(ERROR, msg.content, msg.sender, msg.ts))

    def _chips(self, msg: Message) -> list[FileChip]:
        """File buttons for a message: our own files open from where they are, received ones from the download folder."""
        mine = msg.sender == self.conn.name
        return [
            FileChip(f["name"], f["size"], self._outgoing_paths.get(f["name"]) if mine else self._saved.pop((msg.sender, f["id"]), None))
            for f in msg.files or []
        ]

    def _resolve(self, msg: Message, kind: str) -> None:
        question = self._questions.pop(msg.req_id, None) if msg.req_id else None
        chips = self._chips(msg)
        reply = ChatMessage(
            kind,
            msg.content,
            msg.sender,
            msg.ts,
            private_to=self.conn.name if kind == BOT else None,
            question=question,
            id=msg.id,
            files=chips,
        )
        stick = self.view.at_bottom()
        if msg.req_id:
            self.model.resolve_thinking(msg.req_id, reply)
        else:
            self.model.append(reply)
        if not self.model.has_thinking():
            self.thinking_timer.stop()
        if stick:
            QTimer.singleShot(0, self.view.scrollToBottom)

    def _abandon_bot_requests(self, reason: str) -> None:
        for req_id, question in list(self._questions.items()):
            self.model.resolve_thinking(req_id, ChatMessage(ERROR, reason, "server", question=question))
        self._questions.clear()
        self.thinking_timer.stop()

    def _animate_thinking(self) -> None:
        self.delegate.frame += 1
        self.model.refresh_thinking()

    # ---- files received from the bot -------------------------------------------------------

    def _receive_file(self, msg: Message) -> None:
        try:
            received = self._assembler.feed(msg)
        except FileTransferError:
            return  # a broken transfer simply never completes; the answer then shows the file as unavailable
        if received is None:
            return
        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
            path = unique_path(self.download_dir, safe_filename(received.name))
            path.write_bytes(received.data)
        except OSError as exc:
            self._add(ChatMessage(ERROR, f"Não consegui salvar '{received.name}': {exc.strerror or exc}"))
            return
        finally:
            self._assembler.take(msg.sender, received.id)  # the copy in memory is no longer needed
        self._saved[(msg.sender, received.id)] = str(path)

    @staticmethod
    def _open_file(path: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ---- replying --------------------------------------------------------------------------

    def start_reply(self, message: ChatMessage) -> None:
        if not message.repliable:
            return
        me = self.conn.name
        self._reply = message
        if message.kind == BOT:
            self._set_target(None)  # a reply to the bot's private answer continues as a question to the bot
        elif message.private_to:
            self._set_target(message.sender if message.sender != me else message.private_to)
        else:
            self._set_target(None)
        who = "você" if message.sender == me else message.sender
        text = message.text
        if message.kind == BOT:  # bot answers are Markdown; show the plain text
            preview_doc = QTextDocument()
            preview_doc.setMarkdown(text)
            text = preview_doc.toPlainText()
        preview = " ".join(text.split())
        self.reply_label.setText(f"Respondendo a {who}: «{preview[:90]}{'…' if len(preview) > 90 else ''}»")
        self.reply_bar.setVisible(True)
        self.input.setFocus()

    def cancel_reply(self) -> None:
        self._reply = None
        self.reply_bar.setVisible(False)

    # ---- attachments -----------------------------------------------------------------------

    def add_attachments(self, paths: list[str | Path]) -> None:
        for raw in paths:
            path = Path(raw)
            try:
                size = path.stat().st_size if path.is_file() else -1
            except OSError:
                size = -1
            if size <= 0:
                self._add(ChatMessage(ERROR, f"'{path.name}' não é um arquivo válido (ou está vazio)."))
            elif size > MAX_FILE_BYTES:
                self._add(ChatMessage(ERROR, f"'{path.name}' passa do limite de {MAX_FILE_BYTES // (1024 * 1024)} MB."))
            elif path in self._attachments:
                continue
            elif len(self._attachments) >= MAX_FILES_PER_MESSAGE:
                self._add(ChatMessage(ERROR, f"Você pode anexar no máximo {MAX_FILES_PER_MESSAGE} arquivos por mensagem."))
                break
            else:
                self._attachments.append(path)
        self._refresh_attachments()

    def remove_attachment(self, path: Path) -> None:
        if path in self._attachments:
            self._attachments.remove(path)
        self._refresh_attachments()

    def _refresh_attachments(self) -> None:
        while self.attachments_row.count():
            item = self.attachments_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        metrics = self.fontMetrics()
        for path in self._attachments:
            label = f"{path.name} · {format_size(path.stat().st_size)}"
            chip = QPushButton(f"{metrics.elidedText(label, Qt.ElideMiddle, 200)}  ✕")
            chip.setObjectName("chip")
            chip.setToolTip(f"{label}\nClique para remover")
            chip.clicked.connect(lambda _=False, p=path: self.remove_attachment(p))
            self.attachments_row.addWidget(chip)
        self.attachments_row.addStretch(1)
        self.attachment_hint.setText(self._attachment_hint())
        self.attachments_bar.setVisible(bool(self._attachments))
        self._refresh_placeholder()

    def _attachment_hint(self) -> str:
        if self._dm_target:
            return f"serão enviados só para {self._dm_target}"
        if self.input.text().strip().startswith(f"@{self.bot_name}"):
            return "serão enviados ao bot, que vai analisá-los"
        return f"serão compartilhados com todos (comece com @{self.bot_name} para o bot analisá-los)"

    def _refresh_attachment_hint(self) -> None:
        if self._attachments:
            self.attachment_hint.setText(self._attachment_hint())

    def _pick_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Anexar arquivos", "", "Todos os arquivos (*)")
        if paths:
            self.add_attachments(paths)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        self.add_attachments([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])

    # ---- user actions ----------------------------------------------------------------------

    def _send(self) -> None:
        text = self.input.text().strip()
        reply = self._reply
        replying_to_bot = reply is not None and reply.kind == BOT
        if not text and not self._attachments:
            return
        if text and not self._attachments and is_history_command(text):
            # A command is always a public message that the server carries out, even in a private conversation.
            if self.conn.send_text(text):
                self.input.clear()
            return
        prefix = f"@{self.bot_name} "
        if self._attachments and text == f"@{self.bot_name}":
            text = prefix  # "@bot" alone, with files: keep the trailing space the server looks for
        if replying_to_bot and text and not text.startswith(prefix):
            text = prefix + text  # answering the bot's answer is asking the bot again
        reply_to = reply.id if reply else None
        if self._attachments:
            # Files follow the message: a private conversation keeps them private, an explicit @bot hands them to
            # the bot, and anything else shares them with everyone. The bot is never called by a file alone.
            if self._dm_target:
                to, as_dm = self._dm_target, True
            elif text.startswith(prefix):
                to, as_dm = self.bot_name, False
            else:
                to, as_dm = None, False
            for path in self._attachments:
                self._outgoing_paths[safe_filename(path.name)] = str(path)
            sent = self.conn.send_with_files(text, list(self._attachments), reply_to, to, as_dm)
        else:
            sent = self.conn.send_text(text, to=self._dm_target, reply_to=reply_to)
        if sent:
            self.input.clear()
            self._attachments.clear()
            self._refresh_attachments()
            self.cancel_reply()

    def _on_user_double_clicked(self, item: QListWidgetItem) -> None:
        name = item.data(Qt.UserRole)
        if name == self.bot_name:
            self.input.setText(f"@{self.bot_name} ")
            self.input.setFocus()
        elif name != self.conn.name:
            self._set_target(name)
            self.input.setFocus()

    def _set_target(self, name: str | None) -> None:
        self._dm_target = name
        self.input.update()  # @bot is only marked outside private conversations
        self.target_bar.setVisible(name is not None)
        if name:
            self.target_label.setText(f"Mensagem privada para {name}")
        self._refresh_placeholder()
        self._refresh_attachment_hint()

    def _refresh_placeholder(self) -> None:
        if not self.input.isEnabled():
            text = "Aguardando conexão…"
        elif self._attachments:
            text = f"Mensagem junto dos anexos (opcional) — ou “@{self.bot_name} …” para o bot analisá-los"
        elif self._dm_target:
            text = f"Mensagem privada para {self._dm_target}…"
        else:
            text = f"Mensagem para todos — ou pergunte ao bot com “@{self.bot_name} …”"
        self.input.setPlaceholderText(text)

    def _update_users(self, users: list[tuple[str, str]]) -> None:
        self.online_label.setText(f"Online · {len(users)}")
        self.input.set_users(users, self.conn.name)  # for the menu that opens when typing @
        self.users.clear()
        for name, role in users:
            label = f"{name} (você)" if name == self.conn.name else name
            item = QListWidgetItem(icon("bot" if role == "bot" else "human"), label)
            item.setData(Qt.UserRole, name)
            self.users.addItem(item)
        if self._dm_target and self._dm_target not in {name for name, _ in users}:
            self._add(ChatMessage(SYSTEM, f"{self._dm_target} ficou offline; voltando ao chat público"))
            self._set_target(None)

    def _add(self, message: ChatMessage) -> None:
        stick = message.kind == OWN or self.view.at_bottom()
        self.model.append(message)
        if stick:
            QTimer.singleShot(0, self.view.scrollToBottom)

    def _place(self, message: ChatMessage) -> int:
        """Add a message the server stamped: at the end if it is new, among the older ones if it is replayed history."""
        stick = message.kind == OWN or self.view.at_bottom()
        row = self.model.place(message)
        if stick:
            QTimer.singleShot(0, self.view.scrollToBottom)
        return row

    def _place_at(self, row: int, message: ChatMessage) -> None:
        stick = self.view.at_bottom()
        self.model.insert(row, message)
        if stick:
            QTimer.singleShot(0, self.view.scrollToBottom)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.conn.stop()
        self.closed.emit()
        super().closeEvent(event)
