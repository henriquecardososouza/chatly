# Chat com Sockets, TLS e Bot com LLM

**Disciplina:** Sistemas Distribuídos II, Unimontes. **Trabalho prático.**
**Equipe:** [PREENCHER: nomes dos integrantes]
**Data de entrega:** 3 de dezembro

> Rascunho gerado a partir do código. Os trechos marcados com **[PREENCHER]** dependem de coisas que só a equipe pode
> fazer ou medir (capturas do Wireshark, execução real com o Ollama, capturas de tela). Veja `README.md` desta pasta
> para gerar o PDF.

## 1. Visão geral

O sistema é um chat cliente-servidor construído diretamente sobre a API de sockets TCP, com uma thread por conexão, canal
protegido por TLS e um bot que usa um LLM. São três processos obrigatórios e um opcional:

| Processo | Papel |
|----------|-------|
| servidor | aceita conexões, identifica participantes, roteia mensagens, guarda a sessão em um banco SQLite (gerenciador de fila) e exibe uma interface com participantes, mensagens e eventos |
| cliente  | janela de chat (PySide6), um processo por usuário |
| bot      | cliente sem interface: recebe perguntas, chama o LLM por HTTP e responde pelo servidor, como qualquer participante |
| web (opcional) | serve a interface no navegador (`python -m web`, porta 9000); cada aba vira um cliente comum do servidor, pelo mesmo protocolo e TLS |

Restrições atendidas: o servidor, o cliente e o bot usam somente `socket`, `threading` e `ssl` da biblioteca padrão
(nenhum framework de chat, `asyncio` ou websockets); `httpx` somente para a chamada HTTP ao LLM; interface em PySide6 com
tema escuro; textos da interface e do bot em português do Brasil. O módulo web é uma extensão além do enunciado e é o único
que usa um *framework* (Starlette, uvicorn e `websockets`, só entre o navegador e ele); a ligação dele com o servidor do chat
continua sendo um socket TCP comum, com threads.

## 2. Arquitetura

```
 cliente (Qt) --TLS--+                          +--TLS-- bot --HTTP--> Ollama (llama3.2:3b)
 cliente (Qt) --TLS--+--> servidor (TCP :5050) -+
 cliente (Qt) --TLS--+      GUI Qt (thread principal)
```

| Módulo | Responsabilidade |
|--------|------------------|
| `common/protocol.py` | quadros (prefixo de 4 bytes + JSON UTF-8), envelope, tipos de mensagem, validação |
| `common/netio.py` | `recv_exact`, `send_msg` com lock por socket, classe `Channel` |
| `common/tls.py` | contextos TLS de servidor e de cliente |
| `common/config.py` | leitura do `config.toml` e sobrescritas por linha de comando |
| `server/core.py` | aceitação, sessões, registro, roteamento, pedidos pendentes, watchdog, histórico e `/enviar-historico` |
| `server/queue_manager.py` | gerenciador de fila: thread que grava as mensagens em SQLite (recriado quando o programa abre) e serve o histórico |
| `common/commands.py` | o comando `/enviar-historico` e as regras dos selos do campo de digitação |
| `common/paths.py`, `common/procs.py` | onde ficam os arquivos e como iniciar cada peça, do código ou compilado |
| `scripts/build.py` | compilação com PyInstaller: `.exe` único e pacote `.zip` |
| `server/bridge.py` | ponte das threads do servidor para os sinais do Qt |
| `server/gui/` | os três painéis (participantes, mensagens, eventos) |
| `client/netclient.py` | núcleo do cliente sem Qt: socket, thread receptora e escritora, reconexão, envio de anexos (usado pela janela e pelo módulo web) |
| `client/connection.py` | adaptador que transforma os *callbacks* do núcleo em sinais do Qt |
| `web/` | interface web: `app.py` (WebSocket por aba, upload e download), `session.py` (um cliente do chat por navegador) e `static/` (HTML, CSS e JS); veja [`docs/web.md`](../web.md) |
| `client/gui/` | login, janela de chat e bolhas de mensagem |
| `bot/bot_client.py` | laço de recepção e pool de threads |
| `bot/llm.py`, `bot/history.py` | backend do LLM (Ollama ou API), tratamento de falhas e histórico por usuário |

