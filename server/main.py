from __future__ import annotations

import argparse
import sys
import time

from common import tls
from common.config import Config, add_common_args, config_from_args
from server.core import ChatServer, ServerObserver


class ConsoleObserver(ServerObserver):
    def on_event(self, ts: float, level: str, text: str) -> None:
        print(f"{time.strftime('%H:%M:%S', time.localtime(ts))} [{level.upper():5}] {text}", flush=True)


def build_server(cfg: Config, observer: ServerObserver) -> ChatServer:
    return ChatServer(
        cfg.server.host,
        cfg.server.port,
        ssl_context=tls.server_context(cfg.tls),
        observer=observer,
        bot_name=cfg.bot.name,
        bot_timeout=cfg.server.bot_timeout,
    )


def run_headless(cfg: Config) -> None:
    server = build_server(cfg, ConsoleObserver())
    server.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


def run_gui(cfg: Config) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from gui_common.theme import apply_theme
    from server.gui.main_window import ServerWindow

    app = QApplication(sys.argv)
    apply_theme(app)
    window = ServerWindow(
        lambda observer: build_server(cfg, observer),
        f"{cfg.server.host}:{cfg.server.port}",
        cfg.tls.enabled,
    )
    window.show()
    QTimer.singleShot(0, window.start_server)
    sys.exit(app.exec())


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor do chat")
    add_common_args(parser)
    parser.add_argument("--headless", action="store_true", help="executa sem interface gráfica")
    args = parser.parse_args()
    cfg = config_from_args(args)
    run_headless(cfg) if args.headless else run_gui(cfg)


if __name__ == "__main__":
    main()
