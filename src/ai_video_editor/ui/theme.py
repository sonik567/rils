"""Единая тема. Цвета заданы здесь, а не разбросаны по страницам.

Палитра: тёмный графит, спокойный синий акцент, мягкие границы и скругления.
Свойства, которых нет в Qt (text-transform, letter-spacing), не используются.
"""

ACCENT = "#4f7cff"
ACCENT_HOVER = "#6b92ff"
BG = "#15161a"
PANEL = "#1b1d23"
FIELD = "#20232b"
BORDER = "#2c313b"
TEXT = "#e8eaef"
MUTED = "#9ba2ae"
FAINT = "#6b717c"
# Состояния: успех, предупреждение, ошибка. Используются только через эти имена.
SUCCESS = "#34d399"
WARNING = "#fbbf24"
DANGER = "#f87171"

STYLE = f"""
QWidget {{ font-size: 13px; color: {TEXT}; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QScrollArea {{ background: {BG}; border: none; }}
QScrollArea > QWidget > QWidget {{ background: {BG}; }}

QListWidget#nav {{ background: #101114; border: none; padding: 14px 8px; outline: 0; }}
QListWidget#nav::item {{ padding: 10px 14px; border-radius: 8px; margin: 2px 0; color: {MUTED}; }}
QListWidget#nav::item:hover {{ background: #1a1d24; color: {TEXT}; }}
QListWidget#nav::item:selected {{ background: #232a3d; color: #ffffff; border-left: 3px solid {ACCENT}; border-radius: 8px; }}
QListWidget#nav::item:disabled {{ color: #4a4e57; }}

QFrame#topbar {{ background: #111216; border-bottom: 1px solid {BORDER}; }}
QLabel#badge {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {ACCENT}, stop:1 #8b5cf6);
    color: #ffffff; font-weight: 700; font-size: 13px; border-radius: 8px; padding: 4px 10px;
}}
QLabel#crumb {{ font-size: 15px; font-weight: 600; color: {TEXT}; }}
QLabel#title {{ font-size: 22px; font-weight: 600; color: #ffffff; }}
QLabel#chip {{
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; padding: 4px 10px; color: {MUTED}; font-size: 12px;
}}
QLabel#chipAccent {{
    background: #232a3d; border: 1px solid #2f3e66; border-radius: 12px; padding: 4px 10px; color: #b9c8ff; font-size: 12px;
}}
QLabel#ok {{ color: {SUCCESS}; }}
QLabel#warn {{ color: {WARNING}; }}
QLabel#error {{ color: {DANGER}; }}
QToolButton#section-toggle {{
    background: transparent; border: none; color: {MUTED}; font-weight: 600; padding: 6px 2px; text-align: left;
}}
QToolButton#section-toggle:hover {{ color: {TEXT}; }}
QLabel#subtitle {{ font-size: 15px; font-weight: 600; color: #ffffff; }}
QLabel#section {{ font-size: 12px; font-weight: 600; color: {MUTED}; }}
QLabel#hint {{ color: {FAINT}; }}
QLabel#status {{ color: {MUTED}; }}

QPushButton {{
    background: #252932; border: 1px solid #323846; border-radius: 8px;
    padding: 8px 16px; min-height: 18px;
}}
QPushButton:hover {{ background: #2d3340; border-color: #3d4456; }}
QPushButton:pressed {{ background: #1f232b; }}
QPushButton:disabled {{ color: #4f535c; background: #1c1f25; border-color: #272b33; }}
QPushButton#primary {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT}, stop:1 #6f63ff);
    border: none; color: #ffffff; font-weight: 600;
}}
QPushButton#primary:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT_HOVER}, stop:1 #7f75ff);
}}
QPushButton#primary:disabled {{ background: #2a3350; color: #7d86a0; }}
QPushButton#danger:hover {{ background: #4a2428; border-color: #6b3339; }}
QPushButton:checked {{ background: #2a3f73; border-color: {ACCENT}; color: #ffffff; }}
QToolButton#more {{
    background: #252932; border: 1px solid #323846; border-radius: 8px; padding: 8px 14px;
}}
QToolButton#more:hover {{ background: #2d3340; border-color: #3d4456; }}
QToolButton#more::menu-indicator {{ image: none; width: 0; }}

QListWidget, QTableWidget, QTreeWidget, QTextEdit, QPlainTextEdit {{
    background: {FIELD}; border: 1px solid {BORDER}; border-radius: 10px; padding: 4px;
}}
QListWidget::item {{ padding: 4px 6px; border-radius: 6px; }}
QListWidget::item:selected, QTableWidget::item:selected {{ background: #2a3f73; }}
QListWidget::item:hover {{ background: #262b36; }}

QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QDateTimeEdit {{
    background: {FIELD}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 10px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background: {FIELD}; border: 1px solid {BORDER}; selection-background-color: #2a3f73;
}}

QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid #3d4456; background: {FIELD}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

QProgressBar {{
    background: {FIELD}; border: 1px solid {BORDER}; border-radius: 8px;
    text-align: center; min-height: 16px; color: {TEXT};
}}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 7px; }}

QGroupBox {{
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px;
    margin-top: 16px; padding: 14px 12px 12px 12px;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {MUTED}; font-weight: 600; }}

QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 8px; }}
QSplitter::handle:vertical {{ height: 8px; }}

QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 10px; background: {PANEL}; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {MUTED}; padding: 8px 16px; margin-right: 4px;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
}}
QTabBar::tab:selected {{ color: #ffffff; background: {PANEL}; border: 1px solid {BORDER}; border-bottom: none; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #3a404d; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #4a5163; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #3a404d; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QHeaderView::section {{
    background: {PANEL}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 6px 8px;
}}
QStatusBar {{ background: #101114; color: {MUTED}; border-top: 1px solid {BORDER}; }}
QToolTip {{ background: #262a33; color: {TEXT}; border: 1px solid #3a404d; padding: 6px; border-radius: 6px; }}
"""