## 3. Protocolo

Especificação completa em [`docs/protocol.md`](../protocol.md). Resumo:

- **Enquadramento:** 4 bytes big-endian com o comprimento do corpo, depois um corpo JSON em UTF-8. Limite de 64 KiB,
  verificado antes de ler o corpo. Quadro grande demais, JSON inválido ou fora do esquema derruba a conexão.
- **Envelope:** `v`, `type`, `req_id`, `from`, `to`, `content`, `ts`.
- **Tipos:** `HELLO`, `WELCOME`, `ERROR`, `USERS`, `MSG`, `DM`, `BOT_REQ`, `BOT_RESP`, `BOT_ERR`, `LEAVE`.
- **Roteamento:** o servidor reescreve `from` com o nome autenticado da sessão (ninguém se passa por outro), entrega `MSG`
  a todos, `DM` ao destinatário (com cópia ao remetente) e `BOT_RESP` somente a quem perguntou.
- **Extensão ao enunciado:** o servidor devolve o `BOT_REQ` ao autor da pergunta para que o cliente conheça o `req_id`,
  mostre a pergunta e ligue o indicador "pensando…" a esse identificador.

## 4. Threads e sincronização

### Threads

| Processo | Thread | Função |
|----------|--------|--------|
| servidor | principal | interface Qt |
| servidor | `accept` | `accept()` em laço (com *timeout* curto para poder encerrar) |
| servidor | `conn-N` (uma por conexão) | handshake TLS, leitura do `HELLO` e laço de leitura da sessão |
| servidor | `watchdog` | a cada 0,5 s expira pedidos ao bot com prazo vencido (45 s) |
| servidor | `queue-manager` | recebe as mensagens por uma fila e as grava em lotes no SQLite, sem que as threads de roteamento toquem no banco |
| servidor | `history` (curta) | entrega o histórico de `/enviar-historico`, para um receptor lento não parar a leitura de quem enviou |
| cliente  | principal | interface Qt |
| cliente  | `receiver` / `writer` | lê quadros e emite sinais / envia a partir de uma fila, sem travar a digitação |
| bot      | principal | laço de recepção: só lê quadros e submete `BOT_REQ` ao pool |
| bot      | `llm-N` (4 por padrão) | chamam o LLM e enviam a resposta |

### Travas e regras

| Trava | Protege |
|-------|---------|
| `ChatServer._lock` | `registry`, `pending`, `_bot`, `_sessions` e contadores |
| `ChatServer._users_lock` | ordem de entrega das listas de usuários (`USERS`) |
| lock de escrita por socket (`Channel`) | impede que quadros de threads diferentes se misturem |
| `History._lock` | o histórico do bot (um deque por usuário) |
| `QueueManager._seq_lock` | a numeração das mensagens (número e entrada na fila são um só passo) |
| `QueueManager._db_lock` | a conexão SQLite, compartilhada entre a thread que grava e as que leem |
| `ClientSession._gate` | retém o que chega ao vivo para uma sessão enquanto o histórico é reenviado a ela |

Regras: (1) copiar um instantâneo sob a trava e **enviar fora dela**; (2) nenhuma thread de rede toca em widgets: elas
emitem sinais do Qt, que a interface recebe em sua própria thread; (3) toda saída de sessão passa por um único caminho de
limpeza (`_remove`), idempotente, que tira o participante do registro, descarta pedidos pendentes do autor (ou falha os
pedidos de todos, se quem saiu foi o bot), fecha o socket e avisa os demais.

### Problemas de concorrência encontrados e corrigidos

