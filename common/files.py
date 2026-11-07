from __future__ import annotations

import base64
import binascii
import mimetypes
import re
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

from common import protocol
from common.protocol import FILE_CHUNK_BYTES, MAX_FILE_BYTES, MAX_NAME_LEN, Message, MsgType

# Pin the common types: on Windows the registry would otherwise decide (e.g. .csv -> application/vnd.ms-excel).
for _mime, _ext in (
    ("text/markdown", ".md"),
    ("text/csv", ".csv"),
    ("text/plain", ".txt"),
    ("application/json", ".json"),
    ("application/pdf", ".pdf"),
):
    mimetypes.add_type(_mime, _ext)

_UNSAFE = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


class FileTransferError(ValueError):
    """A FILE chunk is inconsistent with the transfer it belongs to."""


@dataclass(frozen=True)
class ReceivedFile:
    id: str
    name: str
    mime: str
    data: bytes


def new_file_id() -> str:
    return uuid.uuid4().hex[:12]


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def safe_filename(name: str) -> str:
    """A bare file name that is safe to create on disk (no directories, no reserved characters)."""
    base = _UNSAFE.sub("_", name.replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    if len(base) > MAX_NAME_LEN:
        stem, dot, ext = base.rpartition(".")
        base = (stem[: MAX_NAME_LEN - len(ext) - 1] + dot + ext) if dot and len(ext) < 10 else base[:MAX_NAME_LEN]
    return base or "arquivo"


def describe(entry: dict) -> str:
    return f"{entry['name']} ({format_size(entry['size'])})"


def display_text(content: str, files: list | None) -> str:
    """A message's text as it is quoted and transcribed: the text plus a note naming its attachments."""
    if not files:
        return content
    note = "[anexo: " + ", ".join(entry["name"] for entry in files) + "]"
    return f"{content} {note}".strip()


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def chunk_messages(
    sender: str,
    file_id: str,
    name: str,
    mime: str,
    data: bytes,
    *,
    to: str | None = None,
    req_id: str | None = None,
) -> Iterator[Message]:
    if not 0 < len(data) <= MAX_FILE_BYTES:
        raise FileTransferError(f"o arquivo deve ter entre 1 byte e {MAX_FILE_BYTES // (1024 * 1024)} MiB")
    total = protocol.chunk_count(len(data))
    for index in range(total):
        piece = data[index * FILE_CHUNK_BYTES : (index + 1) * FILE_CHUNK_BYTES]
        yield protocol.make(
            MsgType.FILE,
            sender,
            base64.b64encode(piece).decode("ascii"),
            to=to,
            req_id=req_id,
            id=file_id,
            file={"name": name, "size": len(data), "mime": mime, "index": index, "total": total},
        )


class FileAssembler:
    """Rebuilds files from FILE chunks, keyed by (sender, file id).

    Bounded on purpose: a peer cannot make us hold more than `max_bytes` of partial or unclaimed
    files, and anything not claimed within `ttl` seconds is dropped.
    """

    def __init__(self, max_bytes: int = 4 * MAX_FILE_BYTES, ttl: float = 300.0) -> None:
        self._max_bytes = max_bytes
        self._ttl = ttl
        # The receiver thread feeds chunks while worker threads claim finished files.
        self._lock = threading.Lock()
        self._partial: dict[tuple[str, str], dict] = {}
        self._done: dict[tuple[str, str], tuple[float, ReceivedFile]] = {}

    def feed(self, msg: Message, now: float | None = None) -> ReceivedFile | None:
        """Add one chunk; return the file when its last chunk arrives."""
        with self._lock:
            return self._feed(msg, time.monotonic() if now is None else now)

    def _feed(self, msg: Message, now: float) -> ReceivedFile | None:
        self._purge(now)
        meta, key = msg.file, (msg.sender, msg.id)
        if meta is None or msg.id is None:
            raise FileTransferError("bloco de arquivo sem metadados")
        state = self._partial.get(key)
        if meta["index"] == 0:
            if state is not None or key in self._done:
                raise FileTransferError("transferência de arquivo repetida")
            if self._held_bytes() + meta["size"] > self._max_bytes:
                raise FileTransferError("memória reservada para arquivos esgotada")
            state = self._partial[key] = {"meta": meta, "next": 0, "parts": [], "at": now}
        elif state is None:
            raise FileTransferError("bloco de arquivo fora de ordem")
        first = state["meta"]
        if any(meta[k] != first[k] for k in ("name", "size", "mime", "total")) or meta["index"] != state["next"]:
            del self._partial[key]
            raise FileTransferError("bloco de arquivo fora de ordem ou inconsistente")
        try:
            state["parts"].append(base64.b64decode(msg.content, validate=True))
        except (binascii.Error, ValueError):
            del self._partial[key]
            raise FileTransferError("bloco de arquivo com base64 inválido") from None
        state["next"] += 1
        if state["next"] < first["total"]:
            return None
        del self._partial[key]
        data = b"".join(state["parts"])
        if len(data) != first["size"]:
            raise FileTransferError("tamanho do arquivo não confere com o anunciado")
        received = ReceivedFile(msg.id, first["name"], first["mime"], data)
        self._done[key] = (now, received)
        return received

    def take(self, sender: str, file_id: str) -> ReceivedFile | None:
        with self._lock:
            entry = self._done.pop((sender, file_id), None)
        return entry[1] if entry else None

    def discard_sender(self, sender: str) -> None:
        with self._lock:
            for table in (self._partial, self._done):
                for key in [k for k in table if k[0] == sender]:
                    del table[key]

    def _held_bytes(self) -> int:
        partial = sum(state["meta"]["size"] for state in self._partial.values())
        return partial + sum(len(entry[1].data) for entry in self._done.values())

    def _purge(self, now: float) -> None:
        for key in [k for k, s in self._partial.items() if now - s["at"] > self._ttl]:
            del self._partial[key]
        for key in [k for k, (at, _) in self._done.items() if now - at > self._ttl]:
            del self._done[key]
