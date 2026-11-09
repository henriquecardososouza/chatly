"""One browser = one chat client.

A `WebSession` owns a `NetClient` (the same network core as the Qt client) and turns the protocol messages it
receives into the small JSON events the web page draws. It mirrors what `client.gui.chat_window.ChatWindow`
does for the Qt window: bubbles, quotes, the "Pensando…" placeholder, files, reconnection notices.

`emit` is called from the network threads; the caller must make it thread-safe (the web app hands the event
to its asyncio loop).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from ssl import SSLContext

from client.netclient import NetClient, UploadFile
from common import protocol
from common.commands import is_history_command
from common.files import FileAssembler, FileTransferError, guess_mime, safe_filename
from common.protocol import MAX_FILE_BYTES, MAX_FILES_PER_MESSAGE, SERVER, Message, MsgType, ProtocolError

MAX_STORED_BYTES = 60 * 1024 * 1024  # files received and kept for download, per session
MAX_PENDING_BYTES = 5 * MAX_FILE_BYTES  # files the user attached and has not sent yet
REMEMBERED_MESSAGES = 2000
NAME_TAKEN = "já está em uso"
RETRY_DELAY = 0.3
MAX_NAME_RETRIES = 6


class UploadRefused(Exception):
    """An attachment cannot be accepted; the message is pt-BR text for the user."""


@dataclass
class StoredFile:
    name: str
    mime: str
    data: bytes


def quote_of(msg: Message) -> dict | None:
    return {"from": msg.quote["from"], "text": msg.quote["content"]} if msg.quote else None


class WebSession:
    def __init__(
        self,
        name: str,
        host: str,
        port: int,
        ssl_context: SSLContext | None,
        bot_name: str,
        emit: Callable[[dict], None],
        retry_taken_name: bool = False,
    ) -> None:
        self.id = uuid.uuid4().hex  # unguessable: it is the key to this browser's uploads and downloads
        self.name = name
        self.bot_name = bot_name
        self._emit = emit
        self._host, self._port, self._ssl_context = host, port, ssl_context
        self._retry_taken_name = retry_taken_name
        self._name_retries = 0
        self._lock = threading.RLock()
        self._closed = False
        self._announced = False
        self._was_connected = False
        self._connection_lost = False
        self._questions: dict[str, str] = {}
        self._assembler = FileAssembler()
        self._received: dict[tuple[str, str], str] = {}  # (sender, file id) -> download token
        self._downloads: OrderedDict[str, StoredFile] = OrderedDict()
        self._stored_bytes = 0
        self._uploads: dict[str, UploadFile] = {}  # attached by the browser, not sent yet
        self._bot_message_ids: OrderedDict[str, None] = OrderedDict()
        self._net = self._new_client()

    # ---- lifecycle -------------------------------------------------------------------------

    @property
    def uses_tls(self) -> bool:
        return self._net.uses_tls

    def start(self) -> None:
        self._net.start()

    def close(self, notice: str | None = None) -> None:
        """End the session: leave the chat (the server announces it) and drop every file held for it.

        `notice` is shown to the page when it is still connected (e.g. its tab was replaced by another).
        """
        with self._lock:
            if self._closed:
                return
            if notice:
                self._send_event({"t": "closed", "reason": notice})
            self._closed = True
        self._net.stop()
        self._net.join(1.0)
        with self._lock:
            self._uploads.clear()
            self._downloads.clear()
            self._stored_bytes = 0

    def _new_client(self) -> NetClient:
        return NetClient(
            self._host,
            self._port,
            self.name,
            self._ssl_context,
            on_state=self._on_state,
            on_message=self._on_message,
            on_login_failed=self._on_login_failed,
            on_send_failed=lambda text: self._add("error", text),
        )

    def _send_event(self, event: dict) -> None:
        if not self._closed:
            self._emit(event)

    # ---- network callbacks (receiver/writer threads) ---------------------------------------

    def _on_state(self, state: str) -> None:
        with self._lock:
            self._send_event({"t": "state", "state": state})
            if state == "connected":
                if not self._announced:
                    self._announced = True
                    self._send_event(
                        {
                            "t": "ready",
                            "session": self.id,
                            "name": self.name,
                            "bot": self.bot_name,
                            "tls": self.uses_tls,
                            "limits": {"max_file": MAX_FILE_BYTES, "max_files": MAX_FILES_PER_MESSAGE},
                        }
                    )
                if self._connection_lost:
                    self._add("system", "Reconectado")
                self._connection_lost = False
                self._was_connected = True
            elif state == "reconnecting" and self._was_connected:
                self._was_connected = False
                self._connection_lost = True
                self._add("error", "Conexão perdida. Tentando reconectar…")
                self._abandon_bot_requests("A conexão caiu antes de o bot responder")

    def _on_login_failed(self, reason: str) -> None:
        # After a reload the previous session of this tab may still be leaving: wait for the name to be freed.
        if self._retry_taken_name and NAME_TAKEN in reason and self._name_retries < MAX_NAME_RETRIES:
            self._name_retries += 1
            threading.Timer(RETRY_DELAY, self._restart_client).start()
            return
        self._send_event({"t": "login_failed", "reason": reason})

    def _restart_client(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._net = self._new_client()
        self._net.start()

    def _on_message(self, msg: Message) -> None:
        me = self.name
        with self._lock:
            if msg.type is MsgType.USERS:
                try:
                    users = [{"name": n, "role": r} for n, r in protocol.parse_users(msg.content)]
                except ProtocolError:
                    return
                self._send_event({"t": "users", "users": users, "me": me})
            elif msg.type is MsgType.MSG:
                kind = "system" if msg.sender == SERVER else "own" if msg.sender == me else "other"
                self._add(
                    kind, msg.content, msg.sender, msg.ts, id=msg.id, quote=quote_of(msg), files=self._chips(msg),
                    placed=True,
                )
            elif msg.type is MsgType.DM:
                kind = "own" if msg.sender == me else "other"
                self._add(
                    kind, msg.content, msg.sender, msg.ts, private_to=msg.to, id=msg.id, quote=quote_of(msg),
                    files=self._chips(msg), placed=True,
                )
            elif msg.type is MsgType.BOT_REQ:
                question = msg.content or "(anexos)"
                self._questions[msg.req_id] = question
                text = f"@{self.bot_name} {msg.content}".rstrip()
                self._add("own", text, me, msg.ts, quote=quote_of(msg), files=self._chips(msg), placed=True)
                self._add("thinking", "", self.bot_name, msg.ts, req_id=msg.req_id, question=question)
            elif msg.type is MsgType.FILE:
                self._receive_file(msg)
            elif msg.type is MsgType.BOT_RESP:
                self._resolve(msg, "bot")
            elif msg.type is MsgType.BOT_ERR:
                self._resolve(msg, "error")
            elif msg.type is MsgType.ERROR:
                self._add("error", msg.content, msg.sender, msg.ts)

    # ---- building events -------------------------------------------------------------------

    def _view(
        self,
        kind: str,
        text: str,
        sender: str = "",
        ts: float | None = None,
        *,
        private_to: str | None = None,
        question: str | None = None,
        quote: dict | None = None,
        req_id: str | None = None,
        id: str | None = None,
        files: list | None = None,
        placed: bool = False,
    ) -> dict:
        reply = None
        if kind in ("own", "other", "bot") and id is not None:
            # How a reply to this message must be sent (the same rules as the Qt window's "Responder").
            if kind == "bot":
                reply = {"dm": None, "bot": True}
            elif private_to:
                reply = {"dm": sender if sender != self.name else private_to, "bot": False}
            else:
                reply = {"dm": None, "bot": False}
        return {
            "id": id,
            "kind": kind,
            "text": text,
            "sender": sender,
            "ts": ts or time.time(),
            "private_to": private_to,
            "question": question,
            "quote": quote,
            "req_id": req_id,
            "files": files or [],
            "reply": reply,
            # `ts` is the server's clock: the page keeps such messages in time order (replayed history goes up)
            "placed": placed,
        }

    def _add(self, kind: str, text: str, sender: str = "", ts: float | None = None, **fields: object) -> None:
        view = self._view(kind, text, sender, ts, **fields)
        self._send_event({"t": "msg", "m": view})

    def _chips(self, msg: Message) -> list[dict]:
        """File buttons of a message: ours are only labels, received ones link to a download."""
        mine = msg.sender == self.name
        chips = []
        for entry in msg.files or []:
            token = None if mine else self._received.pop((msg.sender, entry["id"]), None)
            state = "own" if mine else "ready" if token else "missing"
            url = f"/download/{self.id}/{token}" if token else None
            chips.append({"name": entry["name"], "size": entry["size"], "url": url, "state": state})
        return chips

    def _resolve(self, msg: Message, kind: str) -> None:
        question = self._questions.pop(msg.req_id, None) if msg.req_id else None
        view = self._view(
            kind,
            msg.content,
            msg.sender,
            msg.ts,
            private_to=self.name if kind == "bot" else None,
            question=question,
            id=msg.id,
            files=self._chips(msg),
        )
        if kind == "bot" and msg.id:
            self._bot_message_ids[msg.id] = None
            while len(self._bot_message_ids) > REMEMBERED_MESSAGES:
                self._bot_message_ids.popitem(last=False)
        if msg.req_id:
            self._send_event({"t": "resolve", "req_id": msg.req_id, "m": view})
        else:  # e.g. "o bot está offline": there is no placeholder to replace
            self._send_event({"t": "msg", "m": view})

    def _abandon_bot_requests(self, reason: str) -> None:
        for req_id, question in list(self._questions.items()):
            view = self._view("error", reason, "server", question=question)
            self._send_event({"t": "resolve", "req_id": req_id, "m": view})
        self._questions.clear()

    # ---- files received --------------------------------------------------------------------

    def _receive_file(self, msg: Message) -> None:
        try:
            received = self._assembler.feed(msg)
        except FileTransferError:
            return  # a broken transfer never completes; the message then shows the file as unavailable
        if received is None:
            return
        self._assembler.take(msg.sender, received.id)
        token = uuid.uuid4().hex
        self._downloads[token] = StoredFile(received.name, received.mime, received.data)
        self._stored_bytes += len(received.data)
        self._received[(msg.sender, received.id)] = token
        while self._stored_bytes > MAX_STORED_BYTES and len(self._downloads) > 1:  # keep the newest
            _, dropped = self._downloads.popitem(last=False)
            self._stored_bytes -= len(dropped.data)

    def download(self, token: str) -> StoredFile | None:
        with self._lock:
            return self._downloads.get(token)

    # ---- attachments (HTTP upload) ---------------------------------------------------------

    def add_upload(self, name: str, data: bytes) -> dict:
        """Accept a file the browser attached. It is sent only when a message claims it."""
        safe = safe_filename(name)
        with self._lock:
            if not 0 < len(data) <= MAX_FILE_BYTES:
                raise UploadRefused(f"O arquivo deve ter de 1 byte a {MAX_FILE_BYTES // (1024 * 1024)} MB.")
            if len(self._uploads) >= MAX_FILES_PER_MESSAGE:
                raise UploadRefused(f"Você pode anexar no máximo {MAX_FILES_PER_MESSAGE} arquivos por mensagem.")
            if sum(len(f.data) for f in self._uploads.values()) + len(data) > MAX_PENDING_BYTES:
                raise UploadRefused("Os anexos somam mais do que o limite permitido.")
            upload_id = uuid.uuid4().hex[:12]
            self._uploads[upload_id] = UploadFile(safe, data=data)
        return {"id": upload_id, "name": safe, "size": len(data), "mime": guess_mime(safe)}

    def remove_upload(self, upload_id: str) -> None:
        with self._lock:
            self._uploads.pop(upload_id, None)

    # ---- commands from the browser ---------------------------------------------------------

    def handle_command(self, command: dict) -> None:
        # Everything here comes from a browser: trust nothing about types.
        kind = command.get("t")
        if kind == "send":
            text, dm, reply_to, uploads = (command.get(key) for key in ("text", "dm", "reply_to", "uploads"))
            self._send(
                text if isinstance(text, str) else "",
                dm if isinstance(dm, str) else None,
                reply_to if isinstance(reply_to, str) else None,
                [u for u in uploads if isinstance(u, str)] if isinstance(uploads, list) else [],
            )
        elif kind == "unattach" and isinstance(command.get("id"), str):
            self.remove_upload(command["id"])

    def _send(self, text: str, dm_target: str | None, reply_to: str | None, upload_ids: list[str]) -> None:
        """The same decisions as the Qt window's send: who gets the text, who gets the files, when the bot is asked."""
        text = text.strip()
        with self._lock:
            if not self._net.connected:
                self._add("error", "Sem conexão com o servidor. Aguarde a reconexão.")
                return
            missing = [u for u in upload_ids if u not in self._uploads]
            if missing or len(upload_ids) > MAX_FILES_PER_MESSAGE:
                self._add("error", "Um dos anexos não está mais disponível; anexe-o novamente.")
                return
            if not text and not upload_ids:
                return
            if text and not upload_ids and is_history_command(text):
                # A command is always a public message that the server carries out, even in a private conversation.
                self._net.send_text(text)
                return
            files = [self._uploads.pop(u) for u in upload_ids]
            replying_to_bot = reply_to in self._bot_message_ids

        prefix = f"@{self.bot_name} "
        if files and text == f"@{self.bot_name}":
            text = prefix  # "@bot" alone, with files: keep the trailing space the server looks for
        if replying_to_bot and text and not text.startswith(prefix):
            text = prefix + text  # answering the bot's answer is asking the bot again
        if files:
            # Files follow the message: a private conversation keeps them private, an explicit @bot hands them
            # to the bot, anything else shares them with everyone. A file alone never calls the bot.
            if dm_target:
                to, as_dm = dm_target, True
            elif text.startswith(prefix):
                to, as_dm = self.bot_name, False
            else:
                to, as_dm = None, False
            self._net.send_with_files(text, files, reply_to, to, as_dm)
        else:
            self._net.send_text(text, to=dm_target, reply_to=reply_to)
