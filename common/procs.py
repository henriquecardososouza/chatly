"""Starting and stopping the other Chatly processes, whether we run from source or from a compiled build.

From source a component is `python -m server.main`. A compiled build is one program that contains every component,
so the same thing is `chatly-console.exe server` (see `chatly/components.py`).

A compiled build has two executables made from the same code: `chatly.exe`, which has no console window (what a person
opens), and `chatly-console.exe`, which has one. The processes the server window starts are run as the console one,
without showing its window (`CREATE_NO_WINDOW`), because only a console program can have its output read: that is how
the bot's messages and errors reach the server window.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from common.paths import FROZEN

# module name (as in `python -m <module>`) -> the subcommand of the compiled executable
SUBCOMMANDS = {"server.main": "server", "client.main": "client", "bot.main": "bot", "web": "web"}
CONSOLE_NAME = "chatly-console.exe"
CREATE_NO_WINDOW = 0x08000000  # subprocess.CREATE_NO_WINDOW, which only exists on Windows


def console_executable() -> str:
    """The executable that starts a component: the console build beside this one when compiled, else this Python."""
    if FROZEN:
        sibling = Path(sys.executable).with_name(CONSOLE_NAME)
        if sibling.exists():
            return str(sibling)
    return sys.executable


def module_command(module: str, *args: str, python: str | None = None) -> list[str]:
    """The command line that runs `module` with `args`. An explicit `python` always means `python -m module`."""
    if python is None and FROZEN:
        return [console_executable(), SUBCOMMANDS[module], *args]
    return [python or sys.executable, "-m", module, *args]


def spawn(command: list[str], cwd: str | Path | None = None, capture: bool = False) -> subprocess.Popen:
    """Start a helper process of the server window, without a console window of its own.

    With `capture`, its output (both streams, as text) is a pipe to read; otherwise it is discarded. Either way it does
    not share this process's console, so a program that has none (the windowed .exe) can start it all the same.
    """
    options: dict = {"cwd": cwd, "stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        options["creationflags"] = CREATE_NO_WINDOW
    if capture:
        options.update(
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
        )
    else:
        options.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return subprocess.Popen(command, **options)


def terminate_tree(process: subprocess.Popen) -> None:
    """Stop a process and whatever it started (a server window's clients and bot)."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    else:
        process.terminate()
