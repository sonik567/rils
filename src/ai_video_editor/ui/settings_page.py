"""Настройки: проверка энкодеров, ручной выбор кодера, пути к инструментам."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.app_platform.paths import cache_dir, data_dir
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.resource_panel import ResourcePanel

CODEC_TITLES = {"h264": "H.264", "h265": "H.265"}
KIND_TITLES = {"hardware": "аппаратный", "software": "программный"}


class SettingsPage(QWidget):
    def __init__(self, ctx: AppContext, on_recheck) -> None:
        super().__init__()
        self.ctx = ctx
        self._on_recheck = on_recheck

        title = QLabel("Настройки")
        title.setObjectName("title")

        encoders_box = QGroupBox("Видеоэнкодеры")
        encoders_layout = QVBoxLayout(encoders_box)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Энкодер", "Кодек", "Тип", "Статус"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        self.override_combos: dict[str, QComboBox] = {}
        override_form = QFormLayout()
        for codec in ("h264", "h265"):
            combo = QComboBox()
            combo.currentIndexChanged.connect(lambda _i, c=codec: self._save_override(c))
            self.override_combos[codec] = combo
            override_form.addRow(f"Энкодер для {CODEC_TITLES[codec]}:", combo)

        self.recheck_btn = QPushButton("Проверить заново")
        self.recheck_btn.clicked.connect(lambda: self._on_recheck(True))
        hint = QLabel(
            "Автоматически выбирается первый работающий аппаратный энкодер, "
            "при его отсутствии — программный. Ручной выбор применяется, только если он работает."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        encoders_layout.addWidget(self.table)
        encoders_layout.addLayout(override_form)
        encoders_layout.addWidget(hint)
        encoders_layout.addWidget(self.recheck_btn, 0, Qt.AlignmentFlag.AlignLeft)

        tools_box = QGroupBox("Инструменты и папки")
        tools_form = QFormLayout(tools_box)
        self.ffmpeg_label = QLabel()
        self.ffprobe_label = QLabel()
        self.data_label = QLabel(str(data_dir()))
        self.cache_label = QLabel(str(cache_dir()))
        for label in (self.ffmpeg_label, self.ffprobe_label, self.data_label, self.cache_label):
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pick_ffmpeg = QPushButton("Указать ffmpeg…")
        pick_ffmpeg.clicked.connect(self._pick_ffmpeg)
        tools_form.addRow("ffmpeg:", self.ffmpeg_label)
        tools_form.addRow("ffprobe:", self.ffprobe_label)
        tools_form.addRow("Данные проектов:", self.data_label)
        tools_form.addRow("Кэш:", self.cache_label)
        tools_form.addRow(pick_ffmpeg)
        note = QLabel("После смены пути к ffmpeg перезапустите приложение.")
        note.setObjectName("hint")
        tools_form.addRow(note)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(encoders_box)
        self.resources = ResourcePanel(ctx)
        layout.addWidget(self.resources)
        layout.addWidget(tools_box)
        layout.addStretch(1)

        self._refresh_tools()
        self.refresh_encoders()

    def _refresh_tools(self) -> None:
        self.ffmpeg_label.setText(self.ctx.ffmpeg or "не найден")
        self.ffprobe_label.setText(self.ctx.ffprobe or "не найден")

    def refresh_encoders(self) -> None:
        checks = self.ctx.encoder_checks
        self.table.setRowCount(0)
        if checks is None:
            self._add_row("проверяется…", "", "", "")
        else:
            for check in checks:
                enc = check.encoder
                if not check.compiled_in:
                    status = "нет в сборке FFmpeg"
                elif check.works:
                    status = "работает"
                else:
                    status = f"не работает: {check.message}"
                self._add_row(
                    f"{enc.label} ({enc.name})",
                    CODEC_TITLES[enc.codec],
                    KIND_TITLES[enc.kind],
                    status,
                )
        self.recheck_btn.setEnabled(checks is not None and bool(self.ctx.ffmpeg))
        self._refresh_overrides()

    def _add_row(self, *values: str) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column, value in enumerate(values):
            self.table.setItem(row, column, QTableWidgetItem(value))

    def _refresh_overrides(self) -> None:
        overrides = self.ctx.db.get_setting("encoder_overrides", {}) or {}
        checks = self.ctx.encoder_checks or []
        for codec, combo in self.override_combos.items():
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Автоматически", None)
            for check in checks:
                if check.encoder.codec == codec and check.works:
                    combo.addItem(f"{check.encoder.label} ({check.encoder.name})", check.encoder.name)
            index = combo.findData(overrides.get(codec))
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.setEnabled(checks != [])
            combo.blockSignals(False)

    def _save_override(self, codec: str) -> None:
        overrides = dict(self.ctx.db.get_setting("encoder_overrides", {}) or {})
        value = self.override_combos[codec].currentData()
        if value:
            overrides[codec] = value
        else:
            overrides.pop(codec, None)
        self.ctx.db.set_setting("encoder_overrides", overrides)
        self._refresh_tools()

    def _pick_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите ffmpeg")
        if path:
            self.ctx.db.set_setting("ffmpeg_path", path)
            self.ffmpeg_label.setText(f"{path} (применится после перезапуска)")
