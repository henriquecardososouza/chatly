# Interface web

Módulo opcional (fora do enunciado) que deixa qualquer navegador da rede usar o chat. Para cada aba aberta ele cria **um
cliente de chat próprio** no servidor, falando exatamente o mesmo protocolo e o mesmo TLS do cliente Qt, e desenha a
conversa na página. O servidor e o bot não sabem que existe uma interface web: para eles, cada aba é só mais um participante
humano.

```
navegador ──HTTP/WebSocket──> python -m web ──TCP (+TLS)──> servidor ──> bot ──> LLM
(uma aba)   (porta 9000)      (um NetClient por aba)        (porta 5050)
```

## Como usar

```bash
python -m chatly --web            # servidor + bot + interface web
python -m web                     # só a interface web, para um servidor que já esteja rodando
chatly.exe --web                  # o mesmo, no programa compilado
```

Ou, com a janela do servidor aberta, o botão **Iniciar web** (vira **Parar web**): ele inicia a interface web em outro
processo, sem janela de console, e mostra o endereço no painel de eventos. Se ela não subir (a porta ocupada, por exemplo), uma
caixa de mensagem mostra o motivo. Ela é encerrada junto com o servidor.

Abra `http://<IP desta máquina>:9000` em qualquer dispositivo da rede (o terminal, ou o painel de eventos, mostra o endereço). Configuração em `[web]`
no `config.toml`, com sobrescrita por `--web-host`, `--web-port` e `--max-sessions`:

| Opção          | Padrão    | Efeito                                                                                   |
|----------------|-----------|------------------------------------------------------------------------------------------|
| `host`         | `0.0.0.0` | `0.0.0.0` aceita conexões da rede local pelo IP; `127.0.0.1` restringe a esta máquina     |
| `port`         | `9000`    | porta HTTP                                                                               |
| `max_sessions` | `15`      | navegadores conectados ao mesmo tempo; o 16º vê "servidor cheio" na tela de entrada      |

`--host`, `--port` e `--no-tls` continuam indicando o **servidor do chat** ao qual a interface web se conecta.

No Windows, na primeira vez que o Python escuta em `0.0.0.0` o Firewall do Windows pergunta se pode permitir; sem isso,
outros dispositivos não alcançam a porta 9000.

## Mesmo comportamento do cliente Qt

A tela de entrada pede só o nome (com o "@" fixo no campo), e depois a página tem tudo o que o cliente Qt tem: mensagens
públicas, privadas (clique duplo em um nome), perguntas ao bot com o indicador "Pensando…", respostas em Markdown,
responder a uma mensagem (botão ao passar o mouse ou clique direito), anexar arquivos (botão ou arrastar), compartilhar
arquivos com todos, em privado ou entregar ao bot com `@bot`, receber arquivos do bot, aviso de conexão perdida e reconexão.
As regras de decisão (para onde vai um arquivo, quando o bot é chamado, o que acontece ao responder à resposta do bot) são as
mesmas, e os testes conferem a equivalência.

**Destaque do `@bot`:** quando a mensagem começa com `@bot` (o nome configurado do bot), essa marca ganha um selo amarelo
no campo de digitação, avisando que a mensagem será uma pergunta ao bot. O selo some em conversa privada, já que uma
mensagem privada nunca chama o bot. (O campo desenha, atrás do texto, uma cópia dele com a marca em destaque.)

**`/enviar-historico @nome`:** o comando ganha um selo azul e o `@nome` um selo amarelo enquanto você digita (as regras são as de
`common/commands.py`, as mesmas do cliente Qt; um teste confere que a página e o Python marcam exatamente o mesmo texto). Ao enviar,
o servidor entrega à pessoa as mensagens públicas de antes da entrada dela e a mensagem não aparece no chat. O comando sempre vai
como mensagem pública, mesmo com uma conversa privada aberta. Veja [`historico.md`](historico.md).

**No celular** (telas até 720 px) o layout é próprio, não o do computador espremido: um cabeçalho compacto com
`Chatly`, `@seunome` e o ponto de conexão (o texto do estado fica na dica do ponto), e um botão "Online · N" que abre a
lista de pessoas como uma gaveta lateral sobre a tela, com fundo escurecido, botão de fechar e fechamento também por toque
fora ou `Esc`. Fechada, a gaveta fica realmente oculta (a página não rola para os lados). A altura do aplicativo acompanha a
área visível (`visualViewport`), então ao abrir e fechar o teclado não sobra rolagem nem espaço vazio embaixo do campo; os
campos usam fonte de 16 px para o iOS não dar zoom ao focar.

Diferenças inevitáveis de estar em um navegador: os arquivos recebidos viram **downloads do navegador** (não vão para a pasta
do servidor), o seletor de arquivos é o do navegador, e o texto é selecionado e copiado com os recursos nativos dele.

## Sessões

**A conexão não é retomada, de propósito.** A sessão de chat vive exatamente enquanto a página tem seu WebSocket aberto:
recarregar, fechar a aba ou perder a rede encerra o cliente de chat, e o servidor anuncia "fulano saiu do chat", como ao fechar
a janela do cliente Qt. Ao voltar, é um novo login (o nome fica lembrado no campo). O que muda é que **o servidor reconhece o
nome**: quem entra de novo com o mesmo nome, em uma página nova ou recarregada, recebe de volta as mensagens que tinha
recebido (o chat público, as privadas e as conversas com o bot), cada mensagem no seu lugar, por hora, e um aviso "Bem-vindo(a)
de volta… Conversa recuperada" ao fim. Veja [`historico.md`](historico.md).

