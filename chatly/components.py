"""Runs one component by name: `chatly.exe server|client|bot|web ...` (also `python -m chatly server ...`).

A compiled build has a single executable, so each component is a subcommand of it. The imports are inside the
functions on purpose: the packager follows them to include every component, and only the one asked for is loaded.
"""

from __future__ import annotations

import io
import sys

COMPONENTS = ("server", "client", "bot", "web")


class _NullStream(io.TextIOBase):
    """A stream that takes everything and says it is not a terminal (the NUL device claims to be one on Windows)."""

    def write(self, text: str) -> int:
        return len(text)

    def isatty(self) -> bool:
        return False


def ensure_std_streams() -> None:
    """A program built without a console (chatly.exe) starts with no stdout, stderr or stdin at all.

    Code that prints, and libraries that ask the stream whether it is a terminal (uvicorn does), would fail on `None`,
    so give them somewhere harmless to write.
    """
    if sys.stdout is None:
        sys.stdout = _NullStream()
    if sys.stderr is None:
        sys.stderr = _NullStream()
    if sys.stdin is None:
        sys.stdin = io.StringIO("")
    # When our output is read by another program (the server window reads the bot's), say it in UTF-8 and flush at
    # every line: a compiled program ignores PYTHONIOENCODING and PYTHONUNBUFFERED, and a pipe would otherwise hold
    # the text back in a buffer (the window would see nothing until the program ended) in the Windows code page.
    # A terminal keeps its own settings.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # a line is seen as it is written


def run_component(name: str, argv: list[str]) -> int:
    ensure_std_streams()
    sys.argv = [f"chatly {name}", *argv]  # each component parses its own command line
    if name == "server":
        from server.main import main
    elif name == "client":
        from client.main import main
    elif name == "bot":
        from bot.main import main
    elif name == "web":
        from web.main import main
    else:
        raise SystemExit(f"Componente desconhecido: {name}")
    result = main()
    return result if isinstance(result, int) else 0
