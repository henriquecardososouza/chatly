# Chatly

Chat cliente-servidor sobre sockets TCP, com threads, canal protegido por TLS e um bot de LLM que roda como processo
separado e conversa com o servidor por socket, como qualquer outro participante.

Trabalho prático de Sistemas Distribuídos II (Unimontes). A especificação completa está em `PROJECT_SPEC.md`, o protocolo
em [`docs/protocol.md`](docs/protocol.md).

## Componentes

| Processo | O que faz                                                                                              | Comando                  |
|----------|--------------------------------------------------------------------------------------------------------|--------------------------|
| servidor | aceita conexões, identifica participantes, roteia mensagens; interface com participantes, mensagens e eventos | `python -m server.main`  |
| cliente  | janela de chat (PySide6), um processo por usuário                                                      | `python -m client.main`  |
| bot      | cliente sem interface: recebe perguntas, chama o LLM por HTTP e responde pelo servidor                 | `python -m bot.main`     |
| web      | *(opcional)* interface web: cada navegador vira um cliente do chat (veja [`docs/web.md`](docs/web.md)) | `python -m web`          |

O servidor, o cliente Qt e o bot usam somente a biblioteca padrão (`socket`, `threading`, `ssl`) na rede, sem framework de
chat, `asyncio` nem websockets. `httpx` é usado apenas pelo bot para falar com o LLM; `fpdf2` e `markdown-it-py`, também só no
bot, para gerar PDFs a partir do Markdown das respostas. A interface web é um módulo à parte e usa `starlette`, `uvicorn` e
`websockets`; os demais processos não dependem deles.

## Arquitetura e threads

```
 cliente (Qt) --TLS--+                          +--TLS-- bot --HTTP--> Ollama / API
 cliente (Qt) --TLS--+--> servidor (TCP :5050) -+
 cliente (Qt) --TLS--+      GUI Qt (thread principal)
```

**Servidor.** A thread principal executa o Qt. Uma thread faz `accept()`; **cada conexão tem sua própria thread**
(`ClientSession`), que faz o handshake TLS, lê o `HELLO` e depois o laço de leitura. Uma thread *watchdog* expira
pedidos ao bot que passaram do prazo (45 s). O estado compartilhado (`registry`, `pending`, contadores) é protegido por
um único `threading.Lock`: copia-se um instantâneo sob o lock e **envia-se fora dele**. Cada socket tem um lock de
escrita, e o envio das listas de usuários tem um lock próprio de ordenação. As threads nunca tocam em widgets: elas
chamam um *observer* (`server/bridge.py`) que emite sinais Qt, entregues na thread da interface.

**Cliente.** Uma thread receptora lê quadros e emite sinais; uma thread escritora envia, então a caixa de texto nunca
trava, mesmo com o bot ocupado. Se a conexão cai, o cliente reconecta com *backoff* (1 s a 10 s).

**Bot.** O laço de recepção só lê quadros e submete cada `BOT_REQ` a um `ThreadPoolExecutor` (4 *workers* por padrão).
Os *workers* chamam o LLM e enviam a resposta sob o lock do socket. O histórico é `dict[usuário, deque(maxlen=6)]`
(3 pares pergunta/resposta por usuário), protegido por lock e nunca misturado entre usuários.

## Instalação

