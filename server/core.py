from __future__ import annotations

import socket
import ssl
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from common import protocol
from common.files import describe, display_text
from common.netio import Channel
from common.protocol import SERVER, Message, MsgType, ProtocolError
from server.log import LoggedMessage, MessageLog, snippet

HANDSHAKE_TIMEOUT = 10.0
ROLE_LABELS = {"human": "humano", "bot": "bot"}
WATCHDOG_INTERVAL = 0.5
REPLAY_LIMIT = 2000  # public messages replayed to the bot when it connects
MAX_OPEN_UPLOADS = 10  # file transfers one client may have in flight
MAX_REMEMBERED_IDS = 100
# What a finished upload may be attached to: a question to the bot, everyone, or one person ("dm:<name>").
BOT_KEY = "bot"
ALL_KEY = "all"


def new_id() -> str:
    return uuid.uuid4().hex[:10]


@dataclass(frozen=True)
class ParticipantInfo:
    name: str
    role: str
    address: str
    tls: bool
    connected_at: float
    messages_sent: int


class ServerObserver:
    """Receives server activity. Called from server threads, never while holding a lock."""

    def on_event(self, ts: float, level: str, text: str) -> None: ...

    def on_participants(self, participants: list[ParticipantInfo]) -> None: ...

    def on_routed(self, msg: Message) -> None: ...

    def on_stats(self, clients: int, messages: int, pending: int) -> None: ...


@dataclass
class PendingRequest:
    requester: str
    question: str
    deadline: float
    files_done: set[str] = field(default_factory=set)  # file ids the bot fully sent for this request


class ClientSession:
    def __init__(self, channel: Channel) -> None:
        self.channel = channel
        self.name: str | None = None
        self.role = "human"
        self.connected_at = time.time()
        self.messages_sent = 0
        # Upload bookkeeping; only this session's reader thread touches it, so it needs no lock.
        self.uploads: dict[str, dict] = {}  # file id -> {"meta", "next"} while chunks arrive
        self.uploaded: dict[str, str] = {}  # fully relayed file id -> where it went, until a message claims it
        self.dropped_uploads: dict[str, None] = {}  # rejected ids whose remaining chunks are ignored

    def send(self, msg: Message) -> bool:
        """Send without raising; a dead peer is closed so its reader thread cleans up."""
        try:
            self.channel.send(msg)
            return True
        except ProtocolError:
            return False
        except OSError:
            self.channel.close()
            return False

    def info(self) -> ParticipantInfo:
        assert self.name is not None
        return ParticipantInfo(
            self.name,
            self.role,
            self.channel.peer,
            self.channel.tls,
            self.connected_at,
            self.messages_sent,
        )


class ChatServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5050,
        ssl_context: ssl.SSLContext | None = None,
        observer: ServerObserver | None = None,
        bot_name: str = "bot",
        bot_timeout: float = 45.0,
    ) -> None:
        self.host = host
        self.port = port
        self._ssl_context = ssl_context
        self._observer = observer or ServerObserver()
        self._bot_name = bot_name
        self._bot_timeout = bot_timeout

        # One lock guards all shared state below. Copy under it, send outside it.
        self._lock = threading.Lock()
        self._users_lock = threading.Lock()
        self._sessions: set[ClientSession] = set()
        self._registry: dict[str, ClientSession] = {}
        self._pending: dict[str, PendingRequest] = {}
        self._bot: ClientSession | None = None
        self._routed_count = 0
        self._log = MessageLog()

        self._stop = threading.Event()
        self._listener: socket.socket | None = None
        self._threads: list[threading.Thread] = []

    # ---- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, self.port))
        listener.listen()
        # Closing a listening socket does not reliably wake accept() on Windows, so poll the stop flag.
        listener.settimeout(0.5)
        self.port = listener.getsockname()[1]
        self._listener = listener
        self._stop.clear()
        for target, name in ((self._accept_loop, "accept"), (self._watchdog, "watchdog")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)
        mode = "TLS" if self._ssl_context else "texto simples"
        self._event("info", f"Escutando em {self.host}:{self.port} ({mode})")

    def stop(self) -> None:
        self._stop.set()
        if self._listener:
            self._listener.close()
            self._listener = None
        with self._lock:
            sessions = list(self._sessions)
        for session in sessions:
            session.channel.close()
        for thread in self._threads:
            thread.join(timeout=2)
        self._threads.clear()
        self._event("info", "Servidor encerrado")

    def attach(self, channel: Channel) -> threading.Thread:
        """Serve an already-established channel in its own thread (used by tests with fake channels)."""
        thread = threading.Thread(target=self._run_session, args=(channel,), daemon=True, name="session")
        thread.start()
        return thread

    def kick(self, name: str) -> bool:
        with self._lock:
            session = self._registry.get(name)
        if session is None:
            return False
        self._event("warn", f"Expulsando {name}")
        self._error(session, "Você foi desconectado pelo servidor")
        session.channel.close()
        return True

    def participants(self) -> list[ParticipantInfo]:
        with self._lock:
            return [s.info() for s in self._registry.values()]

    # ---- accept / session threads ----------------------------------------------------------

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            listener = self._listener
            if listener is None:
                break
            try:
                raw, addr = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._serve_socket, args=(raw, addr), daemon=True, name=f"conn-{addr[1]}"
            ).start()

    def _serve_socket(self, raw: socket.socket, addr: tuple) -> None:
        peer = f"{addr[0]}:{addr[1]}"
        sock: socket.socket = raw
        tls = False
        self._event("info", f"Conexão recebida de {peer}")
        if self._ssl_context is not None:
            # Handshake runs in the per-connection thread so a slow peer cannot stall accept().
            raw.settimeout(HANDSHAKE_TIMEOUT)
            try:
                sock = self._ssl_context.wrap_socket(raw, server_side=True)
            except OSError as exc:
                self._event("error", f"Handshake TLS com {peer} falhou: {exc}")
                raw.close()
                return
            tls = True
            self._event("info", f"Handshake TLS com {peer} concluído: {sock.version()}, {sock.cipher()[0]}")
        sock.settimeout(None)
        self._run_session(Channel(sock, peer, tls))

    def _run_session(self, channel: Channel) -> None:
        session = ClientSession(channel)
        with self._lock:
            self._sessions.add(session)
        try:
            if self._handshake(session):
                self._read_loop(session)
        except ConnectionError:
            self._event("info", f"{session.name or channel.peer} desconectou")
        except ProtocolError as exc:
            self._event("warn", f"Encerrando a conexão de {session.name or channel.peer}: {exc}")
            self._error(session, str(exc))
        except OSError as exc:
            self._event("warn", f"Erro de socket em {session.name or channel.peer}: {exc}")
        finally:
            self._remove(session)

    def _handshake(self, session: ClientSession) -> bool:
        channel = session.channel
        channel.settimeout(HANDSHAKE_TIMEOUT)
        try:
            hello = channel.recv()
        except TimeoutError:
            self._event("warn", f"{channel.peer} não enviou HELLO a tempo")
            return False
        channel.settimeout(None)
        if hello.type is not MsgType.HELLO:
            self._error(session, "A primeira mensagem deve ser HELLO")
            return False
        try:
            name, role = protocol.parse_hello(hello.content)
        except ProtocolError as exc:
            self._error(session, str(exc))
            return False
        problem = self._register(session, name, role)
        if problem:
            self._event("warn", f"Recusado {name} ({channel.peer}): {problem}")
            self._error(session, problem)
            return False
        session.send(protocol.make(MsgType.WELCOME, SERVER, f"Bem-vindo(a), {name}!", to=name))
        self._event("info", f"{name} identificou-se como {ROLE_LABELS[role]} ({channel.peer})")
        self._publish_participants()
        self._broadcast_users()
        self._system_message(f"{name} entrou no chat")
        if role == "bot":
            self._replay_to(session)
        return True

    def _replay_to(self, session: ClientSession) -> None:
        """Give a (re)connecting bot the recent public conversation, so its context survives restarts."""
        for entry in self._log.public_tail(REPLAY_LIMIT):
            session.send(Message(MsgType.MSG, entry.sender, entry.content, ts=entry.ts, id=entry.id))

    def _register(self, session: ClientSession, name: str, role: str) -> str | None:
        with self._lock:
            if any(existing.casefold() == name.casefold() for existing in self._registry):
                return f"O nome '{name}' já está em uso"
            if role == "bot":
                if name != self._bot_name:
                    return f"O bot deve se conectar com o nome '{self._bot_name}'"
                if self._bot is not None:
                    return "Já existe um bot conectado"
                self._bot = session
            elif name.casefold() == self._bot_name.casefold():
                return f"O nome '{name}' é reservado ao bot"
            session.name, session.role = name, role
            self._registry[name] = session
        return None

    def _read_loop(self, session: ClientSession) -> None:
        while True:
            msg = session.channel.recv()
            if msg.type is MsgType.LEAVE:
                return
            self._dispatch(session, msg)

    def _remove(self, session: ClientSession) -> None:
        with self._lock:
            self._sessions.discard(session)
            registered = session.name is not None and self._registry.get(session.name) is session
            orphaned: list[tuple[str, PendingRequest]] = []
            if registered:
                del self._registry[session.name]
                if session is self._bot:
                    self._bot = None
                    orphaned = list(self._pending.items())
                    self._pending.clear()
                else:
                    stale = [rid for rid, p in self._pending.items() if p.requester == session.name]
                    for rid in stale:
                        del self._pending[rid]
        session.channel.close()
        if not registered:
            return
        self._event("info", f"{session.name} saiu")
        for req_id, pending in orphaned:
            self._fail_request(req_id, pending, "O bot se desconectou")
        self._publish_participants()
        self._broadcast_users()
        self._system_message(f"{session.name} saiu do chat")

    # ---- routing ---------------------------------------------------------------------------

    def _dispatch(self, session: ClientSession, msg: Message) -> None:
        if msg.type is MsgType.MSG:
            self._on_public(session, msg)
        elif msg.type is MsgType.DM:
            self._on_dm(session, msg)
        elif msg.type is MsgType.FILE:
            self._on_file(session, msg)
        elif msg.type in (MsgType.BOT_RESP, MsgType.BOT_ERR):
            self._on_bot_reply(session, msg)
        else:
            self._error(session, f"Mensagem {msg.type.value} inesperada")

    def _resolve_reply(
        self, session: ClientSession, reply_to: str | None, allowed: Callable[[LoggedMessage], bool]
    ) -> tuple[str | None, dict | None]:
        """Look the replied message up ourselves, so a client can never forge who said what."""
        if not reply_to:
            return None, None
        entry = self._log.get(reply_to)
        visible = entry is not None and (entry.audience is None or session.name in entry.audience)
        if not visible or not allowed(entry):
            self._event("warn", f"{session.name} respondeu a uma mensagem indisponível ({reply_to}); resposta ignorada")
            return None, None
        return reply_to, {"from": entry.sender, "content": snippet(entry.content)}

    def _claim_files(self, session: ClientSession, files: list, key: str) -> list | None:
        """Files may only be attached to a message going where they were uploaded, and only once."""
        missing = [f["name"] for f in files if session.uploaded.get(f["id"]) != key]
        if missing:
            self._error(session, f"O anexo '{missing[0]}' não foi enviado por completo para este destino")
            return None
        for f in files:
            del session.uploaded[f["id"]]
        return [dict(f) for f in files]

    def _on_public(self, session: ClientSession, msg: Message) -> None:
        text = msg.content
        human = session.role == "human"
        if not text.strip() and not (msg.files and human):
            return
        self._count_sent(session)
        # Only an explicit mention calls the bot; a message with files but no mention just shares them.
        if human and text.startswith(f"@{self._bot_name} "):
            self._bot_request(session, text[len(self._bot_name) + 2 :].strip(), msg)
            return
        shared = []
        if msg.files and human:
            shared = self._claim_files(session, msg.files, ALL_KEY)
            if shared is None:
                return
        reply_to, quote = self._resolve_reply(session, msg.reply_to, lambda e: e.audience is None)
        out = replace(
            msg, sender=session.name, to=None, req_id=None, id=new_id(), reply_to=reply_to, quote=quote,
            files=shared or None, file=None,
        )
        self._broadcast(out)

    def _on_dm(self, session: ClientSession, msg: Message) -> None:
        if not msg.to:
            self._error(session, "A mensagem privada precisa de um destinatário")
            return
        if msg.to.casefold() == self._bot_name.casefold():
            self._error(session, f"Use '@{self._bot_name} <pergunta>' para falar com o bot")
            return
        with self._lock:
            recipient = self._registry.get(msg.to)
        if recipient is None:
            self._error(session, f"O usuário '{msg.to}' não está online")
            return
        shared = []
        if msg.files:
            shared = self._claim_files(session, msg.files, f"dm:{recipient.name}")
            if shared is None:
                return
        self._count_sent(session)
        pair = frozenset({session.name, recipient.name})
        reply_to, quote = self._resolve_reply(session, msg.reply_to, lambda e: e.audience in (None, pair))
        out = replace(
            msg, sender=session.name, req_id=None, id=new_id(), reply_to=reply_to, quote=quote,
            files=shared or None, file=None,
        )
        self._log.add(LoggedMessage(out.id, out.sender, display_text(out.content, out.files), out.ts, pair))
        self._record(out)
        recipient.send(out)
        if recipient is not session:
            session.send(out)

    def _bot_request(self, session: ClientSession, question: str, msg: Message) -> None:
        files = msg.files or []
        if not question and not files:
            self._error(session, f"Escreva uma pergunta depois de @{self._bot_name}")
            return
        if files and self._claim_files(session, files, BOT_KEY) is None:
            return
        reply_to, quote = self._resolve_reply(session, msg.reply_to, lambda e: True)
        req_id = uuid.uuid4().hex[:8]
        with self._lock:
            bot = self._bot
            if bot is not None:
                self._pending[req_id] = PendingRequest(
                    session.name, question, time.monotonic() + self._bot_timeout
                )
        if bot is None:
            self._event("warn", f"{session.name} chamou o bot, mas ele está offline")
            session.send(
                protocol.make(MsgType.BOT_ERR, SERVER, "O bot está offline", to=session.name)
            )
            return
        request = protocol.make(
            MsgType.BOT_REQ, session.name, question, to=self._bot_name, req_id=req_id,
            reply_to=reply_to, quote=quote, files=files or None,
        )
        self._record(request)
        self._event("info", f"Requisição {req_id} ao bot, feita por {session.name}")
        # Echo to the requester so its UI learns the req_id and can show "thinking".
        session.send(request)
        if not bot.send(request):
            with self._lock:
                pending = self._pending.pop(req_id, None)
            if pending is not None:
                self._fail_request(req_id, pending, "Não foi possível alcançar o bot")

    def _on_bot_reply(self, session: ClientSession, msg: Message) -> None:
        if session is not self._bot:
            self._event("warn", f"{session.name} enviou {msg.type.value}, mas não é o bot")
            self._error(session, "Somente o bot pode enviar respostas do bot")
            return
        with self._lock:
            pending = self._pending.pop(msg.req_id, None) if msg.req_id else None
            requester = self._registry.get(pending.requester) if pending else None
        if pending is None or requester is None:
            self._event("warn", f"Resposta do bot descartada (atrasada ou desconhecida), req_id={msg.req_id}")
            return
        files = [f for f in (msg.files or []) if f["id"] in pending.files_done]
        out = replace(
            msg, sender=session.name, to=pending.requester, id=new_id(), reply_to=None, quote=None,
            files=files or None, file=None,
        )
        if msg.type is MsgType.BOT_RESP:
            self._log.add(LoggedMessage(out.id, out.sender, out.content, out.ts, frozenset({pending.requester})))
        self._record(out)
        self._event("info", f"Resposta do bot {msg.req_id} → {pending.requester} ({msg.type.value})")
        requester.send(out)

    # ---- file transfer ---------------------------------------------------------------------
    # The server only relays FILE chunks (client -> bot, bot -> requester); it never stores a file.

    def _on_file(self, session: ClientSession, msg: Message) -> None:
        if session.role == "bot":
            self._relay_bot_file(session, msg)
        else:
            self._relay_upload(session, msg)

    def _reject_upload(self, session: ClientSession, file_id: str, reason: str) -> None:
        session.uploads.pop(file_id, None)
        session.dropped_uploads[file_id] = None
        while len(session.dropped_uploads) > MAX_REMEMBERED_IDS:
            del session.dropped_uploads[next(iter(session.dropped_uploads))]
        self._event("warn", f"Arquivo de {session.name} recusado: {reason}")
        self._error(session, f"Arquivo não enviado: {reason}")

    def _upload_target(self, session: ClientSession, to: str | None) -> tuple[str, list[ClientSession]] | str:
        """Where an upload goes: the bot, one person, or everyone but the sender and the bot.

        Returns (key, recipients), or a pt-BR reason when the destination is not available. The key
        is what a later message must match to claim the file.
        """
        with self._lock:
            bot = self._bot
            everyone = [s for s in self._registry.values() if s is not session and s is not bot]
            recipient = self._registry.get(to) if to else None
        if not to:
            return ALL_KEY, everyone
        if to.casefold() == self._bot_name.casefold():
            return (BOT_KEY, [bot]) if bot is not None else "o bot está offline"
        if recipient is None or recipient is session:
            return f"o usuário '{to}' não está online"
        return f"dm:{recipient.name}", [recipient]

    def _relay_upload(self, session: ClientSession, msg: Message) -> None:
        meta, file_id = msg.file, msg.id
        if file_id in session.dropped_uploads:
            return  # the rest of an already rejected transfer
        upload = session.uploads.get(file_id)
        if meta["index"] == 0:
            if upload is not None or file_id in session.uploaded or len(session.uploads) >= MAX_OPEN_UPLOADS:
                return self._reject_upload(session, file_id, "transferência repetida ou arquivos demais ao mesmo tempo")
            target = self._upload_target(session, msg.to)
            if isinstance(target, str):
                return self._reject_upload(session, file_id, target)
            key, recipients = target
            # Recipients are fixed when the transfer starts: someone who joins mid-transfer must not
            # receive a file from the middle.
            upload = session.uploads[file_id] = {"meta": meta, "next": 0, "key": key, "recipients": recipients}
            self._record(replace(msg, content=describe(meta), to=None if key == ALL_KEY else msg.to))
        elif upload is None:
            return self._reject_upload(session, file_id, "bloco fora de ordem")
        first = upload["meta"]
        if meta["index"] != upload["next"] or any(meta[k] != first[k] for k in ("name", "size", "mime", "total")):
            return self._reject_upload(session, file_id, "blocos fora de ordem ou inconsistentes")
        for recipient in upload["recipients"]:
            delivered = recipient.send(replace(msg, sender=session.name, req_id=None))
            if not delivered and upload["key"] == BOT_KEY:
                return self._reject_upload(session, file_id, "o bot ficou indisponível")
        upload["next"] += 1
        if upload["next"] == first["total"]:
            del session.uploads[file_id]
            session.uploaded[file_id] = upload["key"]
            while len(session.uploaded) > MAX_REMEMBERED_IDS:
                del session.uploaded[next(iter(session.uploaded))]

    def _relay_bot_file(self, session: ClientSession, msg: Message) -> None:
        meta = msg.file
        with self._lock:
            pending = self._pending.get(msg.req_id) if msg.req_id else None
            requester = self._registry.get(pending.requester) if pending else None
            if pending is not None and meta["index"] == meta["total"] - 1:
                pending.files_done.add(msg.id)
        if pending is None or requester is None or msg.to != pending.requester:
            if meta["index"] == 0:
                self._event("warn", f"Arquivo do bot descartado (pedido {msg.req_id} inexistente ou de outro usuário)")
            return
        if meta["index"] == 0:
            self._record(replace(msg, content=describe(meta)))
        requester.send(replace(msg, sender=session.name))

    def _fail_request(self, req_id: str, pending: PendingRequest, reason: str) -> None:
        with self._lock:
            requester = self._registry.get(pending.requester)
        err = protocol.make(
            MsgType.BOT_ERR, SERVER, reason, to=pending.requester, req_id=req_id
        )
        self._record(err)
        self._event("warn", f"Requisição {req_id} de {pending.requester} falhou: {reason}")
        if requester is not None:
            requester.send(err)

    def _watchdog(self) -> None:
        while not self._stop.wait(WATCHDOG_INTERVAL):
            self.expire_pending(time.monotonic())

    def expire_pending(self, now: float) -> int:
        with self._lock:
            expired = [(rid, p) for rid, p in self._pending.items() if p.deadline <= now]
            for rid, _ in expired:
                del self._pending[rid]
        for req_id, pending in expired:
            self._fail_request(req_id, pending, "O bot não respondeu a tempo")
        return len(expired)

    # ---- sending helpers -------------------------------------------------------------------

    def _broadcast(self, msg: Message) -> None:
        if msg.type is MsgType.MSG and msg.id:
            self._log.add(LoggedMessage(msg.id, msg.sender, display_text(msg.content, msg.files), msg.ts))
        self._record(msg)
        with self._lock:
            targets = list(self._registry.values())
        for target in targets:
            target.send(msg)

    def _broadcast_users(self) -> None:
        # Snapshot and send under one ordering lock: otherwise two threads could snapshot
        # A then B but deliver B's newer list first, leaving clients with a stale roster.
        with self._users_lock:
            with self._lock:
                users = [(name, s.role) for name, s in self._registry.items()]
                targets = list(self._registry.values())
            msg = protocol.make(MsgType.USERS, SERVER, protocol.users_content(users))
            for target in targets:
                target.send(msg)

    def _system_message(self, text: str) -> None:
        self._broadcast(protocol.make(MsgType.MSG, SERVER, text, id=new_id()))

    def _error(self, session: ClientSession, text: str) -> None:
        session.send(protocol.make(MsgType.ERROR, SERVER, text, to=session.name))

    def _count_sent(self, session: ClientSession) -> None:
        with self._lock:
            session.messages_sent += 1
        self._publish_participants()

    # ---- observer plumbing -----------------------------------------------------------------

    def _record(self, msg: Message) -> None:
        with self._lock:
            self._routed_count += 1
        self._observer.on_routed(msg)
        self._publish_stats()

    def _event(self, level: str, text: str) -> None:
        self._observer.on_event(time.time(), level, text)

    def _publish_participants(self) -> None:
        self._observer.on_participants(self.participants())
        self._publish_stats()

    def _publish_stats(self) -> None:
        with self._lock:
            counts = (len(self._registry), self._routed_count, len(self._pending))
        self._observer.on_stats(*counts)
