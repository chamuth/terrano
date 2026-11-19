"""
The editor's one theme: Fusion, a dark palette and an application stylesheet.

Widgets don't set colours inline. Use these hooks instead:
    button.setProperty("role", "primary" | "success" | "danger")    coloured action buttons
    label.setObjectName("hint")                                     secondary text
    label.setObjectName("title")                                    panel titles
    QToolButton objectName "groupHeader"                            inspector group headers
Icons come from src.ui.icons.
"""
from PyQt6.QtGui import QPalette, QColor
from PyQt6.QtWidgets import QStyleFactory

WINDOW = "#2b2b2b"
BASE = "#232323"
ALT_BASE = "#2e2e2e"
PANEL = "#303030"
BORDER = "#404040"
TEXT = "#e0e0e0"
TEXT_DIM = "#9a9a9a"
ACCENT = "#3daee9"
SUCCESS = "#4caf6a"
DANGER = "#d9534f"
MODIFIED = "#7cc7f0"   # inspector labels of values changed from the default

STYLESHEET = f"""
QToolTip {{ color: {TEXT}; background-color: #1e1e1e; border: 1px solid {BORDER}; padding: 4px; }}

QMenuBar {{ background-color: {PANEL}; color: {TEXT}; border-bottom: 1px solid {BORDER}; }}
QMenuBar::item {{ padding: 4px 8px; background: transparent; border-radius: 4px; }}
QMenuBar::item:selected {{ background-color: #454545; }}
QMenu {{ background-color: {PANEL}; color: {TEXT}; border: 1px solid #505050; padding: 4px 0; }}
QMenu::item {{ padding: 4px 24px 4px 8px; }}
QMenu::item:selected {{ background-color: {ACCENT}; color: #ffffff; }}
QMenu::item:disabled {{ color: #777777; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}
QMenu::icon {{ padding-left: 6px; }}

QToolBar {{ background: {PANEL}; border: none; spacing: 2px; padding: 2px; }}
QToolBar::separator {{ background: {BORDER}; width: 1px; margin: 4px 4px; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 3px; }}
QToolButton:hover {{ background-color: #404040; border-color: #505050; }}
QToolButton:pressed, QToolButton:checked {{ background-color: #1f4f6a; border-color: {ACCENT}; }}
QToolButton[popupMode="1"] {{ padding-right: 12px; }}

QDockWidget {{ color: {TEXT}; }}
QDockWidget::title {{ background: {PANEL}; padding: 5px 8px; border-bottom: 1px solid {BORDER}; }}
QTabBar::tab {{ background: {PANEL}; color: {TEXT_DIM}; padding: 5px 10px; border: 1px solid {BORDER};
                border-bottom: none; border-top-left-radius: 4px; border-top-right-radius: 4px; }}
QTabBar::tab:selected {{ background: {WINDOW}; color: {TEXT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}

QTreeView, QListView {{ background-color: {BASE}; alternate-background-color: {ALT_BASE};
                        border: 1px solid {BORDER}; outline: 0; }}
QTreeView::item, QListView::item {{ padding: 2px; }}
QTreeView::item:selected, QListView::item:selected {{ background-color: #1f4f6a; color: #ffffff; }}
QTreeView::item:hover, QListView::item:hover {{ background-color: #353535; }}
QHeaderView::section {{ background-color: {PANEL}; color: {TEXT_DIM}; border: none;
                        border-bottom: 1px solid {BORDER}; padding: 4px; }}

QLineEdit, QAbstractSpinBox {{ background-color: {BASE}; border: 1px solid {BORDER}; border-radius: 3px;
                              padding: 2px 4px; selection-background-color: {ACCENT}; }}
QLineEdit:focus, QAbstractSpinBox:focus {{ border-color: {ACCENT}; }}

QPushButton {{ background-color: #3a3a3a; border: 1px solid #4a4a4a; border-radius: 4px; padding: 5px 12px; }}
QPushButton:hover {{ background-color: #444444; }}
QPushButton:pressed {{ background-color: #2f2f2f; }}
QPushButton:disabled {{ color: #777777; background-color: #333333; }}
QPushButton[role="primary"] {{ background-color: {ACCENT}; border: none; color: #ffffff; font-weight: bold; padding: 7px 12px; }}
QPushButton[role="primary"]:hover {{ background-color: #4dbef9; }}
QPushButton[role="primary"]:pressed {{ background-color: #2d9ed9; }}
QPushButton[role="success"] {{ background-color: {SUCCESS}; border: none; color: #ffffff; font-weight: bold; padding: 7px 12px; }}
QPushButton[role="success"]:hover {{ background-color: #5cbf7a; }}
QPushButton[role="danger"] {{ background-color: {DANGER}; border: none; color: #ffffff; font-weight: bold; padding: 7px 12px; }}
QPushButton[role="danger"]:hover {{ background-color: #e9635f; }}
QPushButton[role="primary"]:disabled, QPushButton[role="success"]:disabled,
QPushButton[role="danger"]:disabled {{ background-color: #555555; color: #888888; }}

QLabel#hint {{ color: {TEXT_DIM}; font-size: 11px; }}
QLabel#title {{ font-weight: bold; font-size: 14px; color: {TEXT}; }}
QLabel#subtitle {{ color: {TEXT_DIM}; }}

QToolButton#groupHeader {{ border: none; font-weight: bold; text-align: left; background-color: #353535;
                           color: {TEXT}; padding: 5px 6px; border-radius: 4px; margin-top: 4px; }}
QToolButton#groupHeader:hover {{ background-color: #404040; }}
QToolButton#groupHeader:checked {{ background-color: #3d3d3d; border: none; }}

QWidget#panelHeader {{ background-color: {WINDOW}; border-bottom: 1px solid #3a3a3a; }}

QStatusBar {{ background: {PANEL}; color: {TEXT_DIM}; border-top: 1px solid {BORDER}; }}
QStatusBar QLabel {{ color: {TEXT_DIM}; padding: 0 8px; }}

QScrollArea {{ border: none; }}

QProgressBar {{ background-color: {BASE}; border: 1px solid {BORDER}; border-radius: 4px; text-align: center;
                color: {TEXT}; }}
QProgressBar::chunk {{ background-color: {ACCENT}; border-radius: 3px; }}
"""