Requer Python 3.11 ou superior.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows (PowerShell/cmd)
# source .venv/bin/activate     # Linux/macOS/Git Bash
pip install -r requirements.txt
```

## Configuração

Os padrões ficam em [`config.toml`](config.toml) (servidor, TLS e bot). Todos os programas aceitam sobrescritas por
linha de comando:

| Opção             | Efeito                                              |
|-------------------|-----------------------------------------------------|
| `--config CAMINHO`| usa outro arquivo de configuração                   |
| `--host`, `--port`| sobrescrevem `server.host` e `server.port`          |
| `--no-tls`        | execução sem criptografia (referência para o Wireshark) |

Caminhos relativos de `[tls]` são resolvidos a partir da pasta do `config.toml`.

Opções de cada programa, além das comuns:

- **bot:** `--stub` (respostas de teste, sem LLM) e `--llm-delay N` (atraso artificial, em segundos).
- **cliente:** `--name`, `--auto-connect` (pula o login) e `--pos X,Y` (posição da janela). A tela de login pede **só o nome de
  usuário** (o "@" já vem no campo); o servidor, a porta e o TLS vêm de `[server]` e `[tls]` no `config.toml` e aparecem no
  rodapé da tela. Para conectar a outro servidor, use `--host` e `--port` (por exemplo,
  `python -m client.main --host 192.168.0.10`), e `--no-tls` se ele estiver sem TLS.
- **servidor:** `--headless` (sem interface gráfica, eventos no terminal).

Segredos: a chave de uma API externa (`bot.backend = "api"`) é lida **somente** da variável de ambiente `LLM_API_KEY`
(`.env.example` mostra o nome); exporte-a no terminal e nunca a versione.

## Certificados TLS (somente para testes)

```bash
bash certs/gen_certs.sh            # cria certs/ca.pem, server.pem, server.key (SAN: localhost e 127.0.0.1)
bash certs/gen_certs.sh --force    # recria
```

No Windows use o Git Bash (já traz o `openssl`). As chaves e os certificados ficam fora do git (`certs/.gitignore`).

## Executando

**Tudo de uma vez (servidor + bot):**

```bash
python -m chatly                # TLS ligado; gera os certificados de teste se faltarem
python -m chatly --no-tls       # execução de referência, sem criptografia
python -m chatly --no-bot       # só o servidor (também vale --not-bot)
python -m chatly --no-server    # só o bot, para um servidor que já esteja rodando
python -m chatly --stub         # bot de teste, sem LLM
python -m chatly --web          # liga também a interface web, em http://<IP desta máquina>:9000
python -m chatly --users ana,rui   # abre também duas janelas de cliente já conectadas
```

Cada peça continua sendo um processo separado (o `chatly` apenas os inicia e os encerra juntos): feche a janela do servidor
ou pressione `Ctrl+C` e tudo termina. Se o bot não conseguir iniciar (por exemplo, sem a `LLM_API_KEY`), o servidor segue no
ar e o terminal mostra o motivo. As demais opções (`--host`, `--port`, `--config`, `--llm-delay`) são repassadas aos
processos. Para abrir um cliente: `python -m client.main --name alice`.

**Demonstração completa** (servidor, bot e três clientes já conectados, com o roteiro impresso no terminal):

```bash
python run_demo.py              # é o mesmo launcher, com --users alice,bob,carol
python run_demo.py --no-tls
python run_demo.py --llm-delay 60   # força o timeout do LLM para mostrar o BOT_ERR
```

**Ou cada peça separadamente**, em terminais diferentes:

```bash
python -m server.main           # abre a interface e inicia o servidor
python -m bot.main
python -m client.main --name alice
python -m client.main --name bob
```

### Interface web

`python -m chatly --web` (ou `python -m web`, com o servidor já rodando) abre uma página em `http://<IP desta máquina>:9000`,
acessível de qualquer dispositivo da rede local (a porta, o endereço de escuta e o limite de **15 usuários** simultâneos ficam
em `[web]` no `config.toml`). Cada aba do navegador vira um cliente de chat próprio no servidor, com as mesmas funções do
cliente Qt: privadas, `@bot`, respostas, Markdown, anexos e arquivos do bot (que viram downloads do navegador). **Recarregar
ou fechar a aba encerra a sessão**, de propósito: o servidor anuncia que a pessoa saiu. A página é HTTP e sem senha; para
expor além da rede local, use um proxy reverso com HTTPS. Detalhes, segurança e limites em [`docs/web.md`](docs/web.md).

No Windows, o Firewall pergunta na primeira vez se o Python pode receber conexões da rede; permita para redes privadas.

### Usando o chat

No chat, qualquer mensagem vai para todos. **Clique duas vezes** em um nome na barra lateral para uma mensagem privada, e
use **`@bot sua pergunta`** para falar com o bot: a resposta aparece só para quem perguntou, junto da pergunta original.

### Recursos do chat

- **Responder a uma mensagem:** clique com o botão direito em uma bolha e escolha **Responder**. A citação aparece para
  quem receber. Responder a uma mensagem privada continua a conversa privada; responder à resposta do bot é perguntar de novo
  ao bot (sem precisar digitar `@bot`).
- **Markdown:** as respostas do bot são exibidas formatadas (títulos, listas, tabelas, código, links).
- **Anexar arquivos:** botão de clipe (ou arraste os arquivos para a janela); até 5 arquivos de até 10 MB por mensagem. **Um
  arquivo sozinho nunca chama o bot.** Para onde ele vai depende da mensagem:
  - mensagem normal: **compartilha com todos** os participantes (o texto pode ficar em branco);
  - em uma conversa privada (clique duplo em um nome): vai **só para essa pessoa**;
  - mensagem que começa com **`@bot`**: vai ao bot, que analisa o arquivo ("`@bot` o que tem neste PDF?"). Textos e código são
    lidos por qualquer modelo; PDF, imagem, áudio e vídeo, só pelo Gemini. O bot não recebe arquivos compartilhados com
    outras pessoas (só fica sabendo, na transcrição, que `fulano anexou ata.pdf`).

  Os arquivos recebidos são salvos em `~/Downloads/Chatly/` e aparecem como um botão na mensagem (clique para abrir).
