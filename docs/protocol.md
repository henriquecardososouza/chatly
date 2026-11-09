# Protocolo de aplicação do Chatly

Versão do protocolo: **1**. Implementação de referência: [`common/protocol.py`](../common/protocol.py) (formato) e
[`common/netio.py`](../common/netio.py) (leitura e escrita no socket). O roteamento está em
[`server/core.py`](../server/core.py).

O protocolo roda sobre uma conexão TCP, com ou sem TLS. A criptografia é transparente para o protocolo: os mesmos
quadros trafegam dentro do canal TLS (veja o README).

## 1. Enquadramento (framing)

TCP é um fluxo de bytes: um `recv()` pode devolver metade de uma mensagem ou várias mensagens coladas. Por isso cada
mensagem é enviada como um **quadro**:

```
+----------------------+--------------------------------+
| comprimento (4 bytes)| corpo (comprimento bytes)      |
| inteiro sem sinal,   | JSON em UTF-8                  |
| big-endian (">I")    |                                |
+----------------------+--------------------------------+
```

- O receptor lê exatamente 4 bytes, interpreta o comprimento `n` e lê exatamente `n` bytes (`recv_exact`).
- Tamanho máximo do corpo: **64 KiB (65 536 bytes)**. O limite é verificado **antes** de ler o corpo, então um
  comprimento absurdo não faz o receptor alocar memória.
- Quadro maior que o limite, corpo que não é JSON UTF-8 válido, objeto fora do esquema, tipo desconhecido ou versão
  diferente de `1` são erros de protocolo: o servidor tenta enviar um `ERROR` e **derruba a conexão**.
- Fim da conexão no meio de um quadro é tratado como desconexão.
- Escritas são serializadas por um **lock por socket**, para que quadros de threads diferentes nunca se misturem.

## 2. Envelope

Todo quadro contém um objeto JSON com exatamente estes campos:

| Campo     | Tipo           | Descrição                                                                      |
|-----------|----------------|--------------------------------------------------------------------------------|
| `v`       | inteiro        | versão do protocolo (`1`)                                                      |
| `type`    | texto          | tipo da mensagem (seção 3)                                                     |
| `req_id`  | texto ou nulo  | correlaciona pergunta e resposta do bot; gerado pelo servidor                  |
| `from`    | texto          | nome do remetente (`server` para mensagens do sistema)                         |
| `to`      | texto ou nulo  | destinatário; `null` significa todos                                           |
| `content` | texto          | conteúdo                                                                       |
| `ts`      | número         | instante Unix em segundos, definido por quem enviou                            |

Exemplo (mensagem pública):

```json
{"v":1,"type":"MSG","req_id":null,"from":"alice","to":null,"content":"Olá, pessoal!","ts":1764750000.123}
```

### Campos opcionais (extensão)

Estes campos só aparecem no quadro quando têm valor, então os quadros acima continuam idênticos. Um receptor que não os
conheça pode ignorá-los.

| Campo      | Tipo                       | Descrição                                                                                   |
|------------|----------------------------|---------------------------------------------------------------------------------------------|
| `id`       | texto (até 64)             | identificador da mensagem (`MSG`, `DM`, `BOT_RESP`), atribuído pelo servidor; em `FILE`, o identificador do arquivo, escolhido por quem envia |
| `reply_to` | texto                      | `id` da mensagem que está sendo respondida                                                  |
| `quote`    | `{"from", "content"}`      | trecho da mensagem respondida, **montado pelo servidor** (o campo enviado pelo cliente é descartado) |
| `files`    | lista de até 5 `{"id", "name", "size", "mime"}` | arquivos que acompanham uma `MSG` ou `DM` (compartilhados com pessoas), uma pergunta ao bot (`BOT_REQ`) ou uma resposta do bot (`BOT_RESP`) |
| `file`     | `{"name", "size", "mime", "index", "total"}` | metadados do bloco, em quadros `FILE`                                          |

Limites validados em todo quadro recebido: arquivo de 1 byte a 10 MiB, nome de até 120 caracteres, no máximo 5 arquivos por
mensagem e `total` igual ao número de blocos de 32 KiB que o `size` exige.

