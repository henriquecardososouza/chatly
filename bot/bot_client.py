from __future__ import annotations

import logging
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor

from bot import artifacts
from bot.context import Transcript, build_context
from bot.llm import LLM, Attachment, LLMError
from common import protocol
from common.files import FileAssembler, FileTransferError, chunk_messages, new_file_id
from common.netio import Channel
from common.protocol import Message, MsgType, ProtocolError

log = logging.getLogger("bot")

CONNECT_TIMEOUT = 5.0
HANDSHAKE_TIMEOUT = 10.0
MAX_BACKOFF = 10.0
# The text shown in the chat; generated files are not subject to this limit.
MAX_ANSWER_CHARS = 16000


class BotRejected(Exception):
    """The server refused the bot's HELLO (e.g. another bot is already connected)."""


class BotClient:
    """Headless chat participant. The receiver thread only reads frames; workers talk to the LLM."""

    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        llm: LLM,
        ssl_context: ssl.SSLContext | None = None,
        workers: int = 4,
        context_chars: int = 100_000,
    ) -> None:
        self.host, self.port, self.name = host, port, name
        self._llm = llm
        self._ssl_context = ssl_context
        self._workers = workers
        self._context_chars = context_chars
        self._stop = threading.Event()
        self._channel: Channel | None = None
        self._transcript = Transcript()
        self._files = FileAssembler()
        self._users: list[tuple[str, str]] = []

    def serve_forever(self) -> None:
        """Connect and serve; reconnect with backoff if the server goes away."""
        delay = 1.0
        while not self._stop.is_set():
            try:
                self.run_once()
                delay = 1.0
                log.warning("Conexão com o servidor encerrada")
            except BotRejected:
                raise
            except (OSError, ProtocolError) as exc:
                log.warning("Não foi possível conectar ao servidor: %s", exc)
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, MAX_BACKOFF)

    def run_once(self) -> None:
        channel = self._connect()
        self._channel = channel
        log.info("Conectado ao servidor como '%s' (%s)", self.name, "TLS" if channel.tls else "texto simples")
        executor = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="llm")
        try:
            while True:
                self._handle(channel, executor, channel.recv())
        except (OSError, ProtocolError):
            pass
        finally:
            self._channel = None
            channel.close()
            executor.shutdown(wait=False, cancel_futures=True)

    def stop(self) -> None:
        self._stop.set()
        channel = self._channel
        if channel is not None:
            channel.close()

    def _handle(self, channel: Channel, executor: ThreadPoolExecutor, msg: Message) -> None:
        # Receiver thread: cheap bookkeeping only. Everything slow runs in the pool.
        if msg.type is MsgType.BOT_REQ:
            executor.submit(self._answer, channel, msg)
        elif msg.type is MsgType.MSG:
            self._transcript.add(msg)
        elif msg.type is MsgType.USERS:
            try:
                self._users = protocol.parse_users(msg.content)
            except ProtocolError:
                log.warning("Lista de usuários inválida ignorada")
        elif msg.type is MsgType.FILE:
            try:
                received = self._files.feed(msg)
            except FileTransferError as exc:
                log.warning("Arquivo de %s descartado: %s", msg.sender, exc)
            else:
                if received:
                    log.info("Anexo recebido de %s: %s (%d bytes)", msg.sender, received.name, len(received.data))

    def _connect(self) -> Channel:
        sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT)
        try:
            if self._ssl_context is not None:
                sock = self._ssl_context.wrap_socket(sock, server_hostname=self.host)
            channel = Channel(sock, f"{self.host}:{self.port}", self._ssl_context is not None)
            channel.settimeout(HANDSHAKE_TIMEOUT)
            channel.send(protocol.make(MsgType.HELLO, self.name, protocol.hello_content(self.name, "bot")))
            while True:
                reply = channel.recv()
                if reply.type is MsgType.WELCOME:
                    break
                if reply.type is MsgType.ERROR:
                    raise BotRejected(reply.content)
            channel.settimeout(None)
            return channel
        except BaseException:
            sock.close()
            raise

    # ---- answering -------------------------------------------------------------------------

    def _answer(self, channel: Channel, request: Message) -> None:
        log.info("Requisição %s de %s: %s", request.req_id, request.sender, request.content[:80])
        try:
            text, generated = self._compose_answer(request)
        except LLMError as exc:
            log.warning("Requisição %s falhou: %s", request.req_id, exc)
            self._send(channel, self._error(request, str(exc)))
            return
        except Exception:
            log.exception("Erro inesperado na requisição %s", request.req_id)
            self._send(channel, self._error(request, "Erro interno do bot"))
            return
        try:
            declared = []
            for file in generated:
                file_id = new_file_id()
                for chunk in chunk_messages(
                    self.name, file_id, file.name, file.mime, file.data, to=request.sender, req_id=request.req_id
                ):
                    channel.send(chunk)
                declared.append({"id": file_id, "name": file.name, "size": len(file.data), "mime": file.mime})
            channel.send(
                protocol.make(
                    MsgType.BOT_RESP, self.name, text, to=request.sender, req_id=request.req_id, files=declared or None
                )
            )
        except (OSError, ProtocolError) as exc:
            log.warning("Não foi possível enviar a resposta %s: %s", request.req_id, exc)

    def _compose_answer(self, request: Message) -> tuple[str, list[artifacts.GeneratedFile]]:
        attachments = self._claim_attachments(request)
        context = build_context(self._transcript, request.sender, self._users, self._context_chars)
        quote = (request.quote["from"], request.quote["content"]) if request.quote else None
        raw = self._llm.ask(request.sender, request.content, context=context, attachments=attachments, quote=quote)

        text, requested = artifacts.extract(raw)
        generated, problems = artifacts.build_files(requested, self._transcript.markdown)
        if problems:
            text = (text + "\n\n" + "\n".join(f"Aviso: {problem}" for problem in problems)).strip()
        if not text and generated:
            text = "Segue o arquivo." if len(generated) == 1 else "Seguem os arquivos."
        if len(text) > MAX_ANSWER_CHARS:
            text = text[: MAX_ANSWER_CHARS - 1] + "…"
        return text, generated

    def _claim_attachments(self, request: Message) -> tuple[Attachment, ...]:
        claimed = []
        for entry in request.files or []:
            received = self._files.take(request.sender, entry["id"])
            if received is None:
                raise LLMError(f"O anexo '{entry['name']}' não chegou completo ao bot; envie-o novamente")
            claimed.append(Attachment(received.name, received.mime, received.data))
        return tuple(claimed)

    def _send(self, channel: Channel, msg: Message) -> None:
        try:
            channel.send(msg)
        except (OSError, ProtocolError) as exc:
            log.warning("Não foi possível enviar a resposta %s: %s", msg.req_id, exc)

    def _error(self, request: Message, reason: str) -> Message:
        return protocol.make(MsgType.BOT_ERR, self.name, reason, to=request.sender, req_id=request.req_id)
