from __future__ import annotations

import argparse
import sys
import time

from common import tls
from common.config import Config, add_common_args, config_from_args
from common.procs import module_command
from server.core import ChatServer, ServerObserver
from server.queue_manager import QueueManager


class ConsoleObserver(ServerObserver):
    def on_event(self, ts: float, level: str, text: str) -> None:
        # Called from routing threads: a console that cannot show a character (a Windows code page without "→", or a
        # closed pipe) must never raise into them, or the connection being served would be dropped.
        try:
            print(f"{time.strftime('%H:%M:%S', time.localtime(ts))} [{level.upper():5}] {text}", flush=True)
        except (UnicodeEncodeError, OSError, ValueError):
            pass


def build_server(cfg: Config, observer: ServerObserver, queue: QueueManager | None = None) -> ChatServer:
    return ChatServer(
        cfg.server.host,
        cfg.server.port,
        ssl_context=tls.server_context(cfg.tls),
        observer=observer,
        bot_name=cfg.bot.name,
        bot_timeout=cfg.server.bot_timeout,
        db_path=cfg.storage.path,
        queue=queue,
    )


def client_command(cfg: Config, server: ChatServer) -> list[str]:
    """`client.main` aimed at this server (same address, TLS setting and config file), with no name: it shows the login."""
    return module_command("client.main", *_server_args(cfg, server))


def bot_command(cfg: Config, server: ChatServer, stub: bool = False, llm_delay: float = 0.0) -> list[str]:
    """`bot.main` aimed at this server, with the same TLS setting and config file as the server itself."""
    args = _server_args(cfg, server)
    if stub:
        args.append("--stub")
    if llm_delay:
        args += ["--llm-delay", str(llm_delay)]
    return module_command("bot.main", *args)


def web_command(cfg: Config, server: ChatServer) -> list[str]:
    """`python -m web` aimed at this server: its address and port come from `[web]` in the same config file."""
    return module_command("web", *_server_args(cfg, server))


def _server_args(cfg: Config, server: ChatServer) -> list[str]:
    host = "127.0.0.1" if server.host in ("0.0.0.0", "::") else server.host
    args = ["--host", host, "--port", str(server.port)]
    if not cfg.tls.enabled:
        args.append("--no-tls")
    if cfg.source:
        args += ["--config", cfg.source]
    return args


def run_headless(cfg: Config) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # keep the console's encoding, but show "?" instead of failing
    server = build_server(cfg, ConsoleObserver())
    server.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


def run_gui(cfg: Config, stub: bool = False, llm_delay: float = 0.0) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from gui_common.theme import apply_theme
    from server.gui.main_window import ServerWindow

    app = QApplication(sys.argv)
    apply_theme(app)
    # One message manager for the whole run of the program: "Parar servidor" and "Iniciar servidor" keep the history,
    # the members and the bans; the database file is replaced only when the program starts (at the first server start).
    queue = QueueManager(cfg.storage.path)
    app.aboutToQuit.connect(queue.stop)
    window = ServerWindow(
        lambda observer: build_server(cfg, observer, queue),
        f"{cfg.server.host}:{cfg.server.port}",
        cfg.tls.enabled,
        client_command=lambda server: client_command(cfg, server),
        bot_command=lambda server: bot_command(cfg, server, stub, llm_delay),
        web_command=lambda server: web_command(cfg, server),
    )
    window.show()
    QTimer.singleShot(0, window.start_server)
    sys.exit(app.exec())


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor do chat")
    add_common_args(parser)
    parser.add_argument("--headless", action="store_true", help="executa sem interface gráfica")
    parser.add_argument("--stub", action="store_true", help="o bot que o botão da janela inicia responde com textos de teste, sem LLM")
    parser.add_argument("--llm-delay", type=float, default=0.0, help="atraso artificial do bot iniciado pela janela, em segundos")
    args = parser.parse_args()
    cfg = config_from_args(args)
    run_headless(cfg) if args.headless else run_gui(cfg, args.stub, args.llm_delay)


if __name__ == "__main__":
    main()
