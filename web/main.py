from __future__ import annotations

import argparse

import uvicorn

from common import tls
from common.config import add_common_args, config_from_args
from common.netinfo import lan_ip
from web.app import create_app

# A dead browser is noticed when it stops answering these pings, which ends its chat session.
PING_INTERVAL = 10.0
PING_TIMEOUT = 10.0
MAX_COMMAND_BYTES = 1024 * 1024  # commands are small JSON; files travel over HTTP uploads
# On Windows, asyncio can leak a connection that a browser reset, and uvicorn would then wait for it forever at
# shutdown ("Waiting for connections to close"), so Ctrl+C would hang. This bounds that wait (in seconds).
GRACEFUL_SHUTDOWN = 3


def server_config(app, host: str, port: int, **overrides) -> uvicorn.Config:
    settings = {
        "ws_ping_interval": PING_INTERVAL,
        "ws_ping_timeout": PING_TIMEOUT,
        "ws_max_size": MAX_COMMAND_BYTES,
        "timeout_graceful_shutdown": GRACEFUL_SHUTDOWN,
        "access_log": False,
        "log_level": "warning",
    }
    return uvicorn.Config(app, host=host, port=port, **{**settings, **overrides})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m web",
        description="Interface web do Chatly: cada navegador vira um cliente do chat. "
        "(--host e --port indicam o servidor do chat; o endereço da web é --web-host e --web-port.)",
    )
    add_common_args(parser)
    parser.add_argument("--web-host", default=None, help="sobrescreve web.host (0.0.0.0 = acessível pela rede local)")
    parser.add_argument("--web-port", type=int, default=None, help="sobrescreve web.port")
    parser.add_argument("--max-sessions", type=int, default=None, help="sobrescreve web.max_sessions")
    args = parser.parse_args(argv)
    cfg = config_from_args(args)
    if args.web_host is not None:
        cfg.web.host = args.web_host
    if args.web_port is not None:
        cfg.web.port = args.web_port
    if args.max_sessions is not None:
        cfg.web.max_sessions = args.max_sessions

    try:
        context = tls.client_context(cfg.tls)
    except OSError as exc:
        raise SystemExit(
            f"Não foi possível carregar o certificado da CA ({exc.strerror or exc}). "
            "Rode certs/gen_certs.sh ou use --no-tls."
        )

    shown = lan_ip() if cfg.web.host in ("0.0.0.0", "::") else cfg.web.host
    print(f"Interface web em http://{shown}:{cfg.web.port}  (até {cfg.web.max_sessions} usuários ao mesmo tempo)")
    print(f"Servidor do chat: {cfg.server.host}:{cfg.server.port} · {'com TLS' if context else 'sem criptografia'}")
    uvicorn.Server(server_config(create_app(cfg, context), cfg.web.host, cfg.web.port)).run()
    return 0
