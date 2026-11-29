"""Кнопка «Ещё ▾»: редкие действия в выпадающем списке вместо отдельных кнопок.

Пример: more_button([("Переименовать", fn), None, ("Удалить", fn2)]).
None в списке — разделитель. Основное действие страницы остаётся обычной кнопкой.
"""
from __future__ import annotations

from typing import Callable, Optional, Sequence

from PySide6.QtWidgets import QMenu, QToolButton, QWidget


def more_button(actions: Sequence[Optional[tuple[str, Callable[[], None]]]],
                text: str = "Ещё ▾", parent: QWidget | None = None) -> QToolButton:
    button = QToolButton(parent)
    button.setText(text)
    button.setObjectName("more")
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(button)
    button.action_map = {}  # подпись -> QAction, чтобы включать и выключать пункты отдельно
    for entry in actions:
        if entry is None:
            menu.addSeparator()
            continue
        label, handler = entry
        action = menu.addAction(label)
        action.triggered.connect(lambda _checked=False, fn=handler: fn())
        button.action_map[label] = action
    button.setMenu(menu)
    return button