Nomes de usuário: de 1 a 32 caracteres entre letras ASCII, dígitos, `_`, `.` e `-`. O nome `server` é reservado. A
comparação de nomes ignora maiúsculas e minúsculas (`Alice` e `alice` não podem coexistir).

## 3. Tipos de mensagem

| Tipo       | Direção                                  | Finalidade                                                                    |
|------------|------------------------------------------|-------------------------------------------------------------------------------|
| `HELLO`    | cliente → servidor                       | primeira mensagem; `content` = `{"name": "...", "role": "human"\|"bot"}` (e, ao reconectar, `"since"`: seção 8) |
| `WELCOME`  | servidor → cliente                       | handshake aceito                                                              |
| `ERROR`    | servidor → cliente                       | handshake recusado ou erro de uso/protocolo (texto em português)              |
| `USERS`    | servidor → todos                         | lista de participantes: `[{"name": "...", "role": "..."}]`                    |
| `MSG`      | cliente → servidor → todos               | mensagem pública (também usada pelo servidor para avisos do sistema)          |
| `DM`       | cliente → servidor → um                  | mensagem privada                                                              |
| `BOT_REQ`  | servidor → bot **e** servidor → autor    | pergunta ao bot (veja a seção 5 sobre o eco para o autor)                     |
| `BOT_RESP` | bot → servidor → autor da pergunta       | resposta do bot; entregue **somente** ao autor                                |
| `BOT_ERR`  | bot ou servidor → autor da pergunta      | falha ou timeout do LLM                                                       |
| `FILE`     | cliente → servidor → todos, uma pessoa ou o bot; bot → servidor → autor | um bloco de um arquivo, em base64 (seção 6) |
| `LEAVE`    | cliente → servidor                       | desconexão voluntária                                                         |

## 4. Fluxo de uma sessão

```
cliente                                   servidor
   |------------- HELLO {name, role} ------->|  valida nome/papel, registra sob lock
   |<------------ WELCOME -------------------|  (ou ERROR + fechamento da conexão)
   |<------------ USERS (para todos) --------|  a cada entrada ou saída
   |<------------ MSG de "server" -----------|  "alice entrou no chat"
   |                  ...                    |
   |------------- MSG / DM ----------------->|  roteia
   |------------- LEAVE -------------------->|  remove, avisa os demais, fecha
```

**Handshake.** O servidor espera o `HELLO` por no máximo 10 s. Recusas (resposta `ERROR` e fechamento): primeira
mensagem diferente de `HELLO`, nome ou papel inválido, nome já em uso (sem diferenciar maiúsculas), nome reservado ao
bot, mais de um bot conectado, ou bot com nome diferente do configurado (`bot.name`, padrão `bot`).