def palette():
    p = QPalette()
    c = QColor
    roles = {
        QPalette.ColorRole.Window: WINDOW, QPalette.ColorRole.WindowText: TEXT,
        QPalette.ColorRole.Base: BASE, QPalette.ColorRole.AlternateBase: ALT_BASE,
        QPalette.ColorRole.ToolTipBase: "#1e1e1e", QPalette.ColorRole.ToolTipText: TEXT,
        QPalette.ColorRole.Text: TEXT, QPalette.ColorRole.Button: "#3a3a3a",
        QPalette.ColorRole.ButtonText: TEXT, QPalette.ColorRole.BrightText: "#ffffff",
        QPalette.ColorRole.Highlight: ACCENT, QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.Link: ACCENT, QPalette.ColorRole.PlaceholderText: "#7a7a7a",
        QPalette.ColorRole.Light: "#4a4a4a", QPalette.ColorRole.Midlight: "#3e3e3e",
        QPalette.ColorRole.Mid: "#333333", QPalette.ColorRole.Dark: "#1e1e1e",
        QPalette.ColorRole.Shadow: "#141414",
    }
    for role, col in roles.items():
        p.setColor(role, c(col))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, c("#6e6e6e"))
    return p


def apply_theme(app):
    app.setStyle(QStyleFactory.create("Fusion"))
    app.setPalette(palette())
    app.setStyleSheet(STYLESHEET)


def set_role(button, role):
    """Restyle a button by role after creation (dynamic properties need a re-polish)."""
    button.setProperty("role", role)
    st = button.style()
    st.unpolish(button)
    st.polish(button)
