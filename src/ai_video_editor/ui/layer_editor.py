"""Редактор списка слоёв: используется и в шаблонах рекламы, и в многослойном редакторе.

Слева — список слоёв, справа — параметры выбранного слоя. Изменения сразу попадают в список;
сигнал changed сообщает странице, что нужно сохранить или перерисовать. Ошибки параметров
показываются здесь же, а слой с ошибкой не применяется.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.core.overlay import IMAGE_EXTENSIONS, KINDS, VIDEO_EXTENSIONS, Layer, OverlayError

KIND_TITLES = {
    "video": "Видео (без звука)",
    "image": "Изображение",
    "png": "PNG с прозрачностью",
    "logo": "Логотип",
    "text": "Текст",
}
FILE_FILTERS = {
    "video": "Видео (*.mp4 *.mov *.m4v *.webm *.mkv)",
    "image": "Изображения (*.png *.jpg *.jpeg *.webp *.bmp)",
    "png": "PNG (*.png)",
    "logo": "Изображения (*.png *.jpg *.jpeg *.webp)",
}


class LayerEditor(QWidget):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layers: list[Layer] = []
        self._current = -1
        self._loading = False

        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        self.add_kind = QComboBox()
        for kind in KINDS:
            self.add_kind.addItem(KIND_TITLES[kind], kind)
        self.add_btn = QPushButton("Добавить слой")
        self.add_btn.setObjectName("primary")
        self.add_btn.clicked.connect(self._add)
        # Порядок слоёв и удаление — в одном меню.
        self.layer_more = more_button([
            ("Выше", lambda: self._move(-1)),
            ("Ниже", lambda: self._move(1)),
            None,
            ("Удалить слой", self._remove),
        ])
        self.up_btn = self.layer_more.action_map["Выше"]
        self.down_btn = self.layer_more.action_map["Ниже"]
        self.remove_btn = self.layer_more.action_map["Удалить слой"]

        self.file_edit = QLineEdit()
        self.file_edit.setReadOnly(True)
        self.file_btn = QPushButton("Файл…")
        self.file_btn.clicked.connect(self._pick_file)
        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText("Текст слоя (перенос строки не нужен)")
        self.text_edit.editingFinished.connect(lambda: self._set("text", self.text_edit.text()))
        self.x = self._spin(0.0, 1.0, 0.5, 0.01, 2)
        self.y = self._spin(0.0, 1.0, 0.5, 0.01, 2)
        self.scale = self._spin(0.01, 2.0, 0.3, 0.01, 2)
        self.opacity = self._spin(0.0, 1.0, 1.0, 0.05, 2)
        self.rotation = self._spin(-180.0, 180.0, 0.0, 1.0, 1)
        self.font_size = self._spin(0.01, 0.3, 0.05, 0.005, 3)
        self.start = self._spin(0.0, 86400.0, 0.0, 0.1, 2)
        self.start.setSuffix(" с")
        self.open_end = QCheckBox("до конца ролика")
        self.open_end.setChecked(True)
        self.end = self._spin(0.0, 86400.0, 5.0, 0.1, 2)
        self.end.setSuffix(" с")
        self.audio_check = QCheckBox("Звук слоя (только для видео)")
        self.audio_check.toggled.connect(lambda value: self._set("audio", bool(value)))
        self.volume = self._spin(0.0, 2.0, 1.0, 0.05, 2)
        self.color_btn = QPushButton("Цвет текста…")
        self.color_btn.clicked.connect(lambda: self._pick_color("color"))
        self.bg_btn = QPushButton("Подложка…")
        self.bg_btn.clicked.connect(lambda: self._pick_color("background"))
        self.bg_clear = QPushButton("Без подложки")
        self.bg_clear.clicked.connect(lambda: self._set("background", ""))
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)

        for name, widget in (("x", self.x), ("y", self.y), ("scale", self.scale), ("opacity", self.opacity),
                             ("rotation", self.rotation), ("font_size", self.font_size),
                             ("start", self.start), ("end", self.end), ("volume", self.volume)):
            widget.valueChanged.connect(lambda value, n=name: self._set(n, self._value_for(n, value)))
        self.open_end.toggled.connect(self._on_open_end)

        form_box = QWidget()
        form = QFormLayout(form_box)
        file_row = FlowBox()
        file_row.addWidget(self.file_edit, 1)
        file_row.addWidget(self.file_btn)
        form.addRow("Файл:", file_row)
        form.addRow("Текст:", self.text_edit)
        form.addRow("Размер текста (доля высоты):", self.font_size)
        colors = FlowBox()  # три кнопки с длинными подписями переносятся, а не растягивают колонку
        colors.addWidget(self.color_btn)
        colors.addWidget(self.bg_btn)
        colors.addWidget(self.bg_clear)
        form.addRow("Цвета:", colors)
        form.addRow("Центр по горизонтали (0–1):", self.x)
        form.addRow("Центр по вертикали (0–1):", self.y)
        form.addRow("Ширина (доля кадра):", self.scale)
        form.addRow("Прозрачность (0–1):", self.opacity)
        form.addRow("Поворот, градусов:", self.rotation)
        form.addRow("Появляется в:", self.start)
        end_row = FlowBox()
        end_row.addWidget(self.open_end)
        end_row.addWidget(self.end)
        form.addRow("Исчезает в:", end_row)
        form.addRow(self.audio_check)
        form.addRow("Громкость звука (0–2):", self.volume)
        form.addRow(self.hint)

        buttons = FlowBox()
        buttons.addWidget(self.add_kind, 1)
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.layer_more)

        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        left.addWidget(buttons)
        root = QVBoxLayout(self)  # список над формой: узкая колонка не растягивает страницу
        root.setContentsMargins(0, 0, 0, 0)
        root.addLayout(left, 1)
        root.addWidget(form_box, 1)
        self._sync_form()

    # Публичный интерфейс

    def layers(self) -> list[Layer]:
        return list(self._layers)

    def set_layers(self, layers: list[Layer]) -> None:
        self._layers = list(layers)
        self._refresh_list()
        self._select(0 if self._layers else -1)

    # Внутреннее

    @staticmethod
    def _spin(low: float, high: float, value: float, step: float, decimals: int) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(low, high)
        box.setSingleStep(step)
        box.setDecimals(decimals)
        box.setValue(value)
        return box

    def _value_for(self, name: str, value: float):
        return value

    def _refresh_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for index, layer in enumerate(self._layers, start=1):
            label = layer.name or (layer.text[:24] if layer.kind == "text" else Path(layer.source).name) or KIND_TITLES[layer.kind]
            self.list.addItem(f"{index}. {KIND_TITLES[layer.kind]}: {label}")
        self.list.blockSignals(False)
        if 0 <= self._current < self.list.count():
            self.list.setCurrentRow(self._current)

    def _select(self, row: int) -> None:
        self._current = row if 0 <= row < len(self._layers) else -1
        self._sync_form()

    def _current_layer(self) -> Layer | None:
        return self._layers[self._current] if self._current >= 0 else None

    def _sync_form(self) -> None:
        layer = self._current_layer()
        self._loading = True
        try:
            enabled = layer is not None
            for widget in (self.file_edit, self.file_btn, self.text_edit, self.x, self.y, self.scale,
                           self.opacity, self.rotation, self.font_size, self.start, self.open_end, self.end,
                           self.color_btn, self.bg_btn, self.bg_clear, self.remove_btn, self.up_btn,
                           self.down_btn, self.audio_check, self.volume):
                widget.setEnabled(enabled)
            self.layer_more.setEnabled(enabled)
            if layer is None:
                self.hint.setText("Слоёв пока нет. Выберите вид и нажмите «Добавить слой».")
                self.file_edit.setText("")
                self.text_edit.setText("")
                return
            self.file_edit.setText(layer.source)
            self.file_btn.setEnabled(layer.kind != "text")
            self.text_edit.setEnabled(layer.kind == "text")
            self.font_size.setEnabled(layer.kind == "text")
            self.text_edit.setText(layer.text)
            self.x.setValue(layer.x)
            self.y.setValue(layer.y)
            self.scale.setValue(layer.scale)
            self.scale.setEnabled(layer.kind != "text")
            self.opacity.setValue(layer.opacity)
            self.rotation.setValue(layer.rotation)
            self.font_size.setValue(layer.font_size)
            self.start.setValue(layer.start)
            self.open_end.setChecked(layer.end is None)
            self.end.setEnabled(layer.end is not None)
            self.end.setValue(layer.end if layer.end is not None else max(layer.start + 5.0, self.end.value()))
            self.color_btn.setText(f"Цвет: {layer.color}")
            self.bg_btn.setText(f"Подложка: {layer.background or 'нет'}")
            is_video = layer.kind == "video"
            self.audio_check.setEnabled(is_video)
            self.audio_check.setChecked(bool(layer.audio) and is_video)
            self.volume.setValue(layer.volume)
            self.volume.setEnabled(is_video and layer.audio)
            self.hint.setText("")
        finally:
            self._loading = False

    def _set(self, name: str, value) -> None:
        if self._loading:
            return
        layer = self._current_layer()
        if layer is None:
            return
        try:
            candidate = replace(layer, **{name: value})
            candidate.validate()
        except (OverlayError, TypeError, ValueError) as exc:
            self.hint.setText(f"Не применено: {exc}")
            return
        self._layers[self._current] = candidate
        self.hint.setText("")
        self._refresh_list()
        self.changed.emit()

    def _on_open_end(self, is_open: bool) -> None:
        self.end.setEnabled(not is_open)
        if self._loading:
            return
        self._set("end", None if is_open else max(self.start.value() + 0.1, self.end.value()))

    def _add(self) -> None:
        kind = self.add_kind.currentData()
        layer = Layer(kind=kind, text="Текст" if kind == "text" else "", source="" if kind == "text" else "",
                      name=KIND_TITLES[kind])
        self._layers.append(layer)
        self._current = len(self._layers) - 1
        self._refresh_list()
        self._sync_form()
        self.changed.emit()
        if kind != "text":
            self._pick_file()

    def _remove(self) -> None:
        if self._current < 0:
            return
        del self._layers[self._current]
        self._current = min(self._current, len(self._layers) - 1)
        self._refresh_list()
        self._sync_form()
        self.changed.emit()

    def _move(self, step: int) -> None:
        index = self._current + step
        if self._current < 0 or not 0 <= index < len(self._layers):
            return
        self._layers[self._current], self._layers[index] = self._layers[index], self._layers[self._current]
        self._current = index
        self._refresh_list()
        self._sync_form()
        self.changed.emit()

    def _pick_file(self) -> None:
        layer = self._current_layer()
        if layer is None or layer.kind == "text":
            return
        path, _ = QFileDialog.getOpenFileName(self, "Файл слоя", "", FILE_FILTERS.get(layer.kind, "Все файлы (*)"))
        if not path:
            return
        suffix = Path(path).suffix.lower()
        allowed = VIDEO_EXTENSIONS if layer.kind == "video" else IMAGE_EXTENSIONS
        if suffix not in allowed:
            self.hint.setText(f"Формат {suffix} не подходит для этого вида слоя")
            return
        self._set("source", path)
        self._sync_form()

    def _pick_color(self, name: str) -> None:
        layer = self._current_layer()
        if layer is None:
            return
        current = getattr(layer, name) or "#FFFFFF"
        color = QColorDialog.getColor(QColor(current), self, "Цвет")
        if color.isValid():
            self._set(name, color.name(QColor.NameFormat.HexRgb).upper())
            self._sync_form()
