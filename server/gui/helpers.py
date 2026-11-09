from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from common.procs import spawn, terminate_tree


class HelperProcess(QObject):
    """A program the server window starts and stops on a button (the bot, the web interface).

    It runs as a process of its own with no console window; its output is read from a pipe, line by line, so the window
    can show it (a program without a console has nowhere else to show errors). `line` fires for each line of output and
    `ended` when the process ends on its own or is stopped, with its exit code and whether we stopped it on purpose.
    Events from a process that is no longer the current one (an earlier run) are ignored.
    """

    line = Signal(str)
    ended = Signal(int, bool)
    _output = Signal(object, str)  # reader thread -> this object, tagged with the process the line came from
    _finished = Signal(object, int)

    TAIL = 8  # lines kept, to explain a failure

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.process: subprocess.Popen | None = None
        self.tail: list[str] = []
        self._stopping = False
        self._closing = False
        self._output.connect(self._on_output)
        self._finished.connect(self._on_finished)

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self, command: list[str], cwd: str | Path | None = None) -> subprocess.Popen:
        """Start the program. Raises OSError if it cannot be started."""
        process = spawn(command, cwd=cwd, capture=True)
        self.process, self.tail, self._stopping = process, [], False
        threading.Thread(target=self._read, args=(process,), daemon=True, name="helper-output").start()
        return process

    def stop(self) -> None:
        """End it (and anything it started) without blocking the window."""
        process = self.process
        if process is None or process.poll() is not None:
            return
        self._stopping = True
        threading.Thread(target=terminate_tree, args=(process,), daemon=True).start()

    def kill(self) -> None:
        """End it now and report nothing more: the window is closing."""
        self._closing = True
        if self.process is not None:
            terminate_tree(self.process)

    def _read(self, process: subprocess.Popen) -> None:
        """Runs on its own thread; signals carry the data to the window's thread."""
        for text in process.stdout:
            if text.strip():
                self._output.emit(process, text.rstrip())
        self._finished.emit(process, process.wait())

    def _on_output(self, process: subprocess.Popen, text: str) -> None:
        if process is not self.process or self._closing:
            return
        self.tail = (self.tail + [text])[-self.TAIL :]
        self.line.emit(text)

    def _on_finished(self, process: subprocess.Popen, code: int) -> None:
        if process is not self.process or self._closing:
            return
        stopped, self._stopping = self._stopping, False
        self.process = None
        self.ended.emit(code, stopped)
