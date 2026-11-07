from __future__ import annotations

import argparse
import logging

from bot.bot_client import BotClient, BotRejected
from bot.llm import LLMError, build_llm
from common import tls
from common.config import add_common_args, config_from_args, load_env_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Bot do chat")
    add_common_args(parser)
    parser.add_argument(
        "--llm-delay", type=float, default=0.0, help="atraso artificial (s) antes de cada resposta, para demonstrações"
    )
    parser.add_argument("--stub", action="store_true", help="usa respostas de teste em vez de um LLM")
    args = parser.parse_args()
    load_env_file()  # LLM_API_KEY may live in .env (git-ignored)
    cfg = config_from_args(args)
    if args.stub:
        cfg.bot.backend = "stub"

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        llm = build_llm(cfg, args.llm_delay)
    except LLMError as exc:
        raise SystemExit(f"Erro: {exc}")
    client = BotClient(
        cfg.server.host,
        cfg.server.port,
        cfg.bot.name,
        llm,
        tls.client_context(cfg.tls),
        cfg.bot.workers,
        cfg.bot.context_chars,
    )
    try:
        client.serve_forever()
    except BotRejected as exc:
        raise SystemExit(f"O servidor recusou o bot: {exc}")
    except KeyboardInterrupt:
        client.stop()


if __name__ == "__main__":
    main()
