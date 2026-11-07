from __future__ import annotations

from pathlib import Path

from PySide6 import QtSvg  # noqa: F401  (importing it registers the SVG image/icon plugins)
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication

ICON_DIR = Path(__file__).resolve().parent / "icons"

COLORS = {
    "bg": "#12151c",
    "surface": "#1a1f2b",
    "surface_alt": "#222939",
    "border": "#2c3548",
    "text": "#e6e9f0",
    "muted": "#8b93a7",
    "accent": "#5b7cfa",
    "accent_hover": "#7690ff",
    "on_accent": "#ffffff",
    "ok": "#3fb950",
    "warn": "#d29922",
    "error": "#f85149",
}

RADIUS = 10
SPACING = 8


def color(name: str) -> QColor:
    return QColor(COLORS[name])


def icon(name: str) -> QIcon:
    return QIcon(str(ICON_DIR / f"{name}.svg"))


def stylesheet() -> str:
    c = COLORS
    return f"""
    QWidget {{ background: {c['bg']}; color: {c['text']}; font-size: 10pt; }}
    QLabel {{ background: transparent; }}
    QLabel#muted {{ color: {c['muted']}; }}
    QLabel#title {{ font-size: 13pt; font-weight: 600; }}
    QLabel#error {{ color: {c['error']}; }}
    QLabel#accent {{ color: {c['accent_hover']}; font-weight: 600; }}

    QLineEdit, QSpinBox, QPlainTextEdit, QComboBox {{
        background: {c['surface']}; border: 1px solid {c['border']};
        border-radius: {RADIUS}px; padding: 7px 12px; selection-background-color: {c['accent']};
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {c['accent']}; }}
    QLineEdit:disabled {{ color: {c['muted']}; }}

    QPushButton {{
        background: {c['accent']}; color: {c['on_accent']}; border: none;
        border-radius: {RADIUS}px; padding: 8px 18px; font-weight: 600;
    }}
    QPushButton:hover {{ background: {c['accent_hover']}; }}
    QPushButton:disabled {{ background: {c['surface_alt']}; color: {c['muted']}; }}
    QPushButton[flat="true"], QPushButton#secondary {{
        background: {c['surface_alt']}; color: {c['text']};
    }}
    QPushButton#secondary:hover {{ background: {c['border']}; }}
    QPushButton#chip {{
        background: {c['surface_alt']}; border: 1px solid {c['accent']}; border-radius: 12px;
        padding: 4px 12px; font-weight: 400; color: {c['text']};
    }}
    QPushButton#chip:hover {{ background: {c['border']}; }}
    QMenu {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; padding: 4px; }}
    QMenu::item {{ padding: 7px 22px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {c['accent']}; color: {c['on_accent']}; }}
    QMenu::item:disabled {{ color: {c['muted']}; }}
    QPushButton#danger {{ background: {c['error']}; }}
    QPushButton#danger:hover {{ background: #ff6b63; }}
    QPushButton#danger:disabled, QPushButton#secondary:disabled {{
        background: {c['surface_alt']}; color: {c['muted']};
    }}

    QComboBox {{ padding-right: 28px; }}
    QComboBox::drop-down {{ border: none; width: 28px; background: transparent; }}
    QComboBox::down-arrow {{ image: url("{ICON_DIR.as_posix()}/chevron-down.svg"); width: 14px; height: 14px; }}
    QComboBox QAbstractItemView {{
        background: {c['surface']}; border: 1px solid {c['border']}; outline: none;
        selection-background-color: {c['accent']}; selection-color: {c['on_accent']}; padding: 4px;
    }}

    QCheckBox {{ spacing: 8px; background: transparent; }}
    QCheckBox::indicator {{
        width: 16px; height: 16px; border-radius: 5px;
        border: 1px solid {c['border']}; background: {c['surface']};
    }}
    QCheckBox::indicator:checked {{
        background: {c['accent']}; border-color: {c['accent']}; image: url("{ICON_DIR.as_posix()}/check.svg");
    }}

    QListView, QListWidget, QTableView, QTextEdit {{
        background: {c['surface']}; border: 1px solid {c['border']};
        border-radius: {RADIUS}px; outline: none;
    }}
    QListView#chat {{ background: {c['bg']}; border: none; }}
    QListWidget::item {{ padding: 8px 10px; border-radius: 8px; margin: 1px 4px; }}
    QListWidget::item:hover {{ background: {c['surface_alt']}; }}
    QListWidget::item:selected {{ background: {c['surface_alt']}; color: {c['text']}; }}

    QTableView {{ gridline-color: transparent; alternate-background-color: {c['surface_alt']};
        selection-background-color: rgba(91, 124, 250, 0.38); selection-color: {c['text']}; }}
    QTableView::item {{ padding: 4px 8px; }}
    QHeaderView::section {{
        background: {c['surface']}; color: {c['muted']}; border: none;
        border-bottom: 1px solid {c['border']}; padding: 6px 8px; font-weight: 600;
    }}

    QToolBar {{ background: {c['surface']}; border: none; border-bottom: 1px solid {c['border']};
        spacing: 10px; padding: 6px 10px; }}
    QToolBar QLabel {{ background: transparent; }}
    QStatusBar {{ background: {c['surface']}; color: {c['muted']}; }}
    QTabWidget::pane {{ border: 1px solid {c['border']}; border-radius: {RADIUS}px; }}
    QTabBar::tab {{ background: transparent; color: {c['muted']}; padding: 8px 16px; }}
    QTabBar::tab:selected {{ color: {c['text']}; border-bottom: 2px solid {c['accent']}; }}
    QSplitter::handle {{ background: {c['bg']}; }}

    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 4px; min-height: 28px; }}
    QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: {c['border']}; border-radius: 4px; min-width: 28px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    QToolTip {{ background: {c['surface_alt']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}
    QMessageBox, QDialog {{ background: {c['bg']}; }}
    """


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, color("bg"))
    palette.setColor(QPalette.WindowText, color("text"))
    palette.setColor(QPalette.Base, color("surface"))
    palette.setColor(QPalette.AlternateBase, color("surface_alt"))
    palette.setColor(QPalette.Text, color("text"))
    palette.setColor(QPalette.Button, color("surface_alt"))
    palette.setColor(QPalette.ButtonText, color("text"))
    palette.setColor(QPalette.Highlight, color("accent"))
    palette.setColor(QPalette.HighlightedText, color("on_accent"))
    palette.setColor(QPalette.PlaceholderText, color("muted"))
    palette.setColor(QPalette.Link, color("accent_hover"))  # Markdown links take their color from here
    app.setPalette(palette)
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(stylesheet())