- **Lista de usuários fora de ordem.** Um teste com 10 saídas simultâneas mostrou que duas threads podiam tirar
  instantâneos da lista e entregá-los em ordem trocada, deixando um cliente com a lista antiga. Correção: o
  instantâneo e o envio de `USERS` passam a ocorrer sob `_users_lock`.
- **TLS e *timeouts*.** Com TLS, um socket que tem *timeout* e é lido por uma thread enquanto outras escrevem travou
  de forma intermitente nos testes de estresse. Em modo bloqueante (sem *timeout*, que é como servidor, cliente e bot
  operam após o handshake) não houve nenhuma falha em mais de 70 execuções de estresse. O *timeout* é usado somente
  durante o handshake.

### Histórico e reconexão

O gerenciador de fila (`server/queue_manager.py`) fica no ar junto com o servidor. Toda mensagem entregue (pública, `DM`, e
as conversas de cada pessoa com o bot) entra em uma fila e é gravada por uma thread própria no SQLite (`data/chatly.db`), que é
**apagado e recriado quando o programa é aberto** (parar e iniciar o servidor na janela mantém o histórico, os membros e os
banimentos, porque a janela entrega o mesmo gerenciador a cada servidor que cria). Duas funções usam esse banco (detalhes em [`docs/historico.md`](../historico.md)
e protocolo na seção 8 de [`docs/protocol.md`](../protocol.md)):

