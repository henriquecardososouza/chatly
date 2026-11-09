from __future__ import annotations

import json
import re
import struct
import time
from dataclasses import dataclass
from enum import Enum

VERSION = 1
MAX_FRAME = 64 * 1024
HEADER = struct.Struct(">I")
SERVER = "server"
# What the server says to someone it kicked, and to anyone who then tries that name: clients stop retrying on it.
BANNED = "Usuário banido do servidor"

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
ROLES = ("human", "bot")


class ProtocolError(ValueError):
    """O outro lado enviou algo que viola o enquadramento ou o esquema do envelope."""


class MsgType(str, Enum):
    HELLO = "HELLO"
    WELCOME = "WELCOME"
    ERROR = "ERROR"
    USERS = "USERS"
    MSG = "MSG"
    DM = "DM"
    BOT_REQ = "BOT_REQ"
    BOT_RESP = "BOT_RESP"
    BOT_ERR = "BOT_ERR"
    FILE = "FILE"
    LEAVE = "LEAVE"


# File transfer limits. A chunk is base64-encoded inside the JSON body, so 32 KiB of file data
# (about 43 KiB of text) always fits in one 64 KiB frame.
MAX_FILE_BYTES = 10 * 1024 * 1024
FILE_CHUNK_BYTES = 32 * 1024
MAX_FILES_PER_MESSAGE = 5
MAX_NAME_LEN = 120
MAX_CHUNK_CHARS = (FILE_CHUNK_BYTES + 2) // 3 * 4


def chunk_count(size: int) -> int:
    return -(-size // FILE_CHUNK_BYTES)


@dataclass(frozen=True)
class Message:
    """One protocol envelope. The optional fields are omitted from the wire when they are None."""

    type: MsgType
    sender: str
    content: str = ""
    to: str | None = None
    req_id: str | None = None
    ts: float = 0.0
    v: int = VERSION
    id: str | None = None  # message id (MSG/DM/BOT_RESP/BOT_ERR) or file id (FILE)
    reply_to: str | None = None  # id of the message being answered
    quote: dict | None = None  # {"from", "content"} of the replied message, filled in by the server
    files: list | None = None  # attachments: [{"id", "name", "size", "mime"}]
    file: dict | None = None  # FILE chunk metadata: {"name", "size", "mime", "index", "total"}

    def to_dict(self) -> dict:
        data = {
            "v": self.v,
            "type": self.type.value,
            "req_id": self.req_id,
            "from": self.sender,
            "to": self.to,
            "content": self.content,
            "ts": self.ts,
        }
        for key in ("id", "reply_to", "quote", "files", "file"):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        return data


def make(
    type: MsgType,
    sender: str,
    content: str = "",
    *,
    to: str | None = None,
    req_id: str | None = None,
    id: str | None = None,
    reply_to: str | None = None,
    quote: dict | None = None,
    files: list | None = None,
    file: dict | None = None,
) -> Message:
    return Message(
        type=type,
        sender=sender,
        content=content,
        to=to,
        req_id=req_id,
        ts=time.time(),
        id=id,
        reply_to=reply_to,
        quote=quote,
        files=files,
        file=file,
    )


def pack_frame(body: bytes) -> bytes:
    if len(body) > MAX_FRAME:
        raise ProtocolError(f"quadro de {len(body)} bytes excede o limite de {MAX_FRAME} bytes")
    return HEADER.pack(len(body)) + body


def unpack_length(header: bytes) -> int:
    (length,) = HEADER.unpack(header)
    if length > MAX_FRAME:
        raise ProtocolError(f"quadro anunciado de {length} bytes excede o limite de {MAX_FRAME} bytes")
    return length


def encode(msg: Message) -> bytes:
    body = json.dumps(msg.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return pack_frame(body)


def _optional_str(data: dict, key: str) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise ProtocolError(f"o campo '{key}' deve ser texto ou nulo")
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _file_fields(entry: object, extra: tuple[str, ...] = ()) -> dict:
    if not isinstance(entry, dict):
        raise ProtocolError("metadados de arquivo devem ser um objeto")
    name, mime, size = entry.get("name"), entry.get("mime"), entry.get("size")
    if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME_LEN:
        raise ProtocolError("nome de arquivo inválido")
    if not isinstance(mime, str) or len(mime) > 100:
        raise ProtocolError("tipo MIME de arquivo inválido")
    if not _is_int(size) or not 0 < size <= MAX_FILE_BYTES:
        raise ProtocolError(f"tamanho de arquivo inválido (máximo {MAX_FILE_BYTES // (1024 * 1024)} MiB)")
    clean = {"name": name, "mime": mime, "size": size}
    for key in extra:
        clean[key] = entry.get(key)
    return clean


def _parse_files(value: object) -> list | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_FILES_PER_MESSAGE:
        raise ProtocolError(f"'files' deve ser uma lista de até {MAX_FILES_PER_MESSAGE} arquivos")
    files = []
    for entry in value:
        clean = _file_fields(entry, ("id",))
        if not isinstance(clean["id"], str) or not 0 < len(clean["id"]) <= 64:
            raise ProtocolError("identificador de arquivo inválido")
        files.append(clean)
    return files


def _parse_chunk_meta(value: object) -> dict | None:
    if value is None:
        return None
    clean = _file_fields(value, ("index", "total"))
    index, total = clean["index"], clean["total"]
    if not _is_int(index) or not _is_int(total) or total != chunk_count(clean["size"]) or not 0 <= index < total:
        raise ProtocolError("numeração de blocos de arquivo inválida")
    return clean


def _parse_quote(value: object) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("from"), str) or not isinstance(value.get("content"), str):
        raise ProtocolError("'quote' deve conter 'from' e 'content' em texto")
    return {"from": value["from"], "content": value["content"]}


def decode(body: bytes) -> Message:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"o corpo do quadro não é JSON UTF-8 válido: {exc}") from exc
    if not isinstance(data, dict):
        raise ProtocolError("o corpo do quadro deve ser um objeto JSON")
    if data.get("v") != VERSION:
        raise ProtocolError(f"versão de protocolo não suportada: {data.get('v')!r}")
    try:
        msg_type = MsgType(data.get("type"))
    except ValueError as exc:
        raise ProtocolError(f"tipo de mensagem desconhecido: {data.get('type')!r}") from exc
    sender = data.get("from")
    content = data.get("content")
    ts = data.get("ts")
    if not isinstance(sender, str):
        raise ProtocolError("o campo 'from' deve ser texto")
    if not isinstance(content, str):
        raise ProtocolError("o campo 'content' deve ser texto")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise ProtocolError("o campo 'ts' deve ser numérico")
    msg_id = _optional_str(data, "id")
    if msg_id is not None and not 0 < len(msg_id) <= 64:
        raise ProtocolError("identificador de mensagem inválido")
    file_meta = _parse_chunk_meta(data.get("file"))
    if msg_type is MsgType.FILE:
        if file_meta is None or msg_id is None:
            raise ProtocolError("FILE exige 'id' e 'file'")
        if len(content) > MAX_CHUNK_CHARS:
            raise ProtocolError("bloco de arquivo grande demais")
    return Message(
        type=msg_type,
        sender=sender,
        content=content,
        to=_optional_str(data, "to"),
        req_id=_optional_str(data, "req_id"),
        ts=float(ts),
        id=msg_id,
        reply_to=_optional_str(data, "reply_to"),
        quote=_parse_quote(data.get("quote")),
        files=_parse_files(data.get("files")),
        file=file_meta,
    )


