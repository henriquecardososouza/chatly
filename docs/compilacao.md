# Compilação: pacote .zip

O Chatly pode ser compilado para Windows com o [PyInstaller](https://pyinstaller.org). O resultado **não é um instalador**:
é o programa pronto para rodar, sem precisar de Python nem de pacotes instalados na máquina de quem o usa.

```powershell
pip install -r requirements.txt -r requirements-build.txt

python scripts/build.py              # dist\chatly-windows.zip  (e a mesma pasta, dist\chatly\, pronta para rodar)
python scripts/build.py --no-smoke   # sem o teste de fumaça ao final
```

O build leva alguns minutos (o PySide6 é grande). Os binários são do sistema em que o build roda: para um `.exe` é preciso
compilar no Windows.

## Por que só o `.zip`

O pacote é uma pasta: `chatly\chatly.exe` com as bibliotecas ao lado (`_internal\`) e os arquivos de configuração. Um `.exe`
de arquivo único foi **retirado de propósito**:

- sozinho ele não funciona: faltam o `config.toml`, os certificados TLS e o `.env` ao lado dele;
- ele se descompacta em uma pasta temporária **a cada processo que inicia** (servidor, bot, web e cada cliente são
  processos), então tudo abre bem mais devagar e ocupa disco várias vezes.

Para usar: extraia o `.zip` inteiro e rode `chatly.exe`.

## Só a janela do servidor, sem console

A pasta traz **dois executáveis feitos do mesmo código**, que dividem a pasta `_internal\`:

| Executável | Console | Para quê |
|------------|---------|----------|
| `chatly.exe` | **não tem** | é o que se abre: mostra **só a janela do servidor** |
| `chatly-console.exe` | tem | diagnóstico (`--help`, mensagens e erros no terminal) e os processos auxiliares da janela do servidor |

Aberto sem argumentos (ou só com opções do servidor), o `chatly.exe` abre a janela do servidor e mais nada. Nela:

- **Iniciar bot** inicia o bot em outro processo, ligado àquele servidor (o botão vira **Parar bot**). Fica desabilitado se
  já há um bot conectado de outro jeito. O que o bot escreve aparece no painel de eventos (`bot: …`), e, **como não há
  console**, se ele parar com erro (a chave `LLM_API_KEY` ausente, por exemplo) a janela mostra o motivo numa caixa de
  mensagem. O bot é encerrado junto com o servidor ou com a janela.
- **Iniciar web** (vira **Parar web**) inicia a interface web em outro processo; o endereço (`http://IP-desta-maquina:9000`,
  conforme `[web]` no `config.toml`) aparece nos eventos. Se ela não subir (a porta ocupada, por exemplo), uma caixa de
  mensagem mostra o motivo. Encerra junto com o servidor.
- **Conectar novo usuário** abre um cliente já ligado ao servidor, com a tela de login. **Só a janela do cliente aparece**:
  o processo roda sem janela de console.

Se o servidor for parado e iniciado de novo na janela, o bot e a interface web que estavam ativos **voltam junto com ele**
(o histórico, os membros e os banimentos também são mantidos).

Opções do servidor valem no `chatly.exe`: `--no-tls`, `--port`, `--host`, `--config`, e `--stub` / `--llm-delay` para o bot que o
botão inicia. Pedir `--web`, `--users`, `--no-bot` ou `--no-server` chama o *launcher* (vários programas de uma vez, como
`python -m chatly`); `chatly.exe --web` é, portanto, a janela do servidor mais o bot e a interface web, ainda sem console (o botão **Iniciar web** faz
só a parte da web, quando você quiser).

Cada peça também é um subcomando (o equivalente de `python -m ...`):

```powershell
chatly.exe server                # python -m server.main
chatly.exe client --name alice   # python -m client.main --name alice
chatly.exe bot                   # python -m bot.main
chatly.exe web                   # python -m web
```

A saída desses processos chega à janela linha a linha (o programa descarrega o texto a cada linha, pois um pipe, por padrão,
o seguraria num *buffer* até o fim) e em UTF-8, porque o executável compilado ignora `PYTHONIOENCODING` e `PYTHONUNBUFFERED`.

**Por que dois executáveis.** Um programa sem console não tem saída padrão, então nada que ele imprime pode ser lido. Os
processos auxiliares que a janela do servidor inicia (o bot, os clientes) rodam como `chatly-console.exe`, mas **sem mostrar a
janela de console** (`CREATE_NO_WINDOW`), com a saída ligada a um pipe que a janela lê (`common/procs.py`). E o programa sem
console dá a si mesmo fluxos de saída inofensivos (`chatly/components.py`), porque o uvicorn, por exemplo, pergunta ao
fluxo se ele é um terminal.

## Arquivos ao lado do executável

O build coloca na pasta, ao lado do `chatly.exe`, o que a pessoa edita:

| Arquivo | Para quê |
|---------|----------|
| `config.toml` | porta, TLS, bot, interface web, banco. Se faltar, valem os padrões embutidos |
| `.env.example` | copie para `.env` e preencha `LLM_API_KEY` (o bot com Gemini precisa) |
| `certs\` | certificados de **teste** para o TLS (`ca.pem`, `server.pem`, `server.key` e `gen_certs.sh`) |
| `LEIA-ME.txt` | o resumo de uso, em português |
| `assets\` | criada sozinha: os arquivos que o cliente recebe (anexos de outras pessoas e arquivos do bot) |
| `data\` | criada sozinha: o banco SQLite da sessão do servidor |

Os certificados são gerados no build se faltarem (`certs/gen_certs.sh`, que precisa do Git Bash com `openssl`). Sem eles o
build segue, avisa, e o programa só funciona com `--no-tls`. **A chave privada de teste vai junto**: não use esse pacote como
se fosse produção.

## Teste de fumaça

Ao final, o build roda cada componente com `--help` no `chatly-console.exe` (que imprime: `--help`, `server`, `client`, `bot` e
`web`) e confere que o `chatly.exe`, sem console, também inicia e termina bem. Um módulo que faltasse no pacote (o uvicorn
escolhe suas implementações pelo nome, por exemplo) apareceria aqui como um erro de importação.

## O que o build inclui

- O ponto de entrada é `chatly/__main__.py`. O PySide6 e as demais bibliotecas são detectados pelos `import`s.
- A receita é um arquivo `.spec` gerado pelo `scripts/build.py` (em `build/pyinstaller/`), com os dois executáveis.
- Dados dentro do programa: `web/static` (a página web) e `gui_common/icons`.
- `collect_submodules` de `uvicorn` e `websockets`: são carregados por nome em tempo de execução.
- Fora do pacote: `pytest`, `playwright`, `tkinter` (só servem para testes).
- A pasta `dist\chatly` é apagada antes de cada build, para nunca entrar no `.zip` um banco ou arquivos recebidos de uma
  execução anterior.

## Rodando a partir do código

Nada muda para quem usa `python -m ...`: `common/paths.py` e `common/procs.py` só se comportam de outro modo quando o programa
está compilado (`sys.frozen`). `python -m chatly client --name ana` também funciona, como na versão compilada. A pasta
`assets/` fica na raiz do projeto (e é ignorada pelo git).
