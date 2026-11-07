from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QPainter, QRegularExpressionValidator
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from common.protocol import NAME_RE, SERVER
from gui_common.selectable import selectable
from gui_common.theme import color

NAME_CHARS = QRegularExpression(r"[A-Za-z0-9_.\-]{0,32}")
THEME_PADDING_LEFT = 12  # the left padding QLineEdit gets from the stylesheet


@dataclass
class LoginSettings:
    host: str = "127.0.0.1"
    port: int = 5050
    name: str = ""
    tls: bool = True
    ca: str = ""


class AtLineEdit(QLineEdit):
    """A line edit with a fixed "@" in front. The "@" is only painted: `text()` is just the name."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setTextMargins(self.fontMetrics().horizontalAdvance("@") + 4, 0, 0, 0)
        self.setValidator(QRegularExpressionValidator(NAME_CHARS, self))
        self.textEdited.connect(self._drop_typed_at)

    def _drop_typed_at(self, text: str) -> None:
        # Someone who types or pastes "@ana" meant "ana": the prefix is already there.
        if text.startswith("@"):
            self.setText(text.lstrip("@"))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(color("accent_hover"))
        painter.drawText(self.rect().adjusted(THEME_PADDING_LEFT, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, "@")


class LoginDialog(QDialog):
    """Asks only for the user name. Server address and TLS come from config.toml / the command line."""

    def __init__(self, defaults: LoginSettings, error: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._defaults = defaults
        self.setWindowTitle("Chatly — entrar")
        self.setMinimumWidth(420)

        title = QLabel("Entrar no chat")
        title.setObjectName("title")
        subtitle = QLabel("Escolha o nome que as outras pessoas vão ver.")
        subtitle.setObjectName("muted")

        self.name = AtLineEdit(defaults.name)
        self.name.setPlaceholderText("seunome")
        self.name.setMaxLength(32)
        self.name.returnPressed.connect(self._submit)
        rules = QLabel("Letras, dígitos, _ . - (até 32 caracteres).")
        rules.setObjectName("muted")

        self.message = QLabel(error or "")
        self.message.setObjectName("error")
        self.message.setWordWrap(True)
        self.message.setVisible(bool(error))

        mode = "com TLS" if defaults.tls else "sem criptografia"
        self.server_info = QLabel(f"Servidor: {defaults.host}:{defaults.port} · {mode}")
        self.server_info.setObjectName("muted")
        selectable(title, subtitle, rules, self.message, self.server_info)

        self.connect_button = QPushButton("Entrar")
        self.connect_button.setDefault(True)
        self.connect_button.clicked.connect(self._submit)
        cancel = QPushButton("Cancelar")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.connect_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(8)
        layout.addWidget(self.name)
        layout.addWidget(rules)
        layout.addWidget(self.message)
        layout.addSpacing(10)
        layout.addLayout(buttons)
        layout.addSpacing(4)
        layout.addWidget(self.server_info)
        self.name.setFocus()

    def settings(self) -> LoginSettings:
        d = self._defaults
        return LoginSettings(d.host, d.port, self.name.text().strip().lstrip("@"), d.tls, d.ca)

    def _problem(self) -> str | None:
        name = self.settings().name
        if not NAME_RE.match(name) or name == SERVER:
            return "Digite um nome de 1 a 32 letras, dígitos, '_', '.' ou '-'."
        return None

    def _submit(self) -> None:
        problem = self._problem()
        if problem:
            self.message.setText(problem)
            self.message.setVisible(True)
            return
        self.accept()