- **Receber arquivos do bot:** peça, por exemplo, *"gere um PDF com a ata e a transcrição desta conversa"*. O arquivo
  também vai para `~/Downloads/Chatly/` e aparece como um botão na resposta. Só o autor da pergunta o recebe.
- **Selecionar e copiar texto:** arraste o mouse sobre qualquer mensagem (também entre várias), dê duplo clique em uma
  palavra, `Ctrl+C` para copiar, `Ctrl+A` para selecionar tudo e `Esc` para limpar; o botão direito oferece "Copiar seleção"
  e "Copiar mensagem inteira". No painel do servidor, os textos e rótulos são selecionáveis e as tabelas aceitam seleção de
  células (arraste, `Shift`/`Ctrl`+clique, `Ctrl+A`); `Ctrl+C` ou o botão direito copiam o **texto completo** (a coluna de
  conteúdo mostra só uma prévia), em colunas separadas por tabulação, prontas para colar em uma planilha.
- **Contexto da conversa:** o bot lê o chat **público** (inclusive o que foi dito antes de ele conectar) e sabe a data e a hora,
  então entende pedidos como *"resuma a última hora"*. Mensagens privadas e as conversas dos outros usuários com o bot não
  entram nesse contexto. O conteúdo do chat público e dos anexos é enviado ao serviço do LLM (por exemplo, ao Google).
- **Assistente geral:** o bot responde direto, sem se apresentar nem comentar a área da pergunta. O texto do *prompt* fica
  em `[bot] system_prompt` no `config.toml`.

### LLM do bot

O backend é escolhido por `bot.backend` no `config.toml`: `gemini`, `ollama`, `api` (compatível com OpenAI) ou `stub`.

