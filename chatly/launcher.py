"""Starts the Chatly processes: the server (with its window), the bot and, if asked, some clients.

    python -m chatly                 # server + bot (TLS on; certificates are generated if missing)
    python -m chatly --no-bot        # only the server
    python -m chatly --no-server     # only the bot, for a server that is already running
    python -m chatly --no-tls        # plaintext reference run
    python -m chatly --web           # also the web interface (http://<this machine's IP>:9000)
    python -m chatly --users ana,rui # also open two client windows

Each piece stays a separate process, as in the architecture: this module only supervises them.
"""

from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN_CERTS = ROOT / "certs" / "gen_certs.sh"
SERVER, BOT, WEB = "servidor", "bot", "web"

DEMO_USERS = "alice,bob,carol"
ROTEIRO = """
Roteiro da demonstração (checklist do projeto)
  1. No servidor: três humanos e o bot aparecem em "Participantes".
  2. Mensagens públicas e uma mensagem privada (clique duas vezes em um nome na barra lateral).
  3. {a} pergunta: @bot o que é um socket TCP?   -> enquanto o bot pensa, {b} e {c} continuam conversando.
  4. {a} faz uma pergunta que depende da anterior: @bot e qual a diferença para UDP?
  5. {b} pergunta algo sem relação: mostra que os contextos são separados.
  6. Feche a janela de {c}: servidor e demais clientes atualizam a lista.
  7. Falha do LLM: desligue a internet (ou reinicie com --llm-delay 60) e pergunte de novo -> BOT_ERR e o chat segue.
  8. Wireshark: rode uma vez com TLS e outra com --no-tls, enviando HELLO_WIRESHARK_123.
Feche a janela do servidor (ou Ctrl+C aqui) para encerrar tudo.
"""


def add_args(parser: argparse.ArgumentParser, default_users: str = "") -> None:
    parser.add_argument("--no-server", action="store_true", help="não inicia o servidor (usa um que já esteja rodando)")
    parser.add_argument(
        "--no-bot", "--not-bot", dest="no_bot", action="store_true", help="não inicia o bot"
    )
    parser.add_argument("--no-tls", action="store_true", help="execução sem TLS (referência para o Wireshark)")
    parser.add_argument("--web", action="store_true", help="inicia também a interface web (python -m web)")
    parser.add_argument("--web-host", default=None, help="sobrescreve web.host (0.0.0.0 = acessível pela rede local)")
    parser.add_argument("--web-port", type=int, default=None, help="sobrescreve web.port")
    parser.add_argument("--max-sessions", type=int, default=None, help="sobrescreve web.max_sessions")
    parser.add_argument("--stub", action="store_true", help="bot com respostas de teste, sem LLM")
    parser.add_argument("--llm-delay", type=float, default=0.0, help="atraso artificial do bot, em segundos")
    parser.add_argument("--host", default=None, help="sobrescreve server.host")
    parser.add_argument("--port", type=int, default=None, help="sobrescreve server.port")
    parser.add_argument("--config", type=Path, default=None, help="caminho do config.toml")
    parser.add_argument(
        "--users", default=default_users, help="abre uma janela de cliente para cada nome (separados por vírgula)"
    )


def build_commands(args: argparse.Namespace, python: str = sys.executable) -> dict[str, list[str]]:
    """Command line of every process to start, keyed by a label; the server comes first."""
    shared: list[str] = []
    if args.no_tls:
        shared.append("--no-tls")
    if args.host is not None:
        shared += ["--host", args.host]
    if args.port is not None:
        shared += ["--port", str(args.port)]
    if args.config is not None:
        shared += ["--config", str(args.config)]

    commands: dict[str, list[str]] = {}
    if not args.no_server:
        commands[SERVER] = [python, "-m", "server.main", *shared]
    if not args.no_bot:
        bot = [python, "-m", "bot.main", *shared]
        if args.stub:
            bot.append("--stub")
        if args.llm_delay:
            bot += ["--llm-delay", str(args.llm_delay)]
        commands[BOT] = bot
    if args.web:
        web = [python, "-m", "web", *shared]
        if args.web_host is not None:
            web += ["--web-host", args.web_host]
        if args.web_port is not None:
            web += ["--web-port", str(args.web_port)]
        if args.max_sessions is not None:
            web += ["--max-sessions", str(args.max_sessions)]
        commands[WEB] = web
    for index, name in enumerate(n.strip() for n in args.users.split(",") if n.strip()):
        position = f"{40 + index * 70},{40 + index * 70}"
        commands[name] = [python, "-m", "client.main", *shared, "--name", name, "--auto-connect", "--pos", position]
    return commands