- **`/enviar-historico @nome`**: o servidor reconhece o comando (que não é transmitido) e envia à pessoa indicada as mensagens
  **públicas** de antes da entrada dela, uma única vez. Os clientes as colocam **no alto da conversa, por hora**, como se a pessoa
  estivesse lá, e todos veem uma linha do sistema no ponto em que aconteceu ("Fulano enviou o histórico da conversa para
  Ciclano"). O comando e o nome ganham selos coloridos no campo de digitação (no Qt e na web), e ao digitar `/` ou `@` abre-se
  um menu de sugestões navegável pelas setas (Enter escolhe, Esc fecha).
- **Reconhecimento do nome**: quem entra de novo com um nome já visto (janela nova ou página recarregada) recebe o que tinha
  recebido: o chat público desde que entrou, as privadas e as conversas com o bot. Um cliente que reconecta depois de uma queda
  envia `since` e recebe só o que perdeu.

Como a ordem da conversa passa a depender da hora das mensagens, o servidor carimba tudo que roteia com o **seu** relógio (o
relógio de cada máquina não influi). Para o reenvio não se misturar com o chat ao vivo, a sessão do receptor *retém* as mensagens novas (`hold`) até o reenvio
terminar, e então as entrega descartando as que o reenvio já levou (pelo `id`). Um teste com 400 mensagens antigas e outras
chegando ao mesmo tempo confere que não há intercalação nem repetição. O servidor tem ainda o botão **Conectar novo usuário**,
que abre um `client.main` em outro processo, já ligado a ele.

### Compilação

`python scripts/build.py` gera, com o PyInstaller, o pacote `chatly-windows.zip`: o programa compilado em uma pasta, com o
`chatly.exe` (sem janela de console, abre só a janela do servidor, cujos botões **Iniciar bot** e **Conectar novo usuário**
iniciam o bot e os clientes em outros processos), o `chatly-console.exe` (o mesmo programa com console, para diagnóstico e para
os processos auxiliares, que rodam sem janela e têm a saída lida por pipe), a configuração, o `.env.example` e certificados de
teste. Não há `.exe` de arquivo único: sozinho ele não teria
configuração, certificados nem `.env`, e se descompactaria a cada processo (servidor, bot, web e clientes são processos). O
mesmo executável inicia cada peça como subcomando (`chatly.exe server`, `client`, `bot`, `web`), os arquivos recebidos vão para
a pasta `assets/` do programa, e o build termina com um teste de fumaça de cada componente
([`docs/compilacao.md`](../compilacao.md)).

## 5. Interface do servidor

Três painéis em uma janela, atualizados ao vivo por sinais (modelos `QAbstractTableModel` e `QTableView`):

- **Participantes:** nome, papel (ícone de humano ou bot), endereço remoto, TLS sim/não, conectado desde e mensagens
  enviadas.
- **Mensagens roteadas:** hora, tipo, de, para, `req_id` e prévia do conteúdo (texto completo na dica). Filtro por tipo e
  por usuário; linhas do bot em destaque (azul) e erros do bot em vermelho.
- **Eventos:** log colorido por nível (info, aviso, erro) com botão de limpar e rolagem automática opcional. Registra
  conexão, identificação, desconexão, roteamento, pedidos e respostas do bot, *timeouts*, resultado do handshake TLS e
  erros.
- **Barra de ferramentas:** iniciar/parar o servidor, endereço e modo (TLS ou texto simples), contadores (clientes,
  mensagens e pedidos pendentes ao bot) e botão para expulsar o participante selecionado, o que **bane o nome**: o cliente
  volta ao login (sem reconectar) e quem tentar o nome recebe "Usuário banido do servidor".

[PREENCHER: captura de tela do servidor com 3 humanos e o bot conectados — `docs/captures/servidor.png`]

## 6. Interface do cliente

Diálogo de login que pede **somente o nome de usuário** (com um "@" fixo na frente do campo; o endereço, a porta e o TLS vêm
do `config.toml` e podem ser trocados com `--host`, `--port` e `--no-tls`, e o servidor em uso aparece no rodapé do diálogo;
erros de conexão em português) e janela de chat com
bolhas (próprias, de outros, privadas, do bot e do sistema), barra lateral de usuários (clique duplo inicia uma mensagem
privada), indicador "Pensando…" ligado ao `req_id`, indicador de conexão e reconexão automática com recuo
exponencial (1 s a 10 s). A resposta do bot aparece como bolha privada rotulada com o nome do bot e a pergunta original.

[PREENCHER: captura de tela de um cliente durante uma pergunta ao bot — `docs/captures/cliente.png`]

## 7. Criptografia

**Links protegidos:** todos. O tráfego humano↔servidor e bot↔servidor usa TLS; com `--no-tls` (execução de referência)
nenhum é protegido.

**Chaves e certificados** (`certs/gen_certs.sh`, somente para testes): uma CA de teste (RSA 2048, autoassinada) e um
certificado de servidor assinado por ela, com SAN `localhost` e `127.0.0.1`, uso de chave `serverAuth`. As chaves
privadas e os certificados ficam fora do git.

**Onde ocorre a decifragem:** no processo do servidor, logo após `accept()`. A thread da conexão faz o handshake
(`SSLContext.wrap_socket(..., server_side=True)`) e, a partir daí, o restante do código trabalha com um `SSLSocket` que
entrega bytes já decifrados. Nos clientes e no bot a decifragem ocorre no próprio `SSLSocket` da thread receptora.

**Validação do certificado:** os clientes e o bot usam `ssl.create_default_context(cafile=ca.pem)`, que ativa
`verify_mode = CERT_REQUIRED` e `check_hostname = True`. Portanto o cliente confere a cadeia até a CA e que o nome ao
qual se conectou (`localhost` ou `127.0.0.1`) consta no SAN. A verificação nunca é desativada; a versão mínima é TLS 1.2.
Testes automatizados confirmam que certificado de outra CA e nome divergente são recusados, que um cliente sem TLS é
recusado por um servidor com TLS (registrado como erro de handshake) e que um cliente TLS falha de forma limpa contra um
servidor sem TLS.

**Versão e cifra observadas:** nas execuções de teste com os certificados gerados: TLSv1.3, `TLS_AES_256_GCM_SHA384`.
[PREENCHER: confirmar no Wireshark (Server Hello) e anotar aqui o que a captura mostrou]

**Wireshark** (procedimento em [`docs/wireshark.md`](../wireshark.md)): captura no loopback com o filtro
`tcp.port == 5050`, envio da mensagem `HELLO_WIRESHARK_123` com `scripts/wireshark_probe.py`, e *Follow TCP Stream* nas
duas execuções.

- **Sem TLS:** [PREENCHER: descrever o que aparece, com a captura `sem-tls-follow-stream.png`]. Esperado: o JSON do
  envelope e a mensagem legíveis, nos dois sentidos.
- **Com TLS:** [PREENCHER: descrever o handshake e os *Application Data*, com `com-tls-handshake.png` e
  `com-tls-follow-stream.png`]. Esperado: Client Hello, Server Hello e registros de dados de aplicação cifrados; a
  mensagem não aparece.

Como conferência independente, o teste `tests/test_wire_visibility.py` grava os bytes que atravessam a conexão: sem TLS
a mensagem e o JSON do envelope estão presentes; com TLS, nenhum deles, e o fluxo é formado por registros de handshake
(tipo 22) e de dados de aplicação (tipo 23).

## 8. Integração com o LLM

- **Modelo e execução** [PREENCHER: confirmar o que foi usado na demonstração]: o backend é escolhido em `[bot]` do
  `config.toml`. Foram implementados o Gemini (`generateContent`, chave no cabeçalho `X-goog-api-key`; modelo atual
  `gemini-flash-lite-latest`), o Ollama local ou em nuvem (`/api/chat`, sem *streaming*) e uma API compatível com
  `/chat/completions`. A chave vem da variável de ambiente `LLM_API_KEY` (arquivo `.env`, nunca versionado). Como a
  pergunta e o contexto saem da máquina, com o Gemini o conteúdo do chat público é enviado ao Google.
- **Prompt de sistema** (texto exato, configurável em `bot.system_prompt`):

  > Você é um assistente prestativo e conversa de forma natural, sempre em português do Brasil (pt-BR), mesmo que o
  > usuário escreva em outro idioma. Responda direto ao que foi perguntado: não se apresente, não comente o seu papel nem
  > diga a qual assunto ou área a pergunta pertence. Use Markdown quando ajudar (listas, tabelas, código) e seja breve em
  > perguntas simples. Se não tiver certeza de algo, diga isso em vez de inventar.

  O código acrescenta a esse texto, a cada pergunta, as instruções fixas sobre geração de arquivos (blocos
  `<arquivo nome="…">`) e o contexto da conversa descrito abaixo.
- **Histórico privado:** `dict[usuário, deque(maxlen=6)]`, ou seja, **3 pares pergunta/resposta por usuário**
  (configurável em `bot.history_turns`), protegido por lock e nunca misturado entre usuários. Cada par é inserido de forma
  atômica, então requisições simultâneas do mesmo usuário não separam um par. Os arquivos gerados não entram no histórico,
  só o nome deles. O histórico fica só em memória e some se o bot reiniciar.
- **Contexto da conversa pública:** o bot recebe como participante todas as mensagens públicas e monta uma transcrição datada;
  quando conecta, o servidor lhe reenvia as 2 000 mais recentes, então o contexto sobrevive a reinícios do bot. A cada pergunta
  vão ao modelo a transcrição (até `bot.context_chars` caracteres), a data e hora, o autor da pergunta e quem está online.
  Mensagens privadas e as conversas dos outros usuários com o bot ficam de fora. Isso permite pedidos como "resuma a conversa
  da última hora" e, junto da geração de arquivos, "gere um PDF com a ata e a transcrição desta conversa".
- **Respostas a mensagens, anexos e arquivos gerados:** o servidor monta a citação de uma resposta a partir do próprio
  registro (o cliente não consegue forjá-la). Anexos de texto vão no prompt; PDF, imagem, áudio e vídeo vão como dados em linha
  ao Gemini. O modelo gera arquivos com blocos `<arquivo>`; o bot os converte (PDF a partir de Markdown) e os envia em blocos
  de 32 KiB, e a linha `{{conversa}}` é trocada pela transcrição exata. Detalhes em [`docs/protocol.md`](../protocol.md).
- **Concorrência:** o laço de recepção do bot só lê quadros e entrega cada `BOT_REQ` a um pool de 4 threads; assim,
  perguntas lentas não bloqueiam o bot nem o chat. As respostas seguem com o `req_id` original.
- **Tempos limite:** HTTP do bot: 30 s. Watchdog do servidor: 45 s (rede de segurança caso o bot trave sem responder).
  Handshake: 10 s.
- **Falhas:** timeout, Ollama fora do ar, rede, erro HTTP, modelo ausente, chave recusada, resposta inválida ou vazia
  viram um `BOT_ERR` com um motivo curto em português e o `req_id` do pedido; o turno que falhou **não** entra no
  histórico. O servidor também responde `BOT_ERR` imediatamente se o bot está offline e falha todos os pedidos
  pendentes se o bot cair. Para demonstrar: parar o Ollama, ou usar `--llm-delay` (um atraso maior que o *timeout*
  comporta-se como um timeout).
- **Respostas longas** são truncadas em 16 000 caracteres para caber no limite de 64 KiB do quadro.

**Caminho completo de um pedido ao LLM:**

1. **Cliente:** o usuário digita `@bot pergunta`; `ChatWindow._send` → `ChatConnection.send_text` → thread escritora →
   `Channel.send` (quadro `MSG`, protegido pelo lock do socket e, se houver, pelo TLS).
2. **Servidor:** a thread da sessão lê o quadro, `_dispatch` → `_on_public`. A mensagem começa com `@bot `, então não é
   transmitida: `_bot_request` gera o `req_id`, registra `pending[req_id] = autor` com prazo, ecoa `BOT_REQ` ao autor e
   encaminha `BOT_REQ` ao bot.
3. **Bot:** o laço de recepção lê o quadro e submete `_answer` ao pool. Uma thread *worker* chama
   `llm.ask(usuário, pergunta)`: monta as mensagens (prompt de sistema + histórico do usuário + pergunta), faz o HTTP
   ao Ollama e, se der certo, grava o par no histórico. Envia `BOT_RESP` (ou `BOT_ERR`) com o mesmo `req_id`.
4. **Servidor:** `_on_bot_reply` verifica que quem enviou é o bot, remove o pedido de `pending` e entrega a resposta
   **somente** ao autor. Resposta atrasada ou de pedido já removido é descartada.
5. **Cliente:** a thread receptora emite o sinal, `handle_message` troca a bolha "Pensando…" (ligada ao `req_id`) pela
   resposta, mostrando a pergunta original.

[PREENCHER: tempos de resposta observados com o `llama3.2:3b` na máquina da demonstração, e o que acontece na primeira
pergunta (carga do modelo)]

## 9. Testes e evidências

Execução: `python -m pytest -q`. Resultado na última execução: **690 testes, todos passando** (saída completa em
`docs/captures/pytest.txt`). Os testes do navegador usam o Edge instalado, pelo Playwright, e são ignorados se ele não
existir.

| Arquivo | Testes | O que cobre |
|---------|-------:|-------------|
| `test_protocol.py` | 32 | quadros divididos, colados, cortados e grandes demais; campos inválidos; `HELLO` e `USERS` |
| `test_files.py` | 32 | campos opcionais do envelope, blocos de arquivo, remontagem, limites de memória, nomes seguros |
| `test_routing.py` | 30 | roteamento com sockets falsos: entrada, nomes duplicados, `MSG`, `DM`, fluxo do bot, *timeout*, saída do autor e do bot, desconexões, expulsão |
| `test_server_features.py` | 30 | ids, respostas com citação montada pelo servidor (e privacidade), histórico reenviado ao bot, repasse de arquivos ao bot, a todos ou a uma pessoa (sem chamar o bot) |
| `test_concurrency.py` | 6 | sockets reais: 25 entradas simultâneas, corrida pelo mesmo nome, saída em massa, *broadcasts* sem intercalar, quadros lixo e gigantes |
| `test_client.py` | 15 | conexão, reconexão, login recusado, bolhas, "pensando…" e resposta do bot; janela nova com o mesmo nome recebe o chat de volta; o histórico enviado entra no alto da conversa por hora, com a linha no fim; mensagens reenviadas e a pergunta ao bot no lugar certo; o menu `@` na janela |
| `test_login_dialog.py` | 15 | tela de login só com o nome e o "@" fixo, validação, servidor e TLS vindos da configuração |
| `test_client_features.py` | 27 | respostas, anexos (compartilhar, privado, para o bot), arquivos recebidos, Markdown e layout das bolhas, com servidor e bot reais |
| `test_selection.py` | 13 | seleção de texto nas bolhas: arrastar, duplo clique, várias mensagens, `Ctrl+C`/`Ctrl+A`, realce pintado |
| `test_selectable.py` | 10 | texto selecionável e cópia do texto completo nas tabelas e rótulos do painel do servidor |
| `test_server_gui.py` | 10 | modelos, filtros, painéis ao vivo, expulsão, parar e reiniciar, falha ao iniciar, linha por arquivo |
| `test_bot.py` | 10 | bot real contra o servidor: pool paralelo, fila, erros, bot duplicado, reconexão |
| `test_bot_context.py` | 28 | transcrição (com notas de anexo), contexto do prompt, extração de arquivos, geração de PDF |
| `test_bot_features.py` | 12 | contexto do chat, citação, anexos de entrada e arquivos gerados, pelo servidor real |
| `test_llm.py` | 55 | Gemini, Ollama e API simulados: payload, histórico, anexos, falhas, chaves, fluxo completo com o bot |
| `test_history.py` | 7 | limite de 3 pares, isolamento entre usuários, pares atômicos sob concorrência |
| `test_tls.py` | 12 | TLS ponta a ponta com certificados do `gen_certs.sh`, recusas, bot e cliente gráfico por TLS, estresse |
| `test_wire_visibility.py` | 2 | o que um observador vê no fio, com e sem TLS |
| `test_web_session.py` | 31 | a sessão web contra servidor e bot reais: entrada, mensagens, privadas, respostas, anexos, limites, reconexão e saída |
| `test_web_app.py` | 34 | o aplicativo web de verdade (uvicorn + WebSocket): login, limite de 15 sessões, aba duplicada, *ping*, upload e download, origem e cabeçalhos de segurança, encerramento |
| `test_web_browser.py` | 28 | páginas reais no Edge: conversa entre navegadores, bot, Markdown sem executar HTML, anexos, menu de contexto, recarregar a página sai do chat, e no celular: cabeçalho compacto, gaveta de usuários, altura que acompanha o teclado; selos do `@bot` e do `/enviar-historico` (iguais às regras do Python); o comando; página recarregada ou janela nova recebem as mensagens de volta |
| `test_ban.py` | 13 | expulsar bane o nome (qualquer caixa, sobrevive à reinicialização): o cliente não reconecta e volta ao login com "Usuário banido do servidor" (Qt, sessão web e navegador), e o nome banido é recusado |
| `test_restart.py` | 8 | parar e iniciar o servidor mantém o histórico, quem já recebeu o histórico, as citações de respostas e os banimentos; o banco só é recriado quando o programa abre |
| `test_web_menu.py` | 10 | a página no navegador: o histórico vai para o alto e a linha para o fim; a página que volta mostra tudo na ordem em que aconteceu; o menu `/` e `@` (setas, Enter, Tab, clique, Esc, filtro, as mesmas regras do Python, o celular) |
| `test_config.py`, `test_launcher.py` | 28 | configuração (inclusive `[storage]`), `.env` e o *launcher* (`python -m chatly --web`, `python -m chatly` e a demonstração), com suas opções |
| `test_queue_manager.py` | 18 | a fila e o SQLite: numeração, leituras que esperam a gravação, audiência, banco apagado e recriado a cada início, gravação ao parar, 800 gravações de 8 threads |
| `test_server_history.py` | 25 | `/enviar-historico` (alvo, uma vez, erros, só o público de antes da entrada, a linha para todos), hora do servidor, nome reconhecido (janela nova, maiúsculas, bot, privadas), `since`, reenvio sem intercalar nem repetir e a retenção de mensagens ao vivo |
| `test_resume.py` | 3 | cliente real por sockets reais: reconexão pede só o que perdeu; janela nova com o mesmo nome recebe o chat; primeira conexão não recebe nada |
| `test_commands.py` | 59 | a gramática do comando, as regras dos selos e as do menu (o que se digita, quem aparece, o que a escolha insere) |
| `test_chat_input.py` | 23 | o campo do Qt: os selos ficam exatamente sobre o texto desenhado (medido numa renderização real, o que pega o desvio causado pela margem do campo); o menu de sugestões (abre com `/` e `@`, filtra, setas dão a volta, Enter/Tab/clique escolhem, Esc fecha, enviar com o menu fechado) |
| `test_server_clients.py` | 29 | os botões da janela do servidor: "Conectar novo usuário" (outro processo, sem janela de console, termina com a janela); "Iniciar bot" e "Iniciar web" (saída nos eventos, caixa de mensagem se pararem com erro, independentes, encerrados e **retomados** quando o servidor é parado e iniciado de novo); as linhas de comando |
| `test_build.py` | 34 | a receita do build (pacote `.zip` com `chatly.exe` sem console e `chatly-console.exe`), os arquivos ao lado do executável, o programa compilado abrindo só a janela do servidor (e o *launcher* só se pedido), processos auxiliares sem janela e com a saída lida por pipe em UTF-8 e linha a linha, fluxos padrão de um programa sem console, a pasta `assets/` e o encerramento de toda a árvore de processos |

**Checklist da demonstração** (`python run_demo.py` sobe tudo e imprime o roteiro; `python -m chatly` sobe só servidor e bot):

| Item | Evidência |
|------|-----------|
| 3 humanos e o bot no painel de participantes | [PREENCHER: vídeo/captura] |
| mensagens públicas e privada | [PREENCHER] |
| `@bot` com os demais conversando | [PREENCHER]; `test_slow_llm_does_not_block_the_receiver_or_the_chat` |
| pergunta de acompanhamento com contexto | [PREENCHER]; `test_follow_up_carries_previous_turns` |
| contexto separado entre usuários | [PREENCHER]; `test_other_users_do_not_see_the_context` |
| desconexão de um cliente | [PREENCHER]; `test_abrupt_disconnect_updates_everyone` |
| falha do LLM e `BOT_ERR` | [PREENCHER]; `test_llm_failure_becomes_bot_err_with_the_same_req_id` |
| Wireshark: texto claro versus TLS | [PREENCHER: capturas em `docs/captures/`] |

## 10. Limitações

- Sem autenticação: quem alcança a porta escolhe um nome livre; certificados são de teste.
- Envio bloqueante: um cliente que para de ler pode atrasar os *broadcasts* para os demais (uma fila de saída por
  sessão resolveria).
- Histórico do bot em memória, limitado a 3 pares por usuário; pedidos em andamento se perdem se o bot cair (o autor
  recebe `BOT_ERR`).
- Um bot por servidor; o bot só responde a `@bot` e não lê a conversa pública.
- O histórico é do programa em execução: o banco é recriado quando ele abre, não é criptografado e reconhece **nomes**, não
  pessoas (sem senha, quem digita o nome de alguém desconectado recebe as mensagens dele). Arquivos não são guardados.
- Em soquetes TLS não se usa *timeout* após o handshake (veja a seção 4).
- Não foi possível validar, neste rascunho, a execução com um modelo real do Ollama nem as capturas do Wireshark.
