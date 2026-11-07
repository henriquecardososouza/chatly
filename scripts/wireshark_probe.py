"""Envia uma mensagem conhecida ao servidor, para ser localizada na captura do Wireshark.

Uso (com o servidor em execução):
    python scripts/wireshark_probe.py              # TLS, conforme o config.toml
    python scripts/wireshark_probe.py --no-tls     # execução de referência, sem criptografia

Imprime a porta de origem da conexão (para o filtro `tcp.port == <porta>`) e, com TLS, a versão e a cifra negociadas.
"""

from __future__ import annotations

import argparse
import socket
import ssl
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common import protocol, tls  # noqa: E402
from common.config import add_common_args, config_from_args  # noqa: E402
from common.netio import Channel  # noqa: E402
from common.protocol import MsgType  # noqa: E402

DEFAULT_TEXT = "HELLO_WIRESHARK_123"


@dataclass
class ProbeResult:
    local_port: int
    server_port: int
    tls_version: str | None
    cipher: str | None
    echoed: bool


def run_probe(host: str, port: int, ctx: ssl.SSLContext | None, text: str = DEFAULT_TEXT, name: str = "wireshark") -> ProbeResult:
    sock = socket.create_connection((host, port), timeout=5)
    version = cipher = None
    if ctx is not None:
        sock = ctx.wrap_socket(sock, server_hostname=host)
        version, cipher = sock.version(), sock.cipher()[0]
    sock.settimeout(None)
    channel = Channel(sock, tls=ctx is not None)
    local_port = sock.getsockname()[1]
    try:
        channel.send(protocol.make(MsgType.HELLO, name, protocol.hello_content(name, "human")))
        channel.send(protocol.make(MsgType.MSG, name, text))
        while True:
            msg = channel.recv()
            if msg.type is MsgType.MSG and msg.sender == name and msg.content == text:
                echoed = True
                break
        channel.send(protocol.make(MsgType.LEAVE, name))
    finally:
        channel.close()
    return ProbeResult(local_port, port, version, cipher, echoed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Envia a mensagem de teste para a captura do Wireshark")
    add_common_args(parser)
    parser.add_argument("--text", default=DEFAULT_TEXT, help=f"texto a enviar (padrão: {DEFAULT_TEXT})")
    args = parser.parse_args()
    cfg = config_from_args(args)

    result = run_probe(cfg.server.host, cfg.server.port, tls.client_context(cfg.tls), args.text)
    print(f"Mensagem enviada: {args.text!r}")
    print(f"Conexão: porta local {result.local_port} -> servidor {result.server_port}")
    print(f"Filtro do Wireshark: tcp.port == {result.server_port}   (ou tcp.port == {result.local_port} para só esta conexão)")
    if result.tls_version:
        print(f"TLS negociado: {result.tls_version}, cifra {result.cipher}")
    else:
        print("Sem TLS: o conteúdo trafega em texto claro")


if __name__ == "__main__":
    main()
