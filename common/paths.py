"""Where the app's own files live, from source or from a compiled build (PyInstaller)."""

from __future__ import annotations

import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """The folder with `config.toml`, `.env`, `certs/` and `data/`: next to the .exe when compiled, else the project."""
    if FROZEN:
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent
