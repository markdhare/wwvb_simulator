"""Classic industrial test-equipment visual theme (HP/Tektronix/R&S inspired)."""

from __future__ import annotations

import sys

# Core palette constants shared across custom QPainter widgets and QSS
COLORS = {
    "chassis_bg": "#14171B",
    "panel_bg": "#1B2026",
    "recessed_bg": "#101317",
    "bezel_border": "#2E3640",
    "bezel_hi": "#3F4A58",
    "text_primary": "#E5E9F0",
    "text_secondary": "#9AA5B4",
    "text_muted": "#677384",
    "amber": "#F5A623",
    "amber_dim": "#6B4610",
    "cyan": "#2DD4BF",
    "cyan_dim": "#115E59",
    "blue": "#38BDF8",
    "green": "#22C55E",
    "green_dim": "#14532D",
    "red": "#EF4444",
    "red_dim": "#6E1D1D",
    "violet": "#A78BFA",
    "yellow": "#FACC15",
}

# Field color coding for the 60-second bit matrix (AM and PM)
AM_FIELD_COLORS = {
    "MARKER": "#EF4444",
    "MINUTE": "#F5A623",
    "HOUR": "#FBBF24",
    "DOY": "#38BDF8",
    "DUT1": "#A78BFA",
    "YEAR": "#34D399",
    "FLAGS": "#FB7185",
    "DST": "#F472B6",
    "UNUSED": "#4B5563",
}

PM_FIELD_COLORS = {
    "SYNC": "#2DD4BF",
    "PARITY": "#FACC15",
    "TIME": "#38BDF8",
    "RESERVED": "#6B7280",
    "DST_LS": "#F472B6",
    "NOTICE": "#FB923C",
    "DST_NEXT": "#A78BFA",
    "EXT_LFSR": "#34D399",
    "EXT_FTW": "#FACC15",
}


def mono_font_family() -> str:
    if sys.platform.startswith("win"):
        return "Consolas"
    if sys.platform == "darwin":
        return "Menlo"
    return "DejaVu Sans Mono"


def ui_font_family() -> str:
    if sys.platform.startswith("win"):
        return "Segoe UI"
    if sys.platform == "darwin":
        return "Helvetica Neue"
    return "DejaVu Sans"


def build_stylesheet() -> str:
    mono = mono_font_family()
    ui = ui_font_family()
    return f"""
    QMainWindow, QWidget {{
        background-color: {COLORS['chassis_bg']};
        color: {COLORS['text_primary']};
        font-family: "{ui}", sans-serif;
        font-size: 9pt;
    }}

    QGroupBox {{
        background-color: {COLORS['panel_bg']};
        border: 1px solid {COLORS['bezel_border']};
        border-radius: 3px;
        margin-top: 10px;
        padding: 8px 7px 6px 7px;
        font-weight: 600;
        font-size: 8pt;
        letter-spacing: 0.8px;
        color: {COLORS['text_secondary']};
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 8px;
        padding: 0 4px;
        background-color: {COLORS['chassis_bg']};
        color: {COLORS['amber']};
        font-family: "{mono}", monospace;
        font-size: 8pt;
    }}

    QFrame#HeaderChassis {{
        background-color: {COLORS['panel_bg']};
        border: 1px solid {COLORS['bezel_border']};
        border-radius: 3px;
    }}
    QFrame#VfdDisplay {{
        background-color: {COLORS['recessed_bg']};
        border: 1px solid {COLORS['bezel_hi']};
        border-radius: 2px;
    }}
    QFrame#InspectorBar {{
        background-color: {COLORS['recessed_bg']};
        border: 1px solid {COLORS['bezel_border']};
        border-radius: 2px;
    }}

    QLabel {{
        background-color: transparent;
    }}
    QLabel#VfdTime {{
        font-family: "{mono}", monospace;
        font-size: 18pt;
        font-weight: 700;
        color: {COLORS['amber']};
    }}
    QLabel#VfdSub {{
        font-family: "{mono}", monospace;
        font-size: 8.5pt;
        color: {COLORS['cyan']};
    }}
    QLabel#StationTitle {{
        font-family: "{mono}", monospace;
        font-size: 11pt;
        font-weight: 700;
        color: {COLORS['text_primary']};
        letter-spacing: 1px;
    }}
    QLabel#SectionHint {{
        color: {COLORS['text_muted']};
        font-size: 7.5pt;
    }}
    QLabel#MonoReadout {{
        font-family: "{mono}", monospace;
        font-size: 8.5pt;
        color: {COLORS['text_primary']};
    }}

    QPushButton {{
        background-color: #252C35;
        color: {COLORS['text_primary']};
        border: 1px solid {COLORS['bezel_hi']};
        border-radius: 2px;
        padding: 4px 9px;
        font-family: "{mono}", monospace;
        font-size: 8pt;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: #2F3844;
        border-color: {COLORS['text_secondary']};
    }}
    QPushButton:pressed {{
        background-color: #1A1F26;
    }}
    QPushButton:disabled {{
        color: {COLORS['text_muted']};
        background-color: #1A1E24;
        border-color: #262C34;
    }}
    QPushButton:checked {{
        background-color: #2B3A2E;
        border: 1px solid {COLORS['green']};
        color: {COLORS['green']};
    }}
    QPushButton#ModeBtn:checked {{
        background-color: #3B2B14;
        border: 1px solid {COLORS['amber']};
        color: {COLORS['amber']};
    }}
    QPushButton#TxBtn:checked {{
        background-color: #3D1818;
        border: 1px solid {COLORS['red']};
        color: #FF8080;
    }}

    QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QLineEdit {{
        background-color: {COLORS['recessed_bg']};
        color: {COLORS['text_primary']};
        border: 1px solid {COLORS['bezel_border']};
        border-radius: 2px;
        padding: 2px 5px;
        font-family: "{mono}", monospace;
        font-size: 8.5pt;
        min-height: 20px;
    }}
    QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus, QLineEdit:focus {{
        border-color: {COLORS['amber']};
    }}
    QComboBox QAbstractItemView {{
        background-color: {COLORS['panel_bg']};
        color: {COLORS['text_primary']};
        selection-background-color: #2E3A47;
        border: 1px solid {COLORS['bezel_hi']};
    }}

    QCheckBox {{
        spacing: 5px;
        color: {COLORS['text_primary']};
        font-size: 8.5pt;
    }}
    QCheckBox::indicator {{
        width: 13px;
        height: 13px;
        border: 1px solid {COLORS['bezel_hi']};
        background-color: {COLORS['recessed_bg']};
        border-radius: 2px;
    }}
    QCheckBox::indicator:checked {{
        background-color: {COLORS['amber']};
        border-color: {COLORS['amber']};
    }}

    QSlider::groove:horizontal {{
        height: 4px;
        background: {COLORS['recessed_bg']};
        border: 1px solid {COLORS['bezel_border']};
    }}
    QSlider::handle:horizontal {{
        background: {COLORS['amber']};
        border: 1px solid #8A5B10;
        width: 10px;
        margin: -5px 0;
        border-radius: 1px;
    }}

    QPlainTextEdit#ScpiLog {{
        background-color: {COLORS['recessed_bg']};
        color: #9EE6C8;
        border: 1px solid {COLORS['bezel_border']};
        font-family: "{mono}", monospace;
        font-size: 7.5pt;
    }}

    QStatusBar {{
        background-color: {COLORS['recessed_bg']};
        color: {COLORS['text_secondary']};
        border-top: 1px solid {COLORS['bezel_border']};
        font-family: "{mono}", monospace;
        font-size: 8pt;
    }}
    """
