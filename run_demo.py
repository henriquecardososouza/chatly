"""Sobe o servidor (com interface), o bot e três clientes para ensaiar ou gravar a demonstração.

É o mesmo launcher de `python -m chatly`, com três clientes já conectados e o roteiro impresso.

Exemplos:
    python run_demo.py                  # TLS ligado (gera os certificados se faltarem)
    python run_demo.py --no-tls         # execução de referência, sem criptografia
    python run_demo.py --llm-delay 60   # força o timeout do LLM para mostrar o BOT_ERR
    python run_demo.py --stub           # bot de teste, sem LLM
    python run_demo.py --no-bot         # só servidor e clientes
"""

from chatly.launcher import main

if __name__ == "__main__":
    raise SystemExit(main(demo=True))