def find_bash() -> str | None:
    candidates = [r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe", shutil.which("bash")]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            probe = subprocess.run([candidate, "-c", "command -v openssl"], capture_output=True)
            if probe.returncode == 0:
                return candidate
    return None


def ensure_certs(config: Path | None) -> None:
    from common.config import load_config

    cfg = load_config(config)
    if not cfg.tls.enabled:
        return
    if all(Path(p).exists() for p in (cfg.tls.ca, cfg.tls.cert, cfg.tls.key)):
        return
    bash = find_bash()
    if bash is None:
        raise SystemExit("Certificados ausentes e não achei bash com openssl. Rode certs/gen_certs.sh ou use --no-tls.")
    print("Gerando certificados de teste...")
    if subprocess.run([bash, str(GEN_CERTS)]).returncode != 0:
        raise SystemExit("Falha ao gerar os certificados.")


def wait_for_port(host: str, port: int, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def stop_all(processes: dict[str, subprocess.Popen]) -> None:
    for process in processes.values():
        if process.poll() is None:
            process.terminate()
    for process in processes.values():
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def run(args: argparse.Namespace, demo: bool = False) -> int:
    commands = build_commands(args)
    if not commands:
        print("Nada para executar: --no-server e --no-bot juntos, sem --web nem clientes em --users.", file=sys.stderr)
        return 2

    from common.config import load_config

    cfg = load_config(args.config)
    host = args.host or cfg.server.host
    port = args.port or cfg.server.port
    if not args.no_tls:
        ensure_certs(args.config)

    # The first process decides when everything ends: closing the server window (or the bot, if it runs alone).
    primary = next(iter(commands))
    clients = [label for label in commands if label not in (SERVER, BOT, WEB)]
    web_url = None
    if WEB in commands:
        from common.netinfo import lan_ip

        web_host = args.web_host or cfg.web.host
        shown = lan_ip() if web_host in ("0.0.0.0", "::") else web_host
        web_url = f"http://{shown}:{args.web_port or cfg.web.port}"
    processes: dict[str, subprocess.Popen] = {}
    reported: set[str] = set()
    try:
        for label, command in commands.items():
            print(f"Iniciando {label}...")
            processes[label] = subprocess.Popen(command, cwd=ROOT)
            if label == SERVER and not wait_for_port(host, port):
                raise SystemExit("O servidor não abriu a porta a tempo.")
            if label == BOT:
                time.sleep(1.0)
        if demo and clients:
            names = (clients + ["", "", ""])[:3]
            print(ROTEIRO.format(a=names[0] or "A", b=names[1] or "B", c=names[2] or "C"))
        else:
            hint = "python -m client.main --name SEU_NOME" + (" --no-tls" if args.no_tls else "")
            print(f"\nChatly em execução ({', '.join(processes)}). Abra um cliente com: {hint}")
            print("Feche a janela do servidor (ou pressione Ctrl+C) para encerrar tudo.")
        if web_url:
            print(f"Interface web: {web_url}  (acessível por outros dispositivos da rede pelo IP desta máquina)")
        while processes[primary].poll() is None:
            for label, process in processes.items():
                code = process.poll()
                if code not in (None, 0) and label not in reported and label != primary:
                    reported.add(label)
                    print(f"Aviso: {label} encerrou com código {code}; o restante continua em execução.")
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_all(processes)
    return 0


def main(argv: list[str] | None = None, demo: bool = False) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m chatly" if not demo else "python run_demo.py",
        description="Inicia o Chatly: servidor (com interface) e bot, cada um em seu processo.",
    )
    add_args(parser, default_users=DEMO_USERS if demo else "")
    return run(parser.parse_args(argv), demo=demo)
