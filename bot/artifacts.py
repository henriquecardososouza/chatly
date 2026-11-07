"""Turns the model's answer into files: <arquivo nome="x.pdf">markdown</arquivo> blocks become attachments."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fpdf import FPDF
from fpdf.fonts import FontFace
from markdown_it import MarkdownIt

from common.files import guess_mime, safe_filename
from common.protocol import MAX_FILE_BYTES, MAX_FILES_PER_MESSAGE

logging.getLogger("fpdf").setLevel(logging.ERROR)  # missing glyphs (emoji) are skipped, not worth a warning

PLACEHOLDER = "{{conversa}}"
TEXT_EXTENSIONS = {
    ".md", ".txt", ".csv", ".json", ".html", ".htm", ".xml", ".yaml", ".yml", ".py", ".js", ".ts", ".sql", ".log", ".tex",
}
ALLOWED_EXTENSIONS = TEXT_EXTENSIONS | {".pdf"}

_BLOCK = re.compile(r'<arquivo\s+nome\s*=\s*["“]([^"”\n]{1,200})["”]\s*>(.*?)(?:</arquivo\s*>|\Z)', re.S | re.I)
_EMPTY_FENCE = re.compile(r"```[A-Za-z]*\s*```")
_NON_BMP = re.compile("[\U00010000-\U0010ffff]")


class ArtifactError(Exception):
    """A file the model asked for could not be produced."""


@dataclass(frozen=True)
class GeneratedFile:
    name: str
    mime: str
    data: bytes


def extract(answer: str) -> tuple[str, list[tuple[str, str]]]:
    """Split an answer into the text to show and the (name, content) files it asked for."""
    files = [(m.group(1), _unfence(m.group(2))) for m in _BLOCK.finditer(answer)]
    visible = _EMPTY_FENCE.sub("", _BLOCK.sub("", answer))
    return re.sub(r"\n{3,}", "\n\n", visible).strip(), files


def _unfence(content: str) -> str:
    lines = content.strip().splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    return "\n".join(lines).strip()


def normalise_name(name: str) -> str:
    """Only document-like extensions leave the bot; anything else (.exe, .bat…) is stored as text."""
    safe = safe_filename(name)
    suffix = Path(safe).suffix.lower()
    if not suffix:
        return safe + ".md"
    return safe if suffix in ALLOWED_EXTENSIONS else safe + ".txt"


def build_files(
    requested: list[tuple[str, str]], transcript_markdown: Callable[[], str]
) -> tuple[list[GeneratedFile], list[str]]:
    """Render every requested file. Returns the files and a pt-BR note for each one that failed."""
    built: list[GeneratedFile] = []
    problems: list[str] = []
    used_names: set[str] = set()
    for raw_name, content in requested:
        if len(built) >= MAX_FILES_PER_MESSAGE:
            problems.append(f"Gerei arquivos demais; só enviei os {MAX_FILES_PER_MESSAGE} primeiros.")
            break
        name = _unique(normalise_name(raw_name), used_names)
        try:
            if PLACEHOLDER in content:
                content = content.replace(PLACEHOLDER, transcript_markdown())
            data = render_pdf(content, title=Path(name).stem) if name.lower().endswith(".pdf") else content.encode("utf-8")
            if not data or len(data) > MAX_FILE_BYTES:
                raise ArtifactError("arquivo vazio ou grande demais")
        except Exception as exc:  # a broken file must not lose the answer text
            problems.append(f"Não consegui gerar '{name}': {exc}")
            continue
        used_names.add(name)
        built.append(GeneratedFile(name, guess_mime(name), data))
    return built, problems


def _unique(name: str, used: set[str]) -> str:
    stem, suffix, counter, candidate = Path(name).stem, Path(name).suffix, 1, name
    while candidate in used:
        counter += 1
        candidate = f"{stem} ({counter}){suffix}"
    return candidate


# ---- PDF ------------------------------------------------------------------------------------

_FONT_SETS = [
    # regular, bold, italic, bold italic, monospace
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/ariali.ttf",
     "C:/Windows/Fonts/arialbi.ttf", "C:/Windows/Fonts/cour.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
     "/System/Library/Fonts/Supplemental/Arial Italic.ttf", "/System/Library/Fonts/Supplemental/Arial Bold Italic.ttf",
     "/System/Library/Fonts/Supplemental/Courier New.ttf"),
]
_INK = (30, 36, 60)
_MUTED = (90, 96, 120)
_markdown = MarkdownIt("commonmark", {"breaks": True}).enable("table")


def _register_fonts(pdf: FPDF) -> tuple[str, str, bool]:
    """Use a system TrueType family when there is one (full Unicode); otherwise the built-in Latin-1 fonts."""
    for regular, bold, italic, bold_italic, mono in _FONT_SETS:
        if all(Path(p).exists() for p in (regular, bold, italic, bold_italic, mono)):
            for style, path in (("", regular), ("B", bold), ("I", italic), ("BI", bold_italic)):
                pdf.add_font("body", style, path)
            pdf.add_font("mono", "", mono)
            return "body", "mono", True
    return "helvetica", "courier", False


def render_pdf(markdown_text: str, title: str | None = None) -> bytes:
    pdf = FPDF()
    pdf.set_margins(18, 18, 18)
    pdf.set_auto_page_break(True, margin=18)
    pdf.set_title(title or "Documento")
    pdf.add_page()
    body, mono, unicode_fonts = _register_fonts(pdf)
    pdf.set_font(body, size=11)

    text = _NON_BMP.sub("", markdown_text)
    if not unicode_fonts:
        text = text.encode("latin-1", "replace").decode("latin-1")
    styles = {
        "h1": FontFace(color=_INK, size_pt=20),
        "h2": FontFace(color=_INK, size_pt=15),
        "h3": FontFace(color=_INK, size_pt=12.5),
        "pre": FontFace(family=mono, size_pt=9.5),
        "code": FontFace(family=mono, size_pt=9.5),
        "blockquote": FontFace(color=_MUTED, emphasis="I"),
        "a": FontFace(color=(40, 90, 200), emphasis="U"),
    }
    pdf.write_html(
        _markdown.render(text),
        tag_styles=styles,
        ul_bullet_char="•" if unicode_fonts else "-",
        li_prefix_color=_INK,
        table_line_separators=True,
    )
    return bytes(pdf.output())
