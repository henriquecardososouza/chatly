# Captura no Wireshark: texto claro versus TLS

Objetivo: mostrar, com a mesma mensagem conhecida (`HELLO_WIRESHARK_123`), que na execução de referência (`--no-tls`)
o conteúdo trafega legível e que, com TLS, a captura mostra só o handshake e dados de aplicação cifrados.

## Preparação (Windows)

1. Instale o **Wireshark** e, na instalação, o **Npcap** marcando o suporte a tráfego de *loopback* (o adaptador aparece
   como *Adapter for loopback traffic capture* ou *Npcap Loopback Adapter*). Como cliente e servidor rodam na mesma
   máquina, o tráfego passa pela interface de loopback.
2. Gere os certificados (uma vez): `bash certs/gen_certs.sh`.
3. Use uma porta fixa, por exemplo `5050` (padrão do `config.toml`).

## Execução 1: referência sem criptografia

1. Inicie o servidor sem TLS: `python -m server.main --no-tls`.
2. No Wireshark, abra a captura na interface de loopback e aplique o filtro de exibição `tcp.port == 5050`.
3. Rode a sonda: `python scripts/wireshark_probe.py --no-tls`. Ela conecta, envia `HELLO_WIRESHARK_123`, espera o eco do
   servidor e sai. Saída esperada:

   ```
   Mensagem enviada: 'HELLO_WIRESHARK_123'
   Conexão: porta local 63580 -> servidor 5050
   Filtro do Wireshark: tcp.port == 5050   (ou tcp.port == 63580 para só esta conexão)
   Sem TLS: o conteúdo trafega em texto claro
   ```

4. Pare a captura e salve em `docs/captures/sem-tls.pcapng`.
5. Clique com o botão direito em qualquer pacote da conexão → **Follow → TCP Stream** (`Ctrl+Alt+Shift+T`).
   O que deve aparecer legível: o comprimento de 4 bytes seguido de JSON como
   `{"v":1,"type":"HELLO",...,"content":"{\"name\": \"wireshark\", \"role\": \"human\"}"...}` e a mensagem
   `{"type":"MSG",...,"content":"HELLO_WIRESHARK_123",...}` nos dois sentidos (envio e eco).
6. Tire uma captura de tela da janela *Follow TCP Stream* e salve em `docs/captures/sem-tls-follow-stream.png`.
   Dica: o filtro `tcp contains "HELLO_WIRESHARK_123"` lista os pacotes que carregam a mensagem.

## Execução 2: com TLS

1. Encerre o servidor anterior e inicie com TLS (padrão): `python -m server.main`.
2. Inicie uma nova captura no loopback com o filtro `tcp.port == 5050`.
3. Rode a sonda: `python scripts/wireshark_probe.py`. Ela imprime a versão e a cifra negociadas (por exemplo
   `TLSv1.3, cifra TLS_AES_256_GCM_SHA384`). Anote esses valores para o relatório.
4. Salve a captura em `docs/captures/com-tls.pcapng`.
5. Mostre as fases do TLS com filtros de exibição:
   - `tls.handshake.type == 1`: *Client Hello* (veja versões e cifras oferecidas e o SNI/nome do servidor);
   - `tls.handshake.type == 2`: *Server Hello* (veja a versão e a **cifra escolhida**);
   - `tls.record.content_type == 23`: *Application Data*, os registros cifrados que carregam o chat.
   Em TLS 1.3 o certificado do servidor já viaja cifrado; em TLS 1.2 ele aparece em *Certificate*.
6. **Follow → TCP Stream** agora mostra bytes ininteligíveis: `HELLO_WIRESHARK_123` não aparece e
   `tcp contains "HELLO_WIRESHARK_123"` não encontra nenhum pacote. Salve a captura de tela em
   `docs/captures/com-tls-follow-stream.png`.
7. Anote as capturas de tela (setas ou caixas): onde está o JSON legível na execução 1, e onde estão o handshake e os
   *Application Data* na execução 2.

## Opcional: decifrar a sessão para a demonstração

O cliente grava as chaves de sessão se a variável `SSLKEYLOGFILE` estiver definida (o contexto de cliente do Python usa
essa variável). No PowerShell:

```powershell
$env:SSLKEYLOGFILE = "$PWD\docs\captures\chaves.log"
python scripts/wireshark_probe.py
```

No Wireshark: *Edit → Preferences → Protocols → TLS → (Pre)-Master-Secret log filename* e aponte para `chaves.log`.
Os *Application Data* passam a aparecer decifrados. Isso só é possível por quem tem as chaves de **uma das pontas**; um
observador da rede, sem elas, vê somente o conteúdo cifrado. **Não versione `chaves.log`.**

## Evidência automatizada (complemento)

O teste [`tests/test_wire_visibility.py`](../tests/test_wire_visibility.py) repete o experimento sem o Wireshark: um
*proxy* no meio do caminho grava todos os bytes que atravessam a conexão (os mesmos bytes que o Wireshark capturaria
no loopback) e verifica que, sem TLS, a mensagem e o JSON do envelope aparecem, e que, com TLS, nada disso aparece e o
fluxo é composto por registros de handshake (tipo 22) e dados de aplicação (tipo 23). Ele não substitui as capturas
pedidas na avaliação, mas serve de conferência.

## Arquivos esperados em `docs/captures/`

| Arquivo                          | Conteúdo                                                        |
|----------------------------------|-----------------------------------------------------------------|
| `sem-tls.pcapng`                 | captura da execução de referência                               |
| `sem-tls-follow-stream.png`      | Follow TCP Stream com o JSON e `HELLO_WIRESHARK_123` legíveis   |
| `com-tls.pcapng`                 | captura da execução com TLS                                     |
| `com-tls-handshake.png`          | Client Hello / Server Hello com a versão e a cifra              |
| `com-tls-follow-stream.png`      | Follow TCP Stream com bytes cifrados                            |