**Entrada e saída.** Depois de `WELCOME`, o servidor envia `USERS` a todos e um `MSG` de `server` ("fulano entrou no
chat" / "fulano saiu do chat"). Isso acontece também quando a conexão cai sem `LEAVE`. Os envios de `USERS` são
serializados por um lock próprio: sem isso, duas saídas simultâneas poderiam entregar as listas fora de ordem e deixar
um cliente com a lista antiga.

**Nome já conhecido.** Se o nome é de alguém que já esteve neste chat (nesta sessão do servidor), o servidor devolve o que
essa pessoa recebeu; veja a seção 8.

**Mensagem pública (`MSG`).** O servidor ignora mensagens só com espaços, **sobrescreve** `from` com o nome da sessão
(o cliente não consegue se passar por outro), zera `to` e `req_id` e entrega a **todos, inclusive ao remetente** (o
remetente exibe a própria mensagem quando ela volta, o que garante a mesma ordem para todos). O servidor
carimba o `ts` com o seu relógio (veja a seção 8).

**Mensagem privada (`DM`).** `to` é obrigatório. Vai para o destinatário e uma cópia volta ao remetente. Erros (`ERROR`,
conexão mantida): sem destinatário, usuário offline, ou destinatário igual ao bot (o bot só é acessado por `@bot`).

**Identificadores.** O servidor atribui um `id` a toda `MSG` (inclusive aos avisos do sistema), `DM` e `BOT_RESP`, e guarda
as últimas 5 000 em um registro limitado. Esse registro serve às respostas (abaixo) e ao histórico entregue ao bot (seção 5).

**Respostas (`reply_to`).** Um cliente responde a uma mensagem enviando o `id` dela em `reply_to`. O servidor procura a
original no próprio registro e anexa `quote` com o autor e um trecho de até 200 caracteres; o `quote` enviado pelo cliente é
sempre descartado, então ninguém consegue atribuir uma frase a outra pessoa. A mensagem só pode citar o que quem responde
pôde ver, e **o que foi privado não vira público**:

| A mensagem original é…             | Pode ser citada em…                                                  |
|------------------------------------|----------------------------------------------------------------------|
| pública                            | mensagem pública, `DM` ou pergunta ao bot                            |
| uma `DM` entre duas pessoas        | `DM` entre as mesmas duas pessoas, ou pergunta ao bot de uma delas   |
| resposta privada do bot (`BOT_RESP`) | pergunta ao bot de quem a recebeu                                  |

Se o `reply_to` for desconhecido, expirado ou não puder ser citado, a mensagem é entregue normalmente, sem `quote`, e o
servidor registra um aviso.

**Erros após o handshake.** `ERROR` com texto explicativo e a conexão continua, exceto em erro de quadro/esquema
(conexão derrubada) e em expulsão pelo servidor: o servidor **bane o nome** até o programa ser aberto de novo, manda `ERROR`
"Usuário banido do servidor" e fecha. Esse texto (`BANNED` em `common/protocol.py`) é parte do protocolo: o cliente que o recebe,
ou que o recebe como resposta a um `HELLO`, **não reconecta** e volta ao login com esse motivo. A recusa vale para o nome em
qualquer caixa e sobrevive a parar e iniciar o servidor.

## 5. Bot

O bot é um participante comum: conecta por socket, envia `HELLO {"name": "bot", "role": "bot"}` e recebe `BOT_REQ`.

```
alice            servidor                          bot             LLM
  |-- MSG "@bot pergunta" ->|                       |               |
  |                         | gera req_id, guarda   |               |
  |                         | pending[req_id]=alice |               |
  |<-- BOT_REQ (eco) -------|-- BOT_REQ ----------->|               |
  |   (alice mostra         |                       |-- HTTP ------>|
  |    "pensando…")         |                       |<-- resposta --|
  |<-- BOT_RESP ------------|<-- BOT_RESP ----------|               |
  |   (mesmo req_id)        | remove de pending     |               |
```

1. **Gatilho.** Uma `MSG` de um humano cujo `content` começa com `@bot ` (nome do bot + espaço, sensível a
   maiúsculas) **não é transmitida**. **Só a menção explícita chama o bot**: uma `MSG` com anexos e sem `@bot ` apenas
   compartilha os arquivos com as pessoas (seção 6). Pergunta vazia e sem anexos gera `ERROR`; `@bot ` com anexos e
   nenhum outro texto é válido. `@bot` sem espaço é texto comum.
2. **Registro.** O servidor gera um `req_id` (8 caracteres hexadecimais) e guarda `pending[req_id] = autor`, com um
   prazo (45 s por padrão, `server.bot_timeout`).
3. **Encaminhamento.** `BOT_REQ`: `from` = autor, `to` = nome do bot, `req_id` preenchido, `content` = pergunta (sem o
   prefixo `@bot`).
4. **Eco para o autor (extensão deste projeto).** O mesmo `BOT_REQ` também é enviado ao autor. Assim o cliente descobre
   o `req_id`, mostra a própria pergunta e liga o indicador "pensando…" a esse identificador. O cliente nunca envia
   `BOT_REQ`.
5. **Resposta.** O bot envia `BOT_RESP` com o mesmo `req_id`. O servidor remove a entrada de `pending` e entrega
   **somente ao autor**, com `from` = nome do bot e `to` = autor. O cliente associa a resposta à pergunta pelo `req_id`.
6. **Correlação.** Várias perguntas podem estar em andamento ao mesmo tempo (o bot tem um pool de threads); as respostas
   podem chegar em qualquer ordem e cada uma volta ao autor certo.

7. **Citação e anexos no pedido.** Se a pergunta tinha `reply_to`, o `BOT_REQ` leva o `quote` montado pelo servidor; se
   tinha `files`, o `BOT_REQ` os lista (os blocos já chegaram ao bot, seção 6).

### Contexto da conversa

Para responder a perguntas como "resuma a conversa da última hora", o bot precisa conhecer o chat. Ele não pede isso a
ninguém: como participante, **já recebe todas as `MSG` públicas** e monta uma transcrição datada (`[06/11/2026 14:03]
alice: …`). Para que o contexto sobreviva a reinícios, o servidor, logo depois de aceitar um bot, **reenvia a ele as últimas
2 000 mensagens públicas** como `MSG` comuns, com o `id` e o `ts` originais (o bot descarta repetidos pelo `id` e ordena
por `ts`). Uma mensagem com arquivos entra na transcrição com o texto seguido de `[anexo: nome]`; também é assim que ela
aparece em citações (`quote`).

O que **não** entra na transcrição: mensagens privadas (`DM`), porque o servidor nunca as entrega ao bot, e as perguntas e
respostas que outros usuários trocaram com o bot, que são privadas de cada um. A cada pergunta, o bot envia ao modelo a
transcrição (até `bot.context_chars` caracteres, descartando as mais antigas), a data e hora atuais, quem está perguntando e
quem está online. Isso significa que **o conteúdo do chat público é enviado ao serviço do LLM** (por exemplo, ao Google,
no caso do Gemini).

### Arquivos gerados pelo bot

O modelo escreve `<arquivo nome="ata.pdf"> …Markdown… </arquivo>` dentro da resposta. O bot tira esses blocos do texto,
transforma cada um em arquivo (`.pdf` é gerado a partir do Markdown; `.md`, `.txt`, `.csv`, `.json`, `.html` e código são
gravados como estão; qualquer outra extensão ganha `.txt`, e nenhum executável sai do bot) e os envia como `FILE` antes do
`BOT_RESP`, que lista os arquivos em `files`. Dentro de um arquivo, a linha `{{conversa}}` é trocada pela transcrição
exata do chat, o que dá atas fiéis sem depender de o modelo copiar as mensagens. Se um arquivo falhar, a resposta de texto
é entregue com um aviso. O texto mostrado no chat é limitado a 16 000 caracteres; os arquivos não.

### Falhas do bot (`BOT_ERR`)

| Situação                                         | Origem   | `from`   | `req_id` |
|--------------------------------------------------|----------|----------|----------|
| Bot offline quando alguém pergunta               | servidor | `server` | `null`   |
| Falha ao entregar a pergunta ao bot              | servidor | `server` | do pedido |
| Bot não respondeu dentro do prazo (watchdog)     | servidor | `server` | do pedido |
| Bot desconectou com pedidos pendentes            | servidor | `server` | do pedido |
| LLM com erro, timeout HTTP, Ollama fora do ar…   | bot      | nome do bot | do pedido |

Regras de limpeza: se o **autor sai**, seus pedidos pendentes são descartados; uma resposta que chegue depois do prazo
ou de um pedido removido é **descartada** (registrada como evento de aviso). Somente a sessão do bot pode enviar
`BOT_RESP`/`BOT_ERR`; de qualquer outra sessão, recebe `ERROR`. O bot não grava no histórico um turno que falhou.

## 6. Transferência de arquivos (`FILE`)

O quadro é limitado a 64 KiB, então um arquivo viaja em **blocos de 32 KiB em base64**, cada um em um quadro `FILE`:
`id` identifica o arquivo, `content` é o bloco e `file` repete `name`, `size`, `mime` e traz `index` e `total`. O
servidor **não guarda arquivos**: ele só repassa os blocos.

**Destino de um envio.** O campo `to` dos blocos que um cliente envia diz para onde o arquivo vai, e a mensagem que o
acompanha tem de ser do mesmo tipo:

| `to` dos blocos     | O arquivo vai para…                              | Mensagem que o referencia                  | O bot é chamado? |
|---------------------|--------------------------------------------------|--------------------------------------------|------------------|
| nulo                | **todos** os participantes, menos o remetente e o bot | `MSG` pública sem `@bot ` (pode ter texto vazio) | **não**          |
| nome de uma pessoa  | somente essa pessoa                              | `DM` para essa pessoa                      | não              |
| nome do bot         | somente o bot                                    | `MSG` que começa com `@bot `               | sim              |

```
alice                        servidor                         bob / carol                    bot
  |-- FILE (to=null) ------------>|-- FILE (from=alice) ------------>|                          |   compartilhar
  |-- MSG "segue a ata" files ->  |-- MSG files ------------------->|-------------------------->|   (o bot só recebe a MSG)
  |-- FILE (to="bot") ----------->|-------------------------------------------------- FILE --->|   perguntar
  |-- MSG "@bot…" files --------->|-- BOT_REQ files ---------------------------------------->|
```

**Do cliente a pessoas ou ao bot.** Os blocos são enviados antes da mensagem que os cita; como TCP preserva a ordem e
a sessão do cliente é atendida por uma só thread, cada destinatário recebe os arquivos completos antes da mensagem. Os
destinatários são fixados no primeiro bloco: quem entra no meio de uma transferência não recebe um arquivo pela
metade (a mensagem aparece para ele com o arquivo indisponível). O servidor valida cada bloco (ordem, metadados
idênticos aos do bloco 0, no máximo 10 transferências simultâneas por cliente) e só aceita uma mensagem cujos anexos
tenham chegado inteiros **ao destino dessa mensagem**, e uma única vez cada: anexos enviados ao bot não podem ser usados
em mensagem pública, e vice-versa. Recusas (`ERROR` uma única vez por arquivo; o restante dos blocos é ignorado): bot
offline (envio ao bot), pessoa offline ou o próprio remetente (envio privado), bloco fora de ordem, transferência
repetida ou arquivos demais. Compartilhar com todos não exige o bot e funciona com o chat vazio. O bot, como participante,
recebe a `MSG` com `files` e anota na transcrição `[anexo: nome]`, mas nunca recebe os blocos de arquivos que não foram
enviados a ele.

**Do bot ao autor.** O bot envia os blocos com `to` = autor e o `req_id` do pedido, antes do `BOT_RESP`. O servidor só os
repassa se existir um pedido pendente desse autor com esse `req_id`; caso contrário descarta. No `BOT_RESP`, ele mantém em
`files` apenas os arquivos que realmente chegaram inteiros.

**Limites de memória.** Quem remonta arquivos (cliente e bot) guarda no máximo 40 MiB entre arquivos em andamento e
concluídos ainda não usados, e descarta qualquer um não reivindicado em 5 minutos. O painel de mensagens do servidor mostra
**uma linha por arquivo** (por exemplo, `ata.txt (96 KB)`), não uma por bloco.

## 7. Resumo das validações do servidor

- Quadro > 64 KiB, JSON inválido, campos com tipo errado, `v` ≠ 1 ou `type` desconhecido: conexão derrubada.
- `HELLO` inválido (nome ou papel) ou com nome em uso: `ERROR` e conexão fechada. Sem `HELLO` em 10 s: conexão fechada.
- Tipos que o cliente não deve enviar (`WELCOME`, `USERS`, `BOT_REQ`, `ERROR`, um segundo `HELLO`…): `ERROR`,
  conexão mantida.
- O campo `from` é sempre reescrito pelo servidor com o nome autenticado da sessão.

## 8. Histórico, reconhecimento do nome e `/enviar-historico`

O servidor guarda toda mensagem entregue em um banco SQLite (o *gerenciador de fila*, veja
[`historico.md`](historico.md)). O banco é apagado e recriado quando o **programa** é aberto (parar e iniciar o servidor de novo na
janela mantém tudo), então "histórico" significa o desta sessão do programa. Nada disso cria tipos novos: o que sai do banco são as próprias mensagens (mesmos campos, mesmo `id`,
mesmo `ts` e mesmo `quote` de quando foram ditas), reenviadas a quem tem direito a elas.

**Quem recebe o quê.** Uma mensagem pública é de todos; uma `DM` só das duas pessoas; uma pergunta ao bot e a resposta dele
(`BOT_REQ`, `BOT_RESP`, `BOT_ERR`), só de quem perguntou. Nada privado vai a outra pessoa.

**Reconhecimento do nome (`HELLO`).** Digitar de novo um nome que o servidor já viu (sem diferenciar maiúsculas), em uma
janela nova ou antiga, devolve o que essa pessoa recebeu, logo depois do `WELCOME` e antes dos avisos de entrada:

| `HELLO`                          | Quando                                  | O servidor envia                                                                                  |
|----------------------------------|-----------------------------------------|---------------------------------------------------------------------------------------------------|
| sem `since`                      | janela nova (ou aba recarregada)        | tudo que a pessoa tinha direito a ver desde que entrou pela primeira vez (ou desde o início do chat, se ela já recebeu o histórico anterior): o chat público, suas `DM` e suas conversas com o bot |
| `"since": <ts>`                  | o mesmo cliente reconectando após uma queda | só o que veio depois de `ts` (o `ts` da última mensagem que ele viu, no relógio do servidor)    |

Um nome nunca visto não recebe nada (a pessoa nova usa `/enviar-historico`). Uma pergunta ao bot que ficou sem resposta
não é reenviada (ficaria "pensando…" para sempre). O cliente envia `since` sozinho ao reconectar (`client/netclient.py`);
os clientes que não o conhecem simplesmente não o enviam.

**Enquadramento do reenvio.** As mensagens reenviadas vêm como foram ditas, sem cabeçalho: o cliente as coloca **onde a hora
delas manda** (veja abaixo). Depois do último reenvio o servidor manda um único aviso (`MSG` de `server`, sem `id`, só para essa
pessoa, nunca guardado nem transmitido): "Bem-vindo(a) de volta, ana! Conversa recuperada (12 mensagens)." ou, para quem só
reconectou, "Conexão restabelecida: mensagens perdidas recuperadas (3 mensagens)." Durante o reenvio, o que chega ao vivo fica
retido e sai depois dele, sem repetir o que o reenvio já entregou (confere-se pelo `id`).

**A hora do servidor.** O servidor carimba `ts` com o **seu relógio** em toda `MSG`, `DM` e `BOT_RESP` que roteia (o `ts` que o
cliente enviou é descartado, como o `from` e o `id`). Os clientes mantêm as mensagens em ordem de `ts`: uma mensagem nova é a
mais recente e vai para o fim; uma reenviada é mais velha e entra entre as antigas. Por isso o relógio de cada máquina não
influi na ordem, nem no `since` (que é um `ts` do servidor). Anexos voltam só como metadados: os clientes os mostram como indisponíveis, porque o servidor nunca guarda
arquivos (seção 6).

**`/enviar-historico @nome`.** É uma `MSG` pública comum, mas o servidor a reconhece, **não a transmite** e a executa:

- envia à pessoa indicada todas as mensagens **públicas** de antes da entrada dela (as mais recentes, até 5 000), que o cliente
  coloca no alto da conversa por hora;
- transmite a **todos** uma linha do sistema, guardada como as outras mensagens públicas: "ana enviou o histórico da conversa
  para bia" (um `MSG` de `server`, com `id`). Chega ao destinatário depois do histórico;
- cada pessoa recebe esse histórico uma única vez; depois dele, ao reentrar com o mesmo nome, ela recebe também o que veio
  antes da sua primeira entrada.

Erros (`ERROR`, conexão mantida): sem argumento ou com argumentos demais ("Uso: /enviar-historico @usuário"), nome
inválido, usuário offline, alvo é o bot, ou a pessoa já recebeu o histórico. Se não houve nada antes da entrada dela, quem
enviou recebe só um aviso ("Não há mensagens anteriores à entrada de @nome.") e ninguém vê a linha. Só vale em `MSG` sem anexos; dentro de uma `DM`, o texto é uma mensagem como outra qualquer. Os clientes sempre
enviam o comando como `MSG`, mesmo numa conversa privada. A gramática (`common/commands.py`) é `/enviar-historico` no início,
um espaço e `@nome` (o `@` é opcional ao enviar; o nome segue a regra da seção 2).