**Gemini (padrão atual):** crie uma chave no [Google AI Studio](https://aistudio.google.com/), coloque em `LLM_API_KEY` no
arquivo `.env` (copie o `.env.example`; o `.env` não vai para o git) e rode `python -m bot.main`. O bot lê o `.env`
sozinho e envia a chave no cabeçalho `X-goog-api-key`, nunca na URL, e só por HTTPS. O modelo padrão é
`gemini-flash-lite-latest`; o `gemini-flash-latest` às vezes responde 503 por alta demanda no Google (o autor da pergunta
recebe `BOT_ERR: O Gemini está sobrecarregado ou indisponível`, e basta perguntar de novo ou trocar de modelo).

**Ollama local:** em `[bot]`, use `backend = "ollama"`, `model = "llama3.2:3b"` e `url = "http://127.0.0.1:11434"` (as
linhas estão comentadas no `config.toml`), e então:

```bash
ollama pull llama3.2:3b
ollama serve                    # em http://127.0.0.1:11434
python -m bot.main
```

**Ollama Cloud (opcional):** em vez de rodar o modelo na sua máquina, use `url = "https://ollama.com"` e um modelo da
lista de `https://ollama.com/api/tags` (por exemplo `gemma4:31b`) em `[bot]`, e coloque a chave em `LLM_API_KEY` no arquivo
`.env` (copie o `.env.example`; o `.env` não vai para o git). O bot lê o `.env` sozinho e só envia a chave por HTTPS ou
para a própria máquina. O serviço pode exigir créditos ou assinatura; nesse caso o autor da pergunta recebe
`BOT_ERR: O serviço do modelo exige créditos ou assinatura (HTTP 402)`.

O modelo, a URL, o *timeout* (30 s) e o *prompt* de sistema ficam em `[bot]` no `config.toml`. O *prompt* padrão manda
o bot **responder sempre em português do Brasil**. Para demonstrar uma falha, desligue a internet (ou pare o Ollama, se for o
backend) ou use `--llm-delay`: o autor da pergunta recebe um `BOT_ERR` com o motivo e o chat continua funcionando.

## Segurança (TLS)

- **Links protegidos:** todos — humano↔servidor e bot↔servidor. Com `--no-tls` nenhum é protegido.
- **Onde a decifragem acontece:** no processo do servidor, logo após `accept()` e o handshake (a thread da conexão
  recebe um `SSLSocket`; o restante do código lê texto já decifrado).
- **Validação do certificado:** o servidor apresenta um certificado assinado pela CA de teste. O cliente (e o bot) usam
  `ssl.create_default_context` com `cafile=ca.pem`, o que ativa `CERT_REQUIRED` e `check_hostname`; o nome conferido é o
  do servidor informado (`localhost` ou `127.0.0.1` estão no SAN). A verificação nunca é desativada. TLS 1.2 é o mínimo.
- **Falhas visíveis:** certificado de outra CA, nome que não confere ou servidor sem TLS aparecem na tela de login com
  mensagem em português; um cliente sem TLS contra um servidor com TLS é registrado como erro de handshake no painel de eventos.

## Testes

```bash
python -m pytest -q
```

Cobrem enquadramento (quadros divididos, colados e grandes demais), roteamento com sockets falsos, entradas e saídas
concorrentes com sockets reais, GUI do cliente e do servidor (Qt *offscreen*), bot com LLM simulado, histórico e TLS
com certificados gerados pelo `certs/gen_certs.sh`, além da interface web (sessões, servidor real e a página em um navegador
de verdade). Os testes de TLS são pulados se não houver `bash` com `openssl`, e os de navegador, se não houver Edge, Chrome ou
Chromium para o Playwright.

## Estrutura

```
common/    protocol.py (quadros e envelope), netio.py (socket + lock de envio), files.py (blocos de arquivo), tls.py, config.py
server/    core.py (accept, sessões, roteamento), log.py (registro de mensagens), bridge.py (threads -> Qt), gui/ (3 painéis)
client/    netclient.py (rede, sem GUI), connection.py (a mesma rede com sinais do Qt), gui/ (login, janela de chat, bolhas)
bot/       bot_client.py (socket + pool), llm.py (Gemini/Ollama/API), history.py, context.py (transcrição), artifacts.py (arquivos e PDF)
gui_common/ tema escuro (QSS), ícones e texto selecionável/copiável compartilhados
certs/     gen_certs.sh
chatly/    launcher.py e __main__.py (`python -m chatly`: inicia servidor, bot e, se pedido, a interface web)
web/       app.py (rotas, sessões), session.py (um cliente de chat por navegador), static/ (a página)
scripts/   wireshark_probe.py (mensagem conhecida para a captura)
docs/      protocol.md, web.md, wireshark.md (procedimento das capturas), captures/, report/ (fonte do relatório)
tests/
run_demo.py
```

## Wireshark e relatório

O procedimento para comparar a execução sem TLS com a execução com TLS está em
[`docs/wireshark.md`](docs/wireshark.md); a fonte do relatório, em [`docs/report/`](docs/report/).

## Limitações conhecidas

- Não há autenticação: qualquer um que chegue à porta escolhe um nome livre. Os certificados são de teste.
- O envio é bloqueante: um cliente que para de ler pode atrasar os *broadcasts* para os demais (uma fila de saída por
  sessão resolveria).
- O histórico privado do bot com cada usuário é só em memória, limitado a 3 pares (`bot.history_turns`), e se perde quando o
  bot reinicia. O contexto do chat público é reconstruído pelo servidor, que guarda as últimas 5 000 mensagens (também só em
  memória, e perdidas se o servidor reiniciar) e reenvia as 2 000 mais recentes ao bot que conecta. Os pedidos em andamento
  são perdidos se o bot cair (o autor recebe `BOT_ERR`).
- A transcrição enviada ao modelo é limitada por `bot.context_chars`; modelos com pouca memória de contexto (Ollama local, por
  padrão ~4 mil *tokens*) precisam de um valor bem menor.
- Anexos: 10 MB por arquivo e 5 por mensagem. O Gemini lê texto, PDF, imagem, áudio e vídeo (não aceita `.docx` nem `.xlsx`).
  Os arquivos que o bot gera são PDF (a partir de Markdown) ou texto (`.md`, `.txt`, `.csv`, `.json`, `.html`, código); não
  há `.docx` nem `.xlsx`. O PDF usa uma fonte do sistema (Arial ou DejaVu); sem ela, cai nas fontes básicas e perde caracteres
  fora do Latin-1.
- Interface web: sem senha e em HTTP (use um proxy reverso com HTTPS para ir além da rede local), no máximo 15 navegadores ao
  mesmo tempo (`web.max_sessions`), e sem persistência de sessão (recarregar a página sai do chat). Os arquivos recebidos
  ficam na memória do servidor web enquanto a aba está aberta.
- Apenas um bot por servidor; ele recebe o chat público como contexto, mas só responde a `@bot`.
- Em soquetes TLS não se deve usar *timeout* depois do handshake (veja o comentário em `Channel.settimeout`).
- Mensagens para quem está offline não são guardadas. O mesmo vale para arquivos compartilhados: o servidor só os repassa, não
  os guarda; quem não estava conectado na hora (ou entrou no meio do envio) vê o arquivo como indisponível. Os arquivos
  recebidos são salvos sem pedir confirmação em `~/Downloads/Chatly/` (não são abertos automaticamente).