def hello_content(name: str, role: str, since: float | None = None) -> str:
    """HELLO body. `since` is only sent by a client that is *reconnecting* and already has the chat up to that
    timestamp: the server then sends just what came after it. Without it, a name the server already knows is
    treated as a new window and gets everything it received before."""
    data: dict = {"name": name, "role": role}
    if since is not None:
        data["since"] = since
    return json.dumps(data)


def parse_hello_since(content: str) -> float | None:
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    since = data.get("since") if isinstance(data, dict) else None
    return float(since) if isinstance(since, (int, float)) and not isinstance(since, bool) else None


def parse_hello(content: str) -> tuple[str, str]:
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ProtocolError("o conteúdo de HELLO deve ser JSON") from exc
    if not isinstance(data, dict):
        raise ProtocolError("o conteúdo de HELLO deve ser um objeto JSON")
    name, role = data.get("name"), data.get("role")
    if not isinstance(name, str) or not NAME_RE.match(name) or name == SERVER:
        raise ProtocolError("Nome inválido: use de 1 a 32 letras, dígitos, '_', '.' ou '-'")
    if role not in ROLES:
        raise ProtocolError(f"Papel inválido: {role!r}")
    return name, role


def users_content(users: list[tuple[str, str]]) -> str:
    return json.dumps([{"name": n, "role": r} for n, r in users])


def parse_users(content: str) -> list[tuple[str, str]]:
    try:
        return [(u["name"], u["role"]) for u in json.loads(content)]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ProtocolError("conteúdo de USERS malformado") from exc
