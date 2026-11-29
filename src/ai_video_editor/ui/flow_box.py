"""Ряд кнопок, который переносится на новую строку, когда не помещается.

Зачем: обычный QHBoxLayout с 4–6 кнопками имеет минимальную ширину в сумму всех кнопок.
Такая минимальная ширина передаётся окну, и окно растягивается за пределы экрана.
Здесь минимальная ширина — одна самая широкая кнопка, а лишние уходят на следующую строку.

Использование совпадает с QHBoxLayout: addWidget(w, stretch=0), addStretch() (игнорируется).
"""
from __future__ import annotations

from typing import List

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QSizePolicy, QWidget

from ai_video_editor.ui.flow_math import flow_positions, minimum_width, natural_width


class FlowBox(QWidget):
    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._spacing = spacing
        self._items: List[QWidget] = []
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setContentsMargins(0, 0, 0, 0)

    # Совместимость с QHBoxLayout ------------------------------------------------
    def addWidget(self, widget: QWidget, _stretch: int = 0) -> None:  # noqa: N802
        # setParent прячет виджет; восстанавливаем видимость, если он не был скрыт явно.
        explicitly_hidden = widget.isHidden() and widget.testAttribute(
            Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
        widget.setParent(self)
        if not explicitly_hidden:
            widget.show()
        self._items.append(widget)
        widget.installEventFilter(self)  # показ и скрытие кнопки пересчитывают ряд
        self.updateGeometry()
        self._reflow()

    def addStretch(self, _stretch: int = 0) -> None:  # noqa: N802
        """Растяжка не нужна: ряд и так выравнивается по левому краю и переносится."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 - имя из Qt
        if obj in self._items and event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            QTimer.singleShot(0, self.refresh)
        return super().eventFilter(obj, event)

    def refresh(self) -> None:
        """Пересчитать раскладку после скрытия или показа кнопки внутри ряда."""
        self.updateGeometry()
        self._reflow()

    # Геометрия ------------------------------------------------------------------
    def _visible_items(self) -> List[QWidget]:
        return [w for w in self._items if not w.isHidden()]

    def _sizes(self, items: List[QWidget]) -> List[tuple[int, int]]:
        sizes = []
        for widget in items:
            hint = widget.sizeHint()
            sizes.append((hint.width(), hint.height()))
        return sizes

    def _reflow(self, width: int | None = None) -> None:
        items = self._visible_items()
        if not items:
            return
        available = self.width() if width is None else width
        sizes = self._sizes(items)
        positions, _height = flow_positions(sizes, max(available, 1), self._spacing)
        for widget, (x, y), (w, h) in zip(items, positions, sizes):
            widget.setGeometry(QRect(x, y, w, h))

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        items = self._visible_items()
        if not items:
            return 0
        _positions, height = flow_positions(self._sizes(items), max(width, 1), self._spacing)
        return height

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def sizeHint(self) -> QSize:  # noqa: N802
        items = self._visible_items()
        sizes = self._sizes(items)
        width = natural_width(sizes, self._spacing)
        return QSize(width, self.heightForWidth(width) if width else 0)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        items = self._visible_items()
        sizes = self._sizes(items)
        width = minimum_width(sizes)
        return QSize(width, self.heightForWidth(width) if width else 0)

    def resizeEvent(self, event) -> None:  # noqa: N802 - имя из Qt
        super().resizeEvent(event)
        self._reflow(self.width())
        self.updateGeometry()
