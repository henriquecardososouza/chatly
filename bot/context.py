from __future__ import annotations

import bisect
import re
import threading
from dataclasses import dataclass
from datetime import datetime

from common.files import display_text
from common.protocol import SERVER, Message, MsgType

WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")
_MD_INLINE = re.compile(r"([\\`*_\[\]<|~])")
_MD_LINE_MARKER = re.compile(r"(?m)^(\s*)([#>+\-])")
_MD_LINE_NUMBER = re.compile(r"(?m)^(\s*\d+)([.)])")


@dataclass(frozen=True)
class Line:
    ts: float
    sender: str
    text: str
    id: str | None = None

    def stamp(self) -> str:
        return datetime.fromtimestamp(self.ts).strftime("%d/%m/%Y %H:%M")

    def plain(self) -> str:
        if self.sender == SERVER:
            return f"[{self.stamp()}] (sistema) {self.text}"
        return f"[{self.stamp()}] {self.sender}: {self.text}"

    def markdown(self) -> str:
        text = escape_markdown(self.text).replace("\n", "  \n")
        if self.sender == SERVER:
            return f"*[{self.stamp()}] {text}*"
        return f"**[{self.stamp()}] {escape_markdown(self.sender)}:** {text}"


def escape_markdown(text: str) -> str:
    """Make text render literally in Markdown, escaping as little as possible so the source stays readable."""
    text = _MD_INLINE.sub(r"\\\1", text)
    # '#', '>', '-', '+' and '1.' only mean something at the start of a line.
    text = _MD_LINE_MARKER.sub(r"\1\\\2", text)
    return _MD_LINE_NUMBER.sub(r"\1\\\2", text)


class Transcript:
    """The public chat as the bot saw it (live messages plus the server's replay), oldest first."""

    def __init__(self, max_lines: int = 5000) -> None:
        self._max = max_lines
        self._lock = threading.Lock()
        self._lines: list[Line] = []
        self._seen: set[str] = set()

    def add(self, msg: Message) -> None:
        text = display_text(msg.content, msg.files)  # a shared file shows up as "[anexo: nome]"
        if msg.type is not MsgType.MSG or not text.strip():
            return
        line = Line(msg.ts, msg.sender, text, msg.id)
        with self._lock:
            if msg.id:
                if msg.id in self._seen:
                    return  # the replay can overlap with live messages
                self._seen.add(msg.id)
            # Replayed history may arrive after newer live messages, so keep the list ordered by time.
            bisect.insort(self._lines, line, key=lambda item: item.ts)
            while len(self._lines) > self._max:
                dropped = self._lines.pop(0)
                self._seen.discard(dropped.id)

    def lines(self) -> list[Line]:
        with self._lock:
            return list(self._lines)

    def render(self, max_chars: int) -> str:
        """Plain-text transcript for the prompt; when it does not fit, the oldest lines are left out."""
        lines = self.lines()
        kept: list[str] = []
        used = 0
        for line in reversed(lines):
            text = line.plain()
            if used + len(text) + 1 > max_chars and kept:
                kept.append("(mensagens anteriores omitidas por limite de tamanho)")
                break
            kept.append(text)
            used += len(text) + 1
        return "\n".join(reversed(kept))

    def markdown(self) -> str:
        """The whole conversation, verbatim, for the {{conversa}} placeholder in generated files."""
        return "\n\n".join(line.markdown() for line in self.lines()) or "*(nenhuma mensagem registrada)*"


def build_context(
    transcript: Transcript,
    requester: str,
    users: list[tuple[str, str]],
    max_chars: int,
    now: datetime | None = None,
) -> str:
    now = now or datetime.now()
    people = ", ".join(name for name, role in users if role != "bot") or requester
    parts = [
        "Contexto desta conversa (use somente quando for relevante para a pergunta; não o mencione por iniciativa própria):",
        f"- Agora: {WEEKDAYS[now.weekday()]}, {now.strftime('%d/%m/%Y %H:%M')} (horário local).",
        f"- Você está conversando com: {requester}.",
        f"- Pessoas no chat agora: {people}.",
    ]
    history = transcript.render(max_chars)
    if history:
        parts += ["", "Mensagens públicas do chat, da mais antiga para a mais recente:", history]
    else:
        parts += ["", "Ainda não há mensagens públicas no chat."]
    return "\n".join(parts)
