from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from client.connection import ChatConnection
from client.gui.chat_window import ChatWindow
from client.gui.login_dialog import LoginDialog, LoginSettings
from common import tls
from common.config import Config, TlsConfig, add_common_args, config_from_args
from gui_common.theme import apply_theme


class ClientApp:
    def __init__(
        self, app: QApplication, cfg: Config, name: str, position: tuple[int, int] | None = None
    ) -> None:
        self.app = app
        self.cfg = cfg
        self.position = position
        self.settings = LoginSettings(cfg.server.host, cfg.server.port, name, cfg.tls.enabled, cfg.tls.ca)
        self.window: ChatWindow | None = None

    def start(self, auto_connect: bool = False) -> None:
        # With a name already known, auto-connect skips the dialog (used by the demo launcher).
        if auto_connect and self.settings.name:
            self.open_chat()
        else:
            self.show_login()

    def show_login(self, error: str | None = None) -> None:
        dialog = LoginDialog(self.settings, error)
        if dialog.exec() != LoginDialog.Accepted:
            self.app.quit()
            return
        self.settings = dialog.settings()
        self.open_chat()

    def open_chat(self) -> None:
        s = self.settings
        try:
            context = tls.client_context(TlsConfig(enabled=s.tls, ca=s.ca))
        except OSError as exc:
            self.show_login(
                f"Não foi possível carregar o certificado da CA ({exc.strerror or exc}). "
                "Rode certs/gen_certs.sh ou abra o cliente com --no-tls."
            )
            return
        connection = ChatConnection(s.host, s.port, s.name, context)
        window = ChatWindow(connection, self.cfg.bot.name)
        connection.login_failed.connect(lambda reason: self._login_failed(window, reason))
        window.closed.connect(lambda: self._window_closed(window))
        self.window = window
        if self.position:
            window.move(*self.position)
        window.show()
        connection.start()

    def _login_failed(self, window: ChatWindow, reason: str) -> None:
        window.closed.disconnect()
        window.close()
        self.window = None
        QTimer.singleShot(0, lambda: self.show_login(f"Não foi possível conectar: {reason}"))

    def _window_closed(self, window: ChatWindow) -> None:
        if window is self.window:
            self.app.quit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Cliente do chat")
    add_common_args(parser)
    parser.add_argument("--name", default="", help="preenche o nome de usuário")
    parser.add_argument("--auto-connect", action="store_true", help="conecta direto, sem exibir o login (requer --name)")
    parser.add_argument("--pos", default=None, metavar="X,Y", help="posição inicial da janela de chat")
    args = parser.parse_args()
    cfg = config_from_args(args)
    position = tuple(int(part) for part in args.pos.split(",")) if args.pos else None

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    client = ClientApp(app, cfg, args.name, position)
    QTimer.singleShot(0, lambda: client.start(args.auto_connect))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
