"""Сворачиваемый блок «Дополнительные настройки».

Редко используемые параметры прячутся под заголовком. Состояние (раскрыт или нет) запоминается
в базе через переданные функции load и save, поэтому после перезапуска блок остаётся таким же.
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLayout, QToolButton, QVBoxLayout, QWidget

LoadFn = Callable[[str, bool], bool]
SaveFn = Callable[[str, bool], None]


def db_store(db) -> tuple[LoadFn, SaveFn]:
    """Функции памяти поверх базы настроек. Ошибки базы не мешают открыть страницу."""

    def load(key: str, default: bool) -> bool:
        try:
            return bool(db.get_setting(f"ui.{key}", default))
        except Exception:  # noqa: BLE001
            return default

    def save(key: str, value: bool) -> None:
        try:
            db.set_setting(f"ui.{key}", bool(value))
        except Exception:  # noqa: BLE001
            pass

    return load, save


class CollapsibleSection(QWidget):
    toggledState = Signal(bool)

    def __init__(self, title: str, key: str, *, default: bool = False,
                 load: Optional[LoadFn] = None, save: Optional[SaveFn] = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._key = key
        self._save = save
        expanded = load(key, default) if load is not None else default

        self.header = QToolButton()
        self.header.setObjectName("section-toggle")
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.toggled.connect(self._on_toggled)

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(4, 6, 4, 4)
        self.body.setVisible(expanded)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.header)
        outer.addLayout(head)
        outer.addWidget(self.body)
        self._refresh_title()

    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.header.setChecked(expanded)

    def add_widget(self, widget: QWidget) -> None:
        self.body_layout.addWidget(widget)

    def add_layout(self, layout: QLayout) -> None:
        self.body_layout.addLayout(layout)

    def _refresh_title(self) -> None:
        arrow = "▾" if self.is_expanded() else "▸"
        self.header.setText(f"{arrow}  {self._title}")

    def _on_toggled(self, checked: bool) -> None:
        self.body.setVisible(checked)
        self._refresh_title()
        if self._save is not None:
            self._save(self._key, checked)
        self.toggledState.emit(checked)
