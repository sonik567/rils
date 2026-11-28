"""Единая тема. Цвета заданы здесь, а не разбросаны по страницам."""

STYLE = """
QWidget { font-size: 13px; color: #e6e6e6; }
QMainWindow, QWidget#root { background: #17181c; }
QListWidget#nav { background: #101114; border: none; padding: 12px 6px; }
QListWidget#nav::item { padding: 9px 12px; border-radius: 6px; margin: 2px 0; }
QListWidget#nav::item:selected { background: #2b2f3a; color: #ffffff; }
QListWidget#nav::item:disabled { color: #5a5d66; }
QLabel#title { font-size: 20px; font-weight: 600; color: #ffffff; }
QLabel#section { font-size: 12px; font-weight: 600; color: #9aa0aa; text-transform: uppercase; }
QLabel#hint { color: #7d828c; }
QLabel#status { color: #9aa0aa; }
QPushButton { background: #262a33; border: 1px solid #343944; border-radius: 6px; padding: 7px 14px; }
QPushButton:hover { background: #2f3440; }
QPushButton:disabled { color: #5a5d66; background: #1e2128; }
QPushButton#primary { background: #3b6cf6; border: none; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #4a7bff; }
QPushButton#danger:hover { background: #5a2a2e; }
QListWidget, QTableWidget { background: #1d2026; border: 1px solid #2a2e37; border-radius: 6px; }
QListWidget::item:selected, QTableWidget::item:selected { background: #2f4a8a; }
QLineEdit, QComboBox, QDoubleSpinBox { background: #1d2026; border: 1px solid #2a2e37; border-radius: 6px; padding: 5px 8px; }
QProgressBar { background: #1d2026; border: 1px solid #2a2e37; border-radius: 6px; text-align: center; height: 16px; }
QProgressBar::chunk { background: #3b6cf6; border-radius: 6px; }
QGroupBox { border: 1px solid #2a2e37; border-radius: 8px; margin-top: 14px; padding: 12px 10px 10px 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #9aa0aa; }
QStatusBar { background: #101114; color: #9aa0aa; }
"""
