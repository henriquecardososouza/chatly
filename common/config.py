from __future__ import annotations

import argparse
import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 5050
    bot_timeout: float = 45.0


@dataclass
class TlsConfig:
    enabled: bool = True
    ca: str = "certs/ca.pem"
    cert: str = "certs/server.pem"
    key: str = "certs/server.key"


DEFAULT_SYSTEM_PROMPT = (
    "Você é um assistente prestativo e conversa de forma natural, sempre em português do Brasil (pt-BR), "
    "mesmo que o usuário escreva em outro idioma. Responda direto ao que foi perguntado: não se apresente, "
    "não comente o seu papel nem diga a qual assunto ou área a pergunta pertence. "
    "Use Markdown quando ajudar (listas, tabelas, código) e seja breve em perguntas simples. "
    "Se não tiver certeza de algo, diga isso em vez de inventar."
)


@dataclass
class BotConfig:
    name: str = "bot"
    backend: str = "ollama"
    model: str = "llama3.2:3b"
    url: str = "http://127.0.0.1:11434"
    timeout: float = 30.0
    workers: int = 4
    history_turns: int = 3  # question/answer pairs remembered per user
    context_chars: int = 100_000  # budget for the public-chat transcript sent with every question
    system_prompt: str = DEFAULT_SYSTEM_PROMPT


@dataclass
class WebConfig:
    host: str = "0.0.0.0"  # reachable from the LAN by IP; use 127.0.0.1 to keep it local
    port: int = 9000
    max_sessions: int = 15  # browsers connected at once; each one is a chat client of its own


@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    tls: TlsConfig = field(default_factory=TlsConfig)
    bot: BotConfig = field(default_factory=BotConfig)
    web: WebConfig = field(default_factory=WebConfig)


def _build(cls: type, raw: dict[str, Any]) -> Any:
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"opção(ões) desconhecida(s) em {cls.__name__}: {', '.join(sorted(unknown))}")
    return cls(**raw)


def load_config(path: Path | str | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    cfg = Config(
        server=_build(ServerConfig, raw.get("server", {})),
        tls=_build(TlsConfig, raw.get("tls", {})),
        bot=_build(BotConfig, raw.get("bot", {})),
        web=_build(WebConfig, raw.get("web", {})),
    )
    base = path.resolve().parent
    for name in ("ca", "cert", "key"):
        value = Path(getattr(cfg.tls, name))
        setattr(cfg.tls, name, str(value if value.is_absolute() else base / value))
    return cfg


def load_env_file(path: Path | str | None = None) -> None:
    """Load KEY=VALUE lines from a .env file into os.environ.

    Real environment variables win over the file, and empty values are ignored, so the blank
    placeholders in .env.example never shadow anything.
    """
    path = Path(path) if path else DEFAULT_CONFIG_PATH.parent / ".env"
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            os.environ.setdefault(key.strip(), value)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=None, help="caminho do config.toml")
    parser.add_argument("--host", default=None, help="sobrescreve server.host")
    parser.add_argument("--port", type=int, default=None, help="sobrescreve server.port")
    parser.add_argument("--no-tls", action="store_true", help="modo sem TLS (execução de referência)")


def config_from_args(args: argparse.Namespace) -> Config:
    cfg = load_config(args.config)
    if args.host is not None:
        cfg.server.host = args.host
    if args.port is not None:
        cfg.server.port = args.port
    if args.no_tls:
        cfg.tls.enabled = False
    return cfg
