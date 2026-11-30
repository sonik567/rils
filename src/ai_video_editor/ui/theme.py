"""Единая тема Rils: тёмный графит и оранжевый акцент (ориентир — ViralCut2).

Все цвета заданы здесь токенами. Страницы берут цвета отсюда, а не пишут hex-коды сами.
Свойства, которых нет в Qt (text-transform, letter-spacing, тени), не используются.
"""

# Фоны: основной, вторичный (навигация, верхняя панель), карточки, поля ввода, кнопки.
BG = "#0F0F12"
BG2 = "#121216"
PANEL = "#17171D"
FIELD = "#1A1A21"
BUTTON = "#22222A"
BUTTON_HOVER = "#2B2B35"
# Границы: обычные и усиленные (наведение, фокус).
BORDER = "#2A2A33"
BORDER_STRONG = "#3A3A46"
# Текст.
TEXT = "#F4F4F6"
MUTED = "#A0A0A8"
FAINT = "#6E6E78"
# Акцент: оранжевый для основных действий и активных элементов.
ACCENT = "#FF5A00"
ACCENT_HOVER = "#FF7A2E"
ACCENT_SOFT = "#3A1F12"  # выделение строки, нажатая кнопка
ACCENT_TEXT = "#FFB38A"  # текст на мягком акценте
# Состояния: приглушённый зелёный, предупреждение, умеренный красный.
SUCCESS = "#5FBF8A"
WARNING = "#F5B841"
DANGER = "#E5736B"
DANGER_SOFT = "#3A1E1E"

STYLE = f"""
QWidget {{ font-size: 13px; color: {TEXT}; font-family: "Inter", "SF Pro Text", "Helvetica Neue", sans-serif; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QScrollArea {{ background: {BG}; border: none; }}
QScrollArea > QWidget > QWidget {{ background: {BG}; }}

QListWidget#nav {{ background: {BG2}; border: none; border-right: 1px solid {BORDER}; padding: 14px 8px; outline: 0; }}
QListWidget#nav::item {{ padding: 9px 14px; border-radius: 10px; margin: 2px 0; color: {MUTED}; }}
QListWidget#nav::item:hover {{ background: {PANEL}; color: {TEXT}; }}
QListWidget#nav::item:selected {{
    background: {ACCENT_SOFT}; color: {TEXT}; border-left: 3px solid {ACCENT}; border-radius: 10px;
}}
QListWidget#nav::item:disabled {{ color: {FAINT}; }}

QFrame#topbar {{ background: {BG2}; border-bottom: 1px solid {BORDER}; }}
QLabel#badge {{
    background: {ACCENT}; color: #ffffff; font-weight: 700; font-size: 13px; border-radius: 8px; padding: 4px 10px;
}}
QLabel#crumb {{ font-size: 15px; font-weight: 600; color: {TEXT}; }}
QLabel#local {{ color: {SUCCESS}; font-size: 12px; }}
QLabel#title {{ font-size: 22px; font-weight: 600; color: {TEXT}; }}
QLabel#chip {{
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; padding: 4px 10px; color: {MUTED}; font-size: 12px;
}}
QLabel#chipAccent {{
    background: {ACCENT_SOFT}; border: 1px solid {ACCENT}; border-radius: 12px; padding: 4px 10px;
    color: {ACCENT_TEXT}; font-size: 12px;
}}
QLabel#ok {{ color: {SUCCESS}; }}
QLabel#warn {{ color: {WARNING}; }}
QLabel#error {{ color: {DANGER}; }}
QToolButton#section-toggle {{
    background: transparent; border: none; color: {MUTED}; font-weight: 600; padding: 6px 2px; text-align: left;
}}
QToolButton#section-toggle:hover {{ color: {TEXT}; }}
QLabel#subtitle {{ font-size: 15px; font-weight: 600; color: {TEXT}; }}
QLabel#section {{ font-size: 12px; font-weight: 600; color: {MUTED}; }}
QLabel#hint {{ color: {FAINT}; }}
QLabel#status {{ color: {MUTED}; }}

QPushButton {{
    background: {BUTTON}; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 8px 16px; min-height: 18px;
}}
QPushButton:hover {{ background: {BUTTON_HOVER}; border-color: {BORDER_STRONG}; }}
QPushButton:pressed {{ background: {FIELD}; }}
QPushButton:disabled {{ color: {FAINT}; background: {FIELD}; border-color: {BORDER}; }}
QPushButton#primary {{ background: {ACCENT}; border: none; color: #ffffff; font-weight: 600; }}
QPushButton#primary:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#primary:disabled {{ background: {ACCENT_SOFT}; color: {FAINT}; }}
QPushButton#danger {{ color: {DANGER}; }}
QPushButton#danger:hover {{ background: {DANGER_SOFT}; border-color: {DANGER}; }}
QPushButton:checked {{ background: {ACCENT_SOFT}; border-color: {ACCENT}; color: {TEXT}; }}
QToolButton#more {{
    background: {BUTTON}; border: 1px solid {BORDER}; border-radius: 8px; padding: 8px 14px;
}}
QToolButton#more:hover {{ background: {BUTTON_HOVER}; border-color: {BORDER_STRONG}; }}
QToolButton#more::menu-indicator {{ image: none; width: 0; }}

QListWidget, QTableWidget, QTreeWidget, QTextEdit, QPlainTextEdit {{
    background: {FIELD}; border: 1px solid {BORDER}; border-radius: 10px; padding: 4px;
}}
QListWidget::item {{ padding: 4px 6px; border-radius: 6px; }}
QListWidget::item:selected, QTableWidget::item:selected {{ background: {ACCENT_SOFT}; }}
QListWidget::item:hover {{ background: {BUTTON}; }}

QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QDateTimeEdit {{
    background: {FIELD}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 10px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background: {FIELD}; border: 1px solid {BORDER}; selection-background-color: {ACCENT_SOFT};
}}

QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {BORDER_STRONG}; background: {FIELD}; }}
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
QTabBar::tab:selected {{ color: {TEXT}; background: {PANEL}; border: 1px solid {BORDER}; border-bottom: none; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER_STRONG}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {BORDER_STRONG}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QHeaderView::section {{
    background: {PANEL}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 6px 8px;
}}
QStatusBar {{ background: {BG2}; color: {MUTED}; border-top: 1px solid {BORDER}; }}
QToolTip {{ background: {BUTTON}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 6px; border-radius: 6px; }}
"""
