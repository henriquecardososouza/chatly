"""Slash commands typed in the chat box, and the spans both front ends highlight while the person types.

`/enviar-historico @usuário` is a MSG like any other on the wire; the server recognises it, does not broadcast it,
and sends the chat history to that person. The Qt window and the web page paint the command and the @name with
badges using `highlight_spans`; `web/static/app.js` repeats the same two patterns, and the tests keep them in step.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from common.protocol import NAME_RE

HISTORY_COMMAND = "/enviar-historico"
HISTORY_USAGE = f"Uso: {HISTORY_COMMAND} @usuário"

_HISTORY = re.compile(r"^\s*/enviar-historico(?=\s|$)(.*)$", re.DOTALL)
_HISTORY_SPANS = re.compile(r"^\s*(/enviar-historico)(?=\s|$)(?:\s+(@[A-Za-z0-9_.-]{1,32})(?=\s|$))?")


@dataclass(frozen=True)
class HistoryRequest:
    """A parsed `/enviar-historico`: either a valid target or the reason it cannot be used."""

    target: str | None = None
    problem: str | None = None


def is_history_command(text: str) -> bool:
    return _HISTORY.match(text) is not None


def parse_history_command(text: str) -> HistoryRequest | None:
    """None when `text` is not the command at all (a normal message); otherwise the target or the problem."""
    match = _HISTORY.match(text)
    if match is None:
        return None
    arguments = match.group(1).split()
    if len(arguments) != 1:
        return HistoryRequest(problem=HISTORY_USAGE)
    name = arguments[0].removeprefix("@")
    if not NAME_RE.match(name):
        return HistoryRequest(problem=f"'{name}' não é um nome de usuário válido. {HISTORY_USAGE}")
    return HistoryRequest(target=name)


def highlight_spans(text: str, bot_name: str, private: bool = False) -> list[tuple[int, int, str]]:
    """Ranges of `text` to paint as badges: (start, end, "command" | "mention"), in order.

    - `/enviar-historico` at the start is a "command", and the `@name` right after it a "mention".
    - `@bot` at the start is a "mention": that message will be a question to the bot. Not in a private
      conversation, where a message never reaches the bot.
    """
    command = _HISTORY_SPANS.match(text)
    if command:
        spans = [(command.start(1), command.end(1), "command")]
        if command.group(2):
            spans.append((command.start(2), command.end(2), "mention"))
        return spans
    if not private:
        mention = re.match(rf"^\s*(@{re.escape(bot_name)})(?=\s|$)", text)
        if mention:
            return [(mention.start(1), mention.end(1), "mention")]
    return []


# ---- the suggestion menu that opens when someone types "/" or "@" ---------------------------------------------------


@dataclass(frozen=True)
class CommandInfo:
    name: str  # with the slash
    hint: str  # what it does, shown beside it in the menu


COMMANDS = (CommandInfo(HISTORY_COMMAND, "Envia o histórico do chat a quem entrou depois"),)

_COMMAND_TOKEN = re.compile(r"^\s*(/[A-Za-z-]*)$")
_MENTION_TOKEN = re.compile(r"(?:^|\s)(@[A-Za-z0-9_.-]*)$")


@dataclass(frozen=True)
class Completion:
    """What the person is typing right now that the menu can finish: text[start:end] is the `/command` or `@name`."""

    kind: str  # "command" | "mention"
    start: int
    end: int
    query: str  # what was typed after the "/" or "@"


def find_completion(text: str, cursor: int | None = None) -> Completion | None:
    """The `/command` (only at the very start of the message) or `@name` ending at the cursor, if there is one."""
    cursor = len(text) if cursor is None else cursor
    before = text[:cursor]
    command = _COMMAND_TOKEN.match(before)
    if command:
        return Completion("command", command.start(1), cursor, command.group(1)[1:])
    mention = _MENTION_TOKEN.search(before)
    if mention:
        return Completion("mention", mention.start(1), cursor, mention.group(1)[1:])
    return None


def command_options(query: str) -> list[CommandInfo]:
    return [c for c in COMMANDS if c.name[1:].startswith(query.lower())]


def mention_options(query: str, users: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The people (name, role) whose name matches `query`: names that start with it first, the bot ahead of humans."""
    needle = query.lower()
    starts, contains = [], []
    for name, role in users:
        low = name.lower()
        if low.startswith(needle):
            starts.append((name, role))
        elif needle in low:
            contains.append((name, role))
    order = lambda user: (user[1] != "bot", user[0].lower())  # noqa: E731
    return sorted(starts, key=order) + sorted(contains, key=order)


def apply_completion(text: str, completion: Completion, choice: str) -> tuple[str, int]:
    """Replace the typed token with the chosen `/command` or `@name`; returns the new text and cursor position.

    A command leaves an `@` after it, which opens the list of people straight away (every command takes a person).
    A name is followed by a space.
    """
    rest = text[completion.end :]
    if completion.kind == "command":
        inserted = f"{choice} @"
    else:
        inserted = f"@{choice}" + ("" if rest.startswith(" ") else " ")
    new = text[: completion.start] + inserted + rest
    cursor = completion.start + len(inserted) + (1 if completion.kind == "mention" and rest.startswith(" ") else 0)
    return new, cursor
