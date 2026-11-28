"""Страница «AI Монтаж»: распознавание речи, выбор моментов, добавление в ролик.

Анализ идёт в фоне. Транскрипт кэшируется, поэтому повторный запуск с другими
параметрами быстрее. Отмена работает во время распознавания и между этапами.
"""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.app_platform.paths import cache_dir
from ai_video_editor.core.analysis import AnalysisCancelled, AnalysisParams, Candidate, analyze_media
from ai_video_editor.core.formatting import format_duration
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

LANGUAGES = (("Авто", None), ("Русский", "ru"), ("English", "en"))


class AnalysisPage(QWidget):
    timeline_changed = Signal()

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.project_id: int | None = None
        self._worker: TaskWorker | None = None
        self._candidates: list[Candidate] = []
        self._media_ids: list[int] = []

        title = QLabel("AI Монтаж")
        title.setObjectName("title")

        self.media_combo = QComboBox()
        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, 50)
        self.count_spin.setValue(10)
        self.target_spin = QSpinBox()
        self.target_spin.setRange(15, 90)
        self.target_spin.setSingleStep(5)
        self.target_spin.setValue(32)
        self.target_spin.setSuffix(" с")
        self.language_combo = QComboBox()
        for label, code in LANGUAGES:
            self.language_combo.addItem(label, code)

        settings_box = QGroupBox("Параметры")
        form = QFormLayout(settings_box)
        form.addRow("Исходное видео:", self.media_combo)
        form.addRow("Сколько клипов:", self.count_spin)
        form.addRow("Длительность клипа:", self.target_spin)
        form.addRow("Язык речи:", self.language_combo)

        self.run_btn = QPushButton("Запустить AI-анализ")
        self.run_btn.setObjectName("primary")
        self.run_btn.clicked.connect(self.start_analysis)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel)
        buttons = QHBoxLayout()
        buttons.addWidget(self.run_btn, 1)
        buttons.addWidget(self.cancel_btn)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setWordWrap(True)

        self.results = QListWidget()
        self.results.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.add_btn = QPushButton("Добавить выбранный в ролик")
        self.add_btn.setEnabled(False)
        self.add_btn.clicked.connect(self.add_selected_to_timeline)
        self.results.itemDoubleClicked.connect(lambda _item: self.add_selected_to_timeline())

        note = QLabel(
            "Распознавание речи идёт локально (faster-whisper). При первом запуске модель "
            "скачивается из интернета, это несколько сотен мегабайт."
        )
        note.setObjectName("hint")
        note.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(settings_box)
        layout.addLayout(buttons)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(QLabel("Найденные моменты (по убыванию оценки):"))
        layout.addWidget(self.results, 1)
        layout.addWidget(self.add_btn)
        layout.addWidget(note)

    # Проект

    def set_project(self, project_id: int) -> None:
        self.project_id = project_id
        self._candidates = []
        self.results.clear()
        self.media_combo.clear()
        self._media_ids = []
        for row in self.ctx.db.list_media(project_id):
            if row.info.kind == "video" and row.info.has_audio:
                self.media_combo.addItem(f"{row.info.name} · {format_duration(row.info.duration)}")
                self._media_ids.append(row.id)
        self.run_btn.setEnabled(bool(self._media_ids) and self.ctx.tools_ready)
        if not self._media_ids:
            self.status.setText("В проекте нет видео со звуком. Добавьте его на странице «Создание видео».")
        else:
            self.status.setText("")
        self.add_btn.setEnabled(False)

    # Анализ

    def start_analysis(self) -> None:
        if self._worker is not None or self.project_id is None or not self._media_ids:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Нет ffmpeg", "Не найдены ffmpeg и ffprobe.")
            return

        row = next((m for m in self.ctx.db.list_media(self.project_id) if m.id == self._media_ids[self.media_combo.currentIndex()]), None)
        if row is None:
            return
        target = float(self.target_spin.value())
        params = AnalysisParams(
            count=self.count_spin.value(),
            min_dur=max(5.0, round(target * 0.6, 1)),
            max_dur=min(120.0, round(target * 1.5, 1)),
            target_dur=target,
            language=self.language_combo.currentData(),
        )
        media_path = Path(row.info.path)
        work = cache_dir() / "analysis"  # подпапка на каждый файл создаётся внутри analyze_media

        worker = TaskWorker(
            lambda report, cancel: analyze_media(
                media_path,
                work,
                params,
                on_progress=report,
                cancel=cancel,
            ),
            self,
        )
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_done)
        worker.failed.connect(self._on_failed)
        worker.cancelled.connect(lambda: self.status.setText("Анализ отменён"))
        worker.finished.connect(self._on_finished)
        self._worker = worker

        self.results.clear()
        self._candidates = []
        self.add_btn.setEnabled(False)
        self.run_btn.setEnabled(False)
        self.cancel_btn.setVisible(True)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.status.setText("Запуск…")
        worker.start()

    def _cancel(self) -> None:
        if self._worker is not None:
            self._worker.request_cancel()
            self.status.setText("Отмена…")

    def _on_progress(self, fraction: float, text: str) -> None:
        self.progress.setValue(int(fraction * 100))
        self.status.setText(text)

    def _on_done(self, result: object) -> None:
        candidates, language = result  # type: ignore[misc]
        self._candidates = list(candidates)
        for index, cand in enumerate(self._candidates, start=1):
            text = (
                f"#{index} · оценка {cand.score:.1f} · "
                f"{format_duration(cand.start)} → {format_duration(cand.end)} "
                f"({format_duration(cand.duration)})\n{cand.title}"
            )
            if cand.hook:
                text += f"\nХук: {cand.hook}"
            if cand.text:
                snippet = cand.text if len(cand.text) <= 160 else cand.text[:157].rstrip() + "…"
                text += f"\nТекст: {snippet}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, index - 1)
            self.results.addItem(item)
        lang_note = f" · язык: {language}" if language else ""
        self.status.setText(f"Найдено моментов: {len(self._candidates)}{lang_note}")
        self.add_btn.setEnabled(bool(self._candidates))
        if not self._candidates:
            self.status.setText("Подходящих моментов не найдено. Попробуйте другую длительность или видео с речью.")

    def _on_failed(self, message: str) -> None:
        self.status.setText("Ошибка анализа")
        QMessageBox.critical(self, "Ошибка AI-анализа", message)

    def _on_finished(self) -> None:
        self._worker = None
        self.progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self.run_btn.setEnabled(bool(self._media_ids) and self.ctx.tools_ready)

    # Ролик

    def add_selected_to_timeline(self) -> None:
        if self.project_id is None:
            return
        item = self.results.currentItem()
        if item is None:
            self.status.setText("Выберите момент в списке")
            return
        cand = self._candidates[int(item.data(Qt.ItemDataRole.UserRole))]
        media_id = self._media_ids[self.media_combo.currentIndex()]
        self.ctx.db.add_clip(self.project_id, media_id, cand.start, cand.end)
        self.status.setText(f"Добавлено в ролик: {cand.title}")
        self.timeline_changed.emit()
