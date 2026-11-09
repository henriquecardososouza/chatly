# Histórico, fila de mensagens e reconexão

O servidor tem um **gerenciador de fila** (`server/queue_manager.py`) que fica no ar junto com ele e guarda o que foi dito
durante a sessão. Ele sustenta duas funções:

- **`/enviar-historico @nome`**: quem entra depois recebe tudo o que foi dito antes.
- **Reconhecimento do nome**: se a janela é fechada ou a página recarregada, digitar o mesmo nome de novo, em uma janela
  nova ou antiga, traz de volta as mensagens que a pessoa tinha recebido.

## Como usar

**Enviar o histórico a quem entrou.** Em qualquer chat (Qt ou web), escreva:

```
/enviar-historico @ana
```

Dica: ao digitar `/` abre-se um menu com o comando e, depois, com as pessoas (`@`); veja "O menu de sugestões" abaixo.

O comando e o nome ganham selos coloridos enquanto você digita (o comando em azul, o `@nome` em amarelo, como o `@bot`). O
comando não aparece no chat: o servidor o executa. A `ana` recebe todas as mensagens **públicas** de antes da entrada dela, e
elas aparecem **no alto da conversa, em ordem de hora**, como se ela estivesse lá desde o começo (acima do "ana entrou no
chat"). Todos veem, no ponto em que aconteceu, uma linha como a do WhatsApp:

```
você enviou o histórico da conversa para ana      (para os outros: "bia enviou o histórico da conversa para ana")
```

Mensagens privadas e conversas com o bot **nunca** entram. Cada pessoa recebe o histórico uma vez (as demais tentativas
respondem que ela já o recebeu) e o limite é de 5 000 mensagens, as mais recentes. Como essa linha é uma mensagem pública
guardada como as outras, ela também aparece no histórico de quem entrar depois.

**Voltar ao chat.** Feche a janela (ou recarregue a página) e entre de novo com o **mesmo nome**:

```
… as mensagens públicas desde que ela entrou, as privadas dela e as conversas dela com o bot, cada uma no seu lugar …
Bem-vindo(a) de volta, ana! Conversa recuperada (12 mensagens).      (no fim da tela, ao vivo)
```

O nome é reconhecido sem diferenciar maiúsculas. Quem ainda está conectado com aquele nome continua barrando o uso dele
("já está em uso"): a recuperação vale para quem **volta**, não para tomar o lugar de alguém. Uma queda de rede com a janela
aberta é tratada de forma diferente: o cliente reconecta sozinho e pede só o que perdeu (`since`), sem repetir o que já está
na tela.

## O menu de sugestões

Ao digitar `/` ou `@` abre-se um menu acima do campo de texto (como no prompt do Claude Code):

| Você digita | O menu mostra |
|-------------|---------------|
| `/` no começo da mensagem | os comandos (hoje, `/enviar-historico`, com a explicação ao lado) |
| `@` no começo de uma palavra | as pessoas online, o bot primeiro, depois por nome; filtra enquanto você digita (nomes que começam com o texto, depois os que o contêm) |

**↑/↓** movem a seleção (dando a volta no fim da lista), **Enter** ou **Tab** escolhem, o clique também, e **Esc** fecha só o
menu. Com o menu fechado, Enter envia a mensagem. Escolher `/enviar-historico` deixa `/enviar-historico @` e abre a lista de
pessoas; escolher uma pessoa insere `@nome ` com um espaço (o que fecha o menu). Se o texto digitado já é o nome completo, o
primeiro Enter só o completa com o espaço, e o seguinte envia. As regras (`common/commands.py`: `find_completion`,
`mention_options`, `apply_completion`) são as mesmas no Qt e na web, e os testes comparam os dois.

## A hora do servidor e a ordem da conversa

O servidor carimba toda mensagem que roteia com o **próprio relógio** (antes valia o do remetente). Os clientes ordenam por
essa hora: o que chega ao vivo é sempre o mais novo e vai para o fim; o que o servidor reenvia (o histórico, ou o que a pessoa
tinha antes) é mais velho e entra entre as mensagens antigas. Linhas locais do cliente (erros, "Reconectado") não participam
da ordenação. Uma pergunta ao bot reenviada leva consigo o indicador "pensando…" e a resposta, logo abaixo dela.

## Expulsar é banir o nome

O botão **Expulsar** da janela do servidor desconecta a pessoa e **bane o nome** (sem diferenciar maiúsculas) até o programa
ser aberto de novo; o banimento fica junto das mensagens (tabela `banned`) e também sobrevive a parar e iniciar o servidor.
O servidor manda à pessoa o `ERROR` "Usuário banido do servidor" e fecha a conexão; o cliente, em vez de reconectar sozinho,
**volta à tela de login** (no Qt e na web) mostrando esse motivo, e quem tentar entrar de novo com o nome banido recebe a
mesma recusa ("Usuário banido do servidor"). Outros nomes entram normalmente. Não há, na janela, um botão para desbanir.

## O gerenciador de fila

```
threads das conexões ──put()──> fila (queue.Queue) ──> thread "queue-manager" ──> SQLite (data/chatly.db)
                                                                 ▲
leituras (histórico, reconhecimento) ── esperam a fila esvaziar ─┘
```

- As threads que roteiam mensagens **nunca tocam no banco**: entregam a mensagem à fila (`put`), que lhe dá um número de
  sequência e retorna na hora. Uma thread própria grava em lotes de até 200 por transação.
- Antes de qualquer leitura, o gerenciador espera a fila esvaziar, então a leitura sempre vê tudo o que foi guardado antes
  dela.
- Uma falha de gravação (disco cheio, por exemplo) é registrada nos eventos uma vez e não derruba o chat: o histórico
  apenas para de crescer.
- Ao parar o servidor, o que ainda estava na fila é gravado antes de fechar o banco.

**O banco é da sessão do programa.** Quando o programa é aberto (no primeiro início do servidor), o arquivo da execução
anterior (e seus `-wal`/`-shm`) é **apagado** e um novo é criado. **Parar e iniciar o servidor de novo na mesma janela não é
uma nova sessão**: o mesmo gerenciador de fila continua, então o histórico, os membros (e quem já recebeu o histórico) e os
nomes banidos sobrevivem à reinicialização, e quem entra de novo com o mesmo nome recebe o que tinha recebido. O servidor
também retoma, como seu registro, o chat público da sessão (as respostas a mensagens de antes da reinicialização continuam
citando a original, e o bot recebe o contexto de volta). O arquivo fica em `data/chatly.db` (`[storage] path` no
`config.toml`; caminho relativo vale a partir da pasta do `config.toml`) e permanece depois que o programa fecha, para quem
quiser inspecioná-lo, até a próxima vez que o programa for aberto. No Windows, se outro servidor estiver usando o mesmo arquivo, o início falha com a mensagem do sistema
operacional em vez de apagar o banco dele. Sem caminho (testes), tudo fica em memória.

| Tabela     | Conteúdo                                                                                                         |
|------------|------------------------------------------------------------------------------------------------------------------|
| `messages` | `seq`, `ts`, `type`, `sender`, `req_id`, `audience` (nulo = público; `\|ana\|rui\|` = só eles) e `body` (o JSON do protocolo) |
| `members`  | `key` (o nome em minúsculas), `name`, `first_seq` (a sequência em que entrou), `history_sent`, `joined_at`        |

Guarda-se: mensagens públicas (inclusive os avisos de entrada e saída), `DM`, `BOT_REQ`/`BOT_RESP`/`BOT_ERR`. Não se guarda:
arquivos (o servidor só os repassa), `USERS`, `ERROR` e os avisos de uma pessoa só. Quem consegue ler o arquivo lê as
conversas privadas: ele fica na máquina do servidor, sem criptografia, e some no próximo início.

## Por que o reenvio não se mistura com o chat ao vivo

Enquanto o servidor reenvia o histórico a alguém, o que chega ao vivo para essa pessoa fica retido (`ClientSession.hold`) e
sai logo depois, sem repetir o que o reenvio já entregou (conferido pelo `id`). Assim o histórico chega inteiro, em ordem e
sem duplicatas, mesmo com o chat movimentado (há um teste com 400 mensagens antigas e outras chegando ao mesmo tempo).

## Limites e escolhas

- Anexos voltam só como nome e tamanho, marcados como indisponíveis; os arquivos não são guardados.
- Se o cliente estiver lendo mais acima, as mensagens que entram acima da tela empurram o conteúdo para baixo (quem está no
  fim da conversa é levado ao fim).
- Uma pergunta ao bot que não chegou a ser respondida não é reenviada.
- O protocolo completo está em [`protocol.md`](protocol.md), seção 8.
