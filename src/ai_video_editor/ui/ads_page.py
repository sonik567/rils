"""Реклама: шаблоны слоёв (видео, изображения, PNG, логотип, текст), которые накладываются на ролики.

Шаблон не меняет исходные видео: слои добавляются при сборке каждого ролика. Один шаблон можно
сделать шаблоном по умолчанию: тогда он предлагается всем способам создания по умолчанию.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.core.overlay import OverlayError, OverlayTemplate, render_template_preview
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.layer_editor import LayerEditor


class AdsPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.store = AdTemplateStore(ctx.db)
        self._current: str | None = None  # имя редактируемого шаблона
        self._dirty = False

        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_pick)
        self.new_btn = QPushButton("Новый шаблон")
        self.new_btn.clicked.connect(self._new)
        self.delete_btn = QPushButton("Удалить шаблон")
        self.delete_btn.setObjectName("danger")
        self.delete_btn.clicked.connect(self._delete)

        self.name = QLineEdit()
        self.name.setPlaceholderText("Название шаблона, например «Бренд канала»")
        self.name.textEdited.connect(lambda _t: self._mark_dirty())
        self.editor = LayerEditor()
        self.editor.changed.connect(self._mark_dirty)
        self.default_check = QCheckBox("Шаблон по умолчанию для всех новых роликов")
        self.save_btn = QPushButton("Сохранить шаблон")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self._save)
        self.preview_btn = QPushButton("Предпросмотр кадра")
        self.preview_btn.clicked.connect(self._preview)
        self.preview_label = QLabel("Предпросмотр появится здесь")
        self.preview_label.setObjectName("hint")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(270, 480)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        left = QVBoxLayout()
        left.addWidget(QLabel("Шаблоны"))
        left.addWidget(self.list, 1)
        left.addWidget(self.new_btn)
        left.addWidget(self.delete_btn)

        right = QVBoxLayout()
        right.addWidget(QLabel("Название"))
        right.addWidget(self.name)
        right.addWidget(QLabel("Слои (поверх видео, по порядку снизу вверх)"))
        right.addWidget(self.editor, 1)
        right.addWidget(self.default_check)
        actions = FlowBox()
        actions.addWidget(self.save_btn)
        actions.addWidget(self.preview_btn)
        actions.addStretch(1)
        right.addWidget(actions)
        right.addWidget(self.status)

        preview_col = QVBoxLayout()
        preview_col.addWidget(QLabel("Кадр шаблона (серый фон)"))
        preview_col.addWidget(self.preview_label, 1)

        body = QHBoxLayout()
        body.addLayout(left, 1)
        body.addLayout(right, 2)
        body.addLayout(preview_col, 1)

        title = QLabel("Реклама")
        title.setObjectName("title")
        hint = QLabel("Шаблон накладывает слои на ролик при сборке: исходное видео не меняется. "
                      "Выбрать шаблон можно в Split Screen, Редакторе, AI Монтаже и Live-записи.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(body, 1)

        self.refresh()

    # Список

    def refresh(self) -> None:
        keep = self._current
        self.list.blockSignals(True)
        self.list.clear()
        default = self.store.default_name()
        for tpl in self.store.list():
            label = tpl.name + ("  · по умолчанию" if tpl.name == default else "")
            self.list.addItem(label)
            self.list.item(self.list.count() - 1).setData(Qt.ItemDataRole.UserRole, tpl.name)
        self.list.blockSignals(False)
        if keep:
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.ItemDataRole.UserRole) == keep:
                    self.list.setCurrentRow(i)
                    return
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._load(None)

    def _on_pick(self, current, _previous) -> None:
        if self._dirty and not self._confirm_discard():
            # Вернуть выделение к редактируемому шаблону, не теряя правок.
            self.list.blockSignals(True)
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.ItemDataRole.UserRole) == self._current:
                    self.list.setCurrentRow(i)
            self.list.blockSignals(False)
            return
        name = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self._load(name)

    def _load(self, name: str | None) -> None:
        self._current = name
        tpl = self.store.get(name) if name else None
        self.name.setText(tpl.name if tpl else "")
        self.editor.set_layers(list(tpl.layers) if tpl else [])
        self.default_check.setChecked(bool(tpl) and self.store.default_name() == tpl.name)
        self._dirty = False
        self.status.setText("" if tpl else "Создайте шаблон кнопкой «Новый шаблон».")

    def _confirm_discard(self) -> bool:
        answer = QMessageBox.question(self, "Реклама", "Есть несохранённые изменения. Отбросить их?")
        return answer == QMessageBox.StandardButton.Yes

    def _mark_dirty(self) -> None:
        self._dirty = True

    def _new(self) -> None:
        if self._dirty and not self._confirm_discard():
            return
        self.list.blockSignals(True)
        self.list.clearSelection()
        self.list.setCurrentRow(-1)
        self.list.blockSignals(False)
        self._load(None)
        self.name.setText("Новый шаблон")
        self._dirty = True

    # Сохранение

    def _save(self) -> None:
        name = self.name.text().strip()
        try:
            template = OverlayTemplate(name=name, layers=tuple(self.editor.layers()))
            template.validate()
        except OverlayError as exc:
            self.status.setText(f"Не сохранено: {exc}")
            return
        if not name:
            self.status.setText("Не сохранено: введите название шаблона")
            return
        if self._current and self._current != name and self.store.get(name) is not None:
            self.status.setText(f"Не сохранено: шаблон «{name}» уже есть")
            return
        try:
            if self._current and self._current != name:
                self.store.delete(self._current)  # переименование: старое имя убираем
            self.store.save(template)
            if self.default_check.isChecked():
                self.store.set_default(name)
            elif self.store.default_name() == name:
                self.store.set_default(None)
        except AdTemplateError as exc:
            self.status.setText(f"Не сохранено: {exc}")
            return
        self._current = name
        self._dirty = False
        self.refresh()
        self.status.setText(f"Шаблон «{name}» сохранён.")

    def _delete(self) -> None:
        if self._current is None:
            return
        answer = QMessageBox.question(self, "Реклама", f"Удалить шаблон «{self._current}»? Готовые ролики не изменятся.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.store.delete(self._current)
        self._dirty = False
        self._current = None
        self.refresh()

    # Предпросмотр

    def _preview(self) -> None:
        if not self.ctx.tools_ready:
            self.status.setText("Не найден ffmpeg — предпросмотр недоступен.")
            return
        try:
            template = OverlayTemplate(name=self.name.text().strip() or "предпросмотр",
                                       layers=tuple(self.editor.layers()))
            template.validate()
            if template.is_empty:
                self.status.setText("Добавьте хотя бы один слой, чтобы увидеть предпросмотр.")
                return
            folder = self.ctx.thumbs_dir
            png = render_template_preview(template, Path(folder) / "ad_preview.png", self.ctx.ffmpeg,
                                          Path(folder), at=0.5)
        except OverlayError as exc:
            self.status.setText(f"Предпросмотр не построен: {exc}")
            return
        pixmap = QPixmap(str(png))
        if pixmap.isNull():
            self.status.setText("Кадр не удалось загрузить.")
            return
        self.preview_label.setPixmap(pixmap.scaledToHeight(480, Qt.TransformationMode.SmoothTransformation))
        self.status.setText("Кадр на 0,5 секунды. Положение и время сверяйте по нему.")