- **Uma sessão por aba:** cada aba tem um identificador em `sessionStorage`. Recarregar a aba substitui a sessão anterior dela
  na hora, e, se o servidor ainda não tiver liberado o nome, o novo cliente espera e tenta de novo por cerca de 2 s. Abas
  diferentes são usuários diferentes. Uma aba duplicada (que herda o identificador) derruba a primeira, que mostra "Sessão
  encerrada" com o motivo.
- **Perda de rede sem aviso:** o servidor web envia *pings* a cada 10 s e espera 10 s pela resposta; um navegador que some
  sem fechar o socket é desconectado em até uns 20 s.
- **Encerrar o módulo web** faz todos os navegadores saírem do chat. No Windows, o asyncio às vezes não libera uma conexão
  que o navegador derrubou; por isso o encerramento espera no máximo 3 s (`GRACEFUL_SHUTDOWN` em `web/main.py`) e o
  Ctrl+C nunca fica preso.

## Threads

O servidor web é assíncrono (uvicorn + Starlette), mas o cliente de chat continua sendo o de threads e *sockets* bloqueantes
(`client/netclient.py`, o mesmo núcleo usado pelo cliente Qt, agora sem Qt). Cada sessão tem a thread receptora e a escritora
do `NetClient`; os eventos que elas produzem passam para o laço do asyncio por `call_soon_threadsafe` e seguem pelo WebSocket.
Nada bloqueante roda no laço.

## Interface entre a página e o servidor web

Rotas: `GET /` (a página), `GET /static/*`, `WS /ws`, `POST /upload/{sessão}?name=` (corpo bruto, até 10 MB) e
`GET /download/{sessão}/{token}`.

**Navegador → servidor** (JSON no WebSocket):

| Mensagem | Campos |
|----------|--------|
| `login` | `name`, `tab` (primeira mensagem; sem ela em 10 s o socket é fechado) |
| `send` | `text`, `dm` (nome da conversa privada ou nulo), `reply_to` (id) e `uploads` (ids de anexos já enviados) |
| `unattach` | `id` |

**Servidor → navegador:**

| Evento | Conteúdo |
|--------|----------|
| `ready` | `session`, `name`, `bot`, `tls` e os `limits` de arquivos |
| `state` | `connecting`, `connected`, `reconnecting` ou `disconnected` |
| `users` | lista `{name, role}` e `me` |
| `msg` / `resolve` | uma mensagem para desenhar; `resolve` troca o "Pensando…" de um `req_id` pela resposta |
| `login_failed` | o motivo, em português (nome em uso, servidor fora do ar…) |
| `full` | o limite de sessões |
| `closed` | a sessão foi substituída por outra da mesma aba |

Cada mensagem traz `kind` (`own`, `other`, `bot`, `system`, `error`, `thinking`), texto, remetente, citação, arquivos (com a
URL de download quando já chegaram) e como responder a ela (`reply`).

## Segurança

Não há autenticação além do nome de usuário, como no cliente Qt, e a página é servida em **HTTP**: na rede local, quem
estiver no caminho vê o tráfego entre o navegador e o servidor web (o trecho até o servidor do chat continua com TLS). Antes
de expor por DNS/Internet, coloque um proxy reverso com HTTPS (por exemplo, Caddy ou nginx) à frente e restrinja o acesso.

O que o módulo já faz:

- **Nada do que vem de outras pessoas vira HTML.** Mensagens, citações e nomes de arquivo entram como texto. Só a resposta do
  bot é Markdown, com HTML bruto desligado no `markdown-it`, e links `javascript:` são recusados.
- **CSP estrita:** só scripts e estilos do próprio servidor (a página não tem *script* nem estilo inline), imagens só locais, e
  `frame-ancestors 'none'`. Também `X-Content-Type-Options: nosniff` e `Referrer-Policy: no-referrer`.
- **Origem do WebSocket:** páginas de outros sites não podem abrir sessões.
- **Downloads:** sempre como anexo, com `Content-Security-Policy: sandbox`, e HTML/SVG/XML saem como binário genérico, então um
  arquivo malicioso compartilhado nunca executa na origem da página. Os endereços usam identificadores aleatórios de sessão e de
  arquivo, e nada é lido do disco do servidor: os arquivos ficam em memória e somem com a sessão.
- **Limites:** 15 sessões; arquivos de até 10 MB, 5 por mensagem; comandos de até 1 MiB; no máximo 60 MiB de arquivos
  recebidos e 50 MiB de anexos pendentes por sessão (no pior caso, algo como 150 MiB por sessão, ou cerca de 2 GiB com todas as
  15 cheias).

## Testes

`tests/test_web_session.py` (tradução dos eventos e regras de envio, com servidor e bot reais), `tests/test_web_app.py` (uvicorn
real, WebSocket real, limites, recarregar, *heartbeat*, origem, uploads e downloads) e `tests/test_web_browser.py` (a página
em um navegador de verdade, via Playwright com o Edge ou o Chromium instalado; é pulado se não houver navegador).
