"""Страница «AI Монтаж».

Вкладки:
- «Моменты» — найденные фрагменты: предпросмотр, выбор нескольких, сортировка,
  пакетное создание отдельных роликов (каждый момент — свой файл).
- «Транскрипция» — полный текст с таймкодами, копирование, предпросмотр фрагмента.

Анализ и рендер идут в фоне и отменяются. Транскрипт кэшируется по файлу.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QComboBox,
    QInputDialog,
    QSplitter,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.ui.collapsible import CollapsibleSection, db_store
from ai_video_editor.ui.theme import ACCENT
from ai_video_editor.core.translate import TARGET_LANGUAGES, ArgosTranslator, translate_segments
from ai_video_editor.ui.ad_insert_box import AdInsertBox
from ai_video_editor.ui.project_page import ProjectPage
from ai_video_editor.app_platform.paths import cache_dir
from ai_video_editor.core import subtitles as subs
from ai_video_editor.core.analysis import (
    AnalysisCancelled,
    AnalysisParams,
    Candidate,
    analysis_workdir,
    analyze_media,
    load_analysis,
)
from ai_video_editor.core.resources import limited
from ai_video_editor.core.clips import (
    ASPECTS,
    MODES,
    ClipRequest,
    render_separate_clips,
    render_subtitle_preview,
)
from ai_video_editor.core.formatting import format_duration
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.core.overlay import make_finisher
from ai_video_editor.core.ad_insert import AdError, render_clips_with_ads
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.subtitle_panel import SubtitlePanel
from ai_video_editor.ui.word_editor import WordEditorDialog
from ai_video_editor.ui.workers import TaskWorker

LANGUAGES = (("Авто", None), ("Русский", "ru"), ("English", "en"))
SORTS = (("По оценке", "score"), ("По времени в видео", "time"))
MODE_LABELS = {"blur": "Размытый фон (весь кадр)", "crop": "Центральный кроп"}


def analysis_root() -> Path:
    return cache_dir() / "analysis"


def _default_export_folder() -> str:
    movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    return movies or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation)


class AnalysisPage(QWidget):
    # Пути созданных роликов: библиотека добавляет их как готовые ролики.
    clips_ready = Signal(list)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.project_id: int | None = None
        self._worker: TaskWorker | None = None
        self._clip_worker: TaskWorker | None = None
        self._preview_worker: TaskWorker | None = None
        self._candidates: list[Candidate] = []
        self._transcript: list[dict] = []
        # Перевод субтитров: язык, переведённые сегменты и кэш на время сессии.
        self._source_language = ""
        self._sub_lang = ""
        self._sub_segments: list[dict] = []
        self._translated: dict[str, list[dict]] = {}
        self._translate_worker: TaskWorker | None = None
        self._media_ids: list[int] = []
        self._media_paths: list[Path] = []
        self._pending_seek_ms: int | None = None
        self._play_end_ms: int | None = None
        self._media_index = -1

        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.positionChanged.connect(self._on_position)
        self._player.errorOccurred.connect(lambda _e, msg: self.status.setText(f"Ошибка воспроизведения: {msg}"))

        title = QLabel(f'AI <span style="color:{ACCENT}">Монтаж</span>')
        title.setObjectName("title")
        title.setTextFormat(Qt.TextFormat.RichText)
        # Подсказки о возможностях, как на витрине: что умеет страница одним взглядом.
        chips = FlowBox()
        for text, accent in (("YouTube", False), ("Twitch", False), ("Файл", False),
                             ("Субтитры", False), ("Перевод", True), ("Реклама", True)):
            chip = QLabel(text)
            chip.setObjectName("chipAccent" if accent else "chip")
            chips.addWidget(chip)
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(chips)

        # Проект и его материалы: вместо отдельной страницы «Создание видео».
        self.project_page = ProjectPage(ctx, compact=True)
        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(220)
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        new_project_btn = QPushButton("Новый проект")
        new_project_btn.setObjectName("primary")
        new_project_btn.clicked.connect(self.create_project)
        project_more = more_button([("Удалить проект", self.delete_project)])
        project_row = FlowBox()
        project_row.addWidget(QLabel("Проект:"))
        project_row.addWidget(self.project_combo, 1)
        project_row.addWidget(new_project_btn)
        project_row.addWidget(project_more)

        self.media_combo = QComboBox()
        self.media_combo.currentIndexChanged.connect(self._on_media_changed)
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

        settings_box = QGroupBox("Анализ")
        form = QFormLayout(settings_box)
        form.addRow("Исходное видео:", self.media_combo)
        # Редко меняемые параметры — в сворачиваемом блоке, состояние запоминается.
        load, save = db_store(ctx.db)
        self.advanced = CollapsibleSection("Дополнительные настройки", "analysis.advanced",
                                           load=load, save=save)
        advanced_form = QFormLayout()
        advanced_form.addRow("Сколько моментов искать:", self.count_spin)
        advanced_form.addRow("Длительность клипа:", self.target_spin)
        advanced_form.addRow("Язык речи:", self.language_combo)
        self.advanced.add_layout(advanced_form)
        form.addRow(self.advanced)

        self.run_btn = QPushButton("Запустить AI-анализ")
        self.run_btn.setObjectName("primary")
        self.run_btn.clicked.connect(self.start_analysis)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel)
        run_row = FlowBox()
        run_row.addWidget(self.run_btn, 1)
        run_row.addWidget(self.cancel_btn)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setWordWrap(True)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_moments_tab(), "Моменты")
        self.tabs.addTab(self._build_transcript_tab(), "Транскрипция")

        self.video = QVideoWidget()
        self._player.setVideoOutput(self.video)
        self.video.setMinimumHeight(260)
        self.preview_info = QLabel("Предпросмотр: выберите момент и нажмите «Предпросмотр»")
        self.preview_info.setObjectName("hint")
        self.stop_btn = QPushButton("■ Стоп")
        self.stop_btn.clicked.connect(self._stop_preview)

        preview_row = FlowBox()
        preview_row.addWidget(self.preview_info, 1)
        preview_row.addWidget(self.stop_btn)

        note = QLabel(
            "Распознавание речи идёт локально (faster-whisper). Первый запуск скачивает модель, "
            "это несколько сотен мегабайт."
        )
        note.setObjectName("hint")
        note.setWordWrap(True)

        # Вся страница прокручивается: иначе на небольшом окне нижние элементы уходят за край.
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(settings_box)
        self.ad_insert = AdInsertBox(ctx)
        self.ad_insert.setTitle("")
        ads_section = CollapsibleSection("Реклама в роликах", "analysis.ads", load=load, save=save)
        ads_section.add_widget(self.ad_insert)
        right_layout.addWidget(ads_section)
        right_layout.addWidget(run_row)
        right_layout.addWidget(self.progress)
        right_layout.addWidget(self.status)
        right_layout.addWidget(self.tabs, 1)
        right_layout.addWidget(self.video)
        right_layout.addWidget(preview_row)
        right_layout.addWidget(note)
        self.tabs.setMinimumHeight(360)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.project_page)
        split.addWidget(right)
        split.setSizes([340, 760])
        split.setMinimumHeight(560)

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addLayout(header)
        layout.addWidget(project_row)
        layout.addWidget(split, 1)
        self.project_page.media_changed.connect(self._on_media_library_changed)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self._set_moment_controls(False)
        self._fill_projects()

    def _build_moments_tab(self) -> QWidget:
        tab = QWidget()
        self.sort_combo = QComboBox()
        for label, key in SORTS:
            self.sort_combo.addItem(label, key)
        self.sort_combo.currentIndexChanged.connect(lambda _i: self._refresh_moments())

        self.results = QListWidget()
        self.results.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.results.itemDoubleClicked.connect(lambda _item: self.preview_selected())
        self.results.itemSelectionChanged.connect(self._update_selection_info)

        self.moment_more = more_button([
            ("Выбрать все", self.results.selectAll),
            ("Снять выделение", self.results.clearSelection),
        ])
        self.preview_btn = QPushButton("▶ Предпросмотр")
        self.preview_btn.clicked.connect(self.preview_selected)

        self.aspect_combo = QComboBox()
        for aspect in ASPECTS:
            self.aspect_combo.addItem(aspect, aspect)
        self.mode_combo = QComboBox()
        for mode in MODES:
            self.mode_combo.addItem(MODE_LABELS[mode], mode)
        self.create_btn = QPushButton("Создать отдельные ролики")
        self.create_btn.setObjectName("primary")
        self.create_btn.clicked.connect(self.create_separate_clips)

        self.subtitle_panel = SubtitlePanel()
        # Субтитры одного выбранного момента: предпросмотр и правка слов в одном меню.
        self.subtitle_more = more_button([
            ("Предпросмотр субтитров", self.preview_subtitles),
            ("Редактировать слова…", self.edit_words),
        ], text="Субтитры ▾")
        self.preview_sub_btn = self.subtitle_more.action_map["Предпросмотр субтитров"]
        self.edit_words_btn = self.subtitle_more.action_map["Редактировать слова…"]
        self.sub_status = QLabel("")
        self.sub_status.setObjectName("hint")

        self.selection_info = QLabel("")
        self.selection_info.setObjectName("hint")

        top = FlowBox()
        top.addWidget(QLabel("Сортировка:"))
        top.addWidget(self.sort_combo)
        top.addStretch(1)
        top.addWidget(self.moment_more)

        self.sub_lang_combo = QComboBox()
        self.sub_lang_combo.addItem("Как в видео", "")
        for code, name in TARGET_LANGUAGES:
            self.sub_lang_combo.addItem(name, code)
        self.sub_lang_combo.currentIndexChanged.connect(self._on_sub_language)
        subtitle_row = FlowBox()
        subtitle_row.addWidget(QLabel("Язык субтитров:"))
        subtitle_row.addWidget(self.sub_lang_combo)
        subtitle_row.addWidget(self.subtitle_more)
        subtitle_row.addStretch(1)
        subtitle_row.addWidget(self.sub_status, 2)

        self.ad = AdChoice(AdTemplateStore(self.ctx.db), label="Реклама:")
        bottom = FlowBox()
        bottom.addWidget(self.preview_btn)
        bottom.addStretch(1)
        bottom.addWidget(QLabel("Формат:"))
        bottom.addWidget(self.aspect_combo)
        bottom.addWidget(self.mode_combo)
        bottom.addWidget(self.ad, 1)
        bottom.addWidget(self.create_btn)

        self.clip_progress = QProgressBar()
        self.clip_progress.setVisible(False)
        self.clip_cancel_btn = QPushButton("Отменить создание")
        self.clip_cancel_btn.setVisible(False)
        self.clip_cancel_btn.clicked.connect(self._cancel_clips)
        clip_row = FlowBox()
        clip_row.addWidget(self.clip_progress, 1)
        clip_row.addWidget(self.clip_cancel_btn)

        layout = QVBoxLayout(tab)
        layout.addWidget(top)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.selection_info)
        layout.addWidget(self.subtitle_panel)
        layout.addWidget(subtitle_row)
        layout.addWidget(bottom)
        layout.addWidget(clip_row)
        return tab

    def _build_transcript_tab(self) -> QWidget:
        tab = QWidget()
        self.transcript_list = QListWidget()
        self.transcript_list.itemDoubleClicked.connect(self._preview_transcript_item)
        self.copy_btn = QPushButton("Копировать весь текст")
        self.copy_btn.clicked.connect(self._copy_transcript)
        self.transcript_hint = QLabel("Транскрипция появится после AI-анализа выбранного видео.")
        self.transcript_hint.setObjectName("hint")
        row = FlowBox()
        row.addWidget(self.transcript_hint, 1)
        row.addWidget(self.copy_btn)
        layout = QVBoxLayout(tab)
        layout.addWidget(self.transcript_list, 1)
        layout.addWidget(row)
        return tab

    # Проект и файл

    def set_project(self, project_id: int) -> None:
        self.project_id = project_id
        self._candidates = []
        self._transcript = []
        self._reset_sub_language()
        self.results.clear()
        self.transcript_list.clear()
        self.media_combo.blockSignals(True)
        self.media_combo.clear()
        self._media_ids = []
        self._media_paths = []
        for row in self.ctx.db.list_media(project_id):
            if row.info.kind == "video" and row.info.has_audio:
                self.media_combo.addItem(f"{row.info.name} · {format_duration(row.info.duration)}")
                self._media_ids.append(row.id)
                self._media_paths.append(Path(row.info.path))
        self.media_combo.blockSignals(False)
        self.run_btn.setEnabled(bool(self._media_ids) and self.ctx.tools_ready)
        if not self._media_ids:
            self.status.setText("В проекте нет видео со звуком. Добавьте его в материалы слева.")
        else:
            self.status.setText("")
            self._on_media_changed(0)
        self._set_moment_controls(False)

    # Проекты ----------------------------------------------------------------

    def _fill_projects(self, select: int | None = None) -> None:
        projects = self.ctx.db.list_projects()
        if not projects:
            select = self.ctx.db.create_project("Новый ролик", _default_export_folder())
            projects = self.ctx.db.list_projects()
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        for project in projects:
            self.project_combo.addItem(project.name, project.id)
        index = self.project_combo.findData(select) if select is not None else 0
        self.project_combo.setCurrentIndex(max(0, index))
        self.project_combo.blockSignals(False)
        self._on_project_changed(self.project_combo.currentIndex())

    def _on_project_changed(self, index: int) -> None:
        project_id = self.project_combo.itemData(index) if index >= 0 else None
        if project_id is None:
            return
        self.project_page.set_project(int(project_id))
        self.set_project(int(project_id))

    def create_project(self) -> None:
        name, ok = QInputDialog.getText(self, "Новый проект", "Название проекта:", text="Новый ролик")
        name = name.strip()
        if not ok or not name:
            return
        project_id = self.ctx.db.create_project(name, _default_export_folder())
        self._fill_projects(select=project_id)

    def delete_project(self) -> None:
        project_id = self.project_combo.currentData()
        if project_id is None:
            return
        answer = QMessageBox.question(
            self,
            "Удалить проект",
            f"Удалить проект «{self.project_combo.currentText()}»?\n"
            "Исходные файлы и готовые ролики на диске останутся.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.ctx.db.delete_project(int(project_id))
            self._fill_projects()

    def _on_media_library_changed(self) -> None:
        if self.project_id is not None:
            self.set_project(self.project_id)

    def _current_media(self) -> Path | None:
        if self._media_index < 0 or self._media_index >= len(self._media_paths):
            return None
        return self._media_paths[self._media_index]

    def _on_media_changed(self, index: int) -> None:
        self._media_index = index
        self._load_saved_results()

    # Анализ

    def start_analysis(self) -> None:
        if self._worker is not None or self.project_id is None or not self._media_ids:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Нет ffmpeg", "Не найдены ffmpeg и ffprobe.")
            return
        media_path = self._current_media()
        if media_path is None:
            return
        target = float(self.target_spin.value())
        params = AnalysisParams(
            count=self.count_spin.value(),
            min_dur=max(5.0, round(target * 0.6, 1)),
            max_dur=min(120.0, round(target * 1.5, 1)),
            target_dur=target,
            language=self.language_combo.currentData(),
        )
        worker = TaskWorker(
            limited(self.ctx.governor, lambda report, cancel: analyze_media(media_path, analysis_root(), params,
                                                                           on_progress=report, cancel=cancel)),
            self,
        )
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_analysis_done)
        worker.failed.connect(self._on_analysis_failed)
        worker.cancelled.connect(lambda: self.status.setText("Анализ отменён"))
        worker.finished.connect(self._on_analysis_finished)
        self._worker = worker

        self.results.clear()
        self._candidates = []
        self._set_moment_controls(False)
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

    def _on_analysis_done(self, result: object) -> None:
        candidates, language = result  # type: ignore[misc]
        # Список берём из сохранённого файла, а не из результата в памяти: так вкладки
        # «Моменты» и «Транскрипция» всегда показывают одно и то же.
        self._load_saved_results()
        lang_note = f" · язык: {language}" if language else ""
        if self._candidates:
            self.status.setText(f"Найдено моментов: {len(self._candidates)}{lang_note}")
        else:
            self.status.setText("Подходящих моментов не найдено. Попробуйте другую длительность или видео с речью.")

    def _on_analysis_failed(self, message: str) -> None:
        self.status.setText("Ошибка анализа")
        QMessageBox.critical(self, "Ошибка AI-анализа", message)

    def _on_analysis_finished(self) -> None:
        self._worker = None
        self.progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self.run_btn.setEnabled(bool(self._media_ids) and self.ctx.tools_ready)

    # Список моментов

    def _ordered_indices(self) -> list[int]:
        indices = list(range(len(self._candidates)))
        if self.sort_combo.currentData() == "time":
            indices.sort(key=lambda i: self._candidates[i].start)
        else:
            indices.sort(key=lambda i: self._candidates[i].score, reverse=True)
        return indices

    def _refresh_moments(self) -> None:
        self.results.clear()
        for number, index in enumerate(self._ordered_indices(), start=1):
            cand = self._candidates[index]
            text = (
                f"#{number} · оценка {cand.score:.1f} · "
                f"{format_duration(cand.start)} → {format_duration(cand.end)} "
                f"({format_duration(cand.duration)})\n{cand.title}"
            )
            if cand.hook:
                text += f"\nХук: {cand.hook}"
            if cand.text:
                snippet = cand.text if len(cand.text) <= 160 else cand.text[:157].rstrip() + "…"
                text += f"\nТекст: {snippet}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, index)
            self.results.addItem(item)
        self._set_moment_controls(bool(self._candidates))
        self._update_selection_info()

    def _set_moment_controls(self, enabled: bool) -> None:
        self.moment_more.setEnabled(enabled)
        for widget in (self.preview_btn, self.sort_combo, self.aspect_combo, self.mode_combo):
            widget.setEnabled(enabled)
        # Кнопка создания зависит от выбора, а не только от наличия моментов.
        self._update_selection_info()

    def _selected_indices(self) -> list[int]:
        return [int(item.data(Qt.ItemDataRole.UserRole)) for item in self.results.selectedItems()]

    def _selected_candidates(self) -> list[Candidate]:
        return [self._candidates[i] for i in self._selected_indices()]

    def _update_selection_info(self) -> None:
        chosen = self._selected_candidates()
        busy = self._clip_worker is not None
        if not chosen:
            self.selection_info.setText("Выберите один или несколько моментов (Ctrl/Cmd + клик).")
            self.create_btn.setText("Создать отдельные ролики")
            self.create_btn.setEnabled(False)
        else:
            total = sum(c.duration for c in chosen)
            self.selection_info.setText(f"Выбрано: {len(chosen)} · общая длительность {format_duration(total)}")
            self.create_btn.setText(f"Создать отдельные ролики ({len(chosen)})")
            self.create_btn.setEnabled(not busy)
        self._update_subtitle_buttons()

    def _update_subtitle_buttons(self) -> None:
        single = len(self._selected_candidates()) == 1 and bool(self._candidates)
        self.subtitle_more.setEnabled(single)
        self.preview_sub_btn.setEnabled(single and self._preview_worker is None)
        # Правка слов относится к исходному языку, поэтому у перевода она выключена.
        self.edit_words_btn.setEnabled(single and not self._sub_lang)

    # Предпросмотр

    def preview_selected(self) -> None:
        chosen = self._selected_candidates()
        if not chosen:
            self.status.setText("Сначала выберите момент")
            return
        cand = chosen[0]
        self._play_range(cand.start, cand.end, f"Момент: {cand.title}")

    def _play_range(self, start: float, end: float, label: str) -> None:
        media_path = self._current_media()
        if media_path is None:
            return
        self._player.stop()
        self._play_end_ms = int(end * 1000)
        self._pending_seek_ms = int(start * 1000)
        self._player.setSource(QUrl.fromLocalFile(str(media_path)))
        self.preview_info.setText(f"{label} · {format_duration(start)} → {format_duration(end)}")
        self._player.play()

    def _stop_preview(self) -> None:
        self._player.stop()
        self._play_end_ms = None
        self._pending_seek_ms = None

    def _on_media_status(self, status) -> None:
        loaded = (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia)
        if self._pending_seek_ms is not None and status in loaded:
            self._player.setPosition(self._pending_seek_ms)
            self._pending_seek_ms = None

    def _on_position(self, position_ms: int) -> None:
        if self._play_end_ms is not None and position_ms >= self._play_end_ms:
            self._player.pause()
            self._play_end_ms = None

    # Транскрипция

    def _load_saved_results(self) -> None:
        """Единый источник данных: моменты и транскрипция читаются из одного сохранённого анализа."""
        self._candidates = []
        self._transcript = []
        self._reset_sub_language()
        self.results.clear()
        self.transcript_list.clear()
        self._set_moment_controls(False)
        media = self._current_media()
        if media is None:
            return
        saved = load_analysis(media, analysis_root())
        if saved is None:
            self.transcript_hint.setText("Транскрипция появится после AI-анализа этого видео.")
            return
        self._candidates = saved["candidates"]
        self._refresh_moments()
        self._transcript = list(saved["segments"])
        self._source_language = str(saved.get("language") or "")
        for seg in self._transcript:
            start, end = float(seg.get("start", 0.0)), float(seg.get("end", 0.0))
            text = str(seg.get("text", "")).strip()
            item = QListWidgetItem(f"{format_duration(start)} → {format_duration(end)}\n{text}")
            item.setData(Qt.ItemDataRole.UserRole, (start, end))
            self.transcript_list.addItem(item)
        self.transcript_hint.setText(
            f"Язык: {saved.get('language') or '?'} · фрагментов: {len(self._transcript)}. Двойной клик — предпросмотр."
        )
        if not saved["analyzed"]:
            self.status.setText(
                "Для этого видео моменты ещё не сохранены. Нажмите «Запустить AI-анализ»: "
                "речь возьмётся из кэша, Whisper заново не запустится."
            )

    def _preview_transcript_item(self, item: QListWidgetItem) -> None:
        start, end = item.data(Qt.ItemDataRole.UserRole)
        self._play_range(float(start), float(end), "Фрагмент транскрипции")

    def _copy_transcript(self) -> None:
        if not self._transcript:
            self.status.setText("Транскрипции пока нет")
            return
        lines = [
            f"[{format_duration(float(s.get('start', 0)))} → {format_duration(float(s.get('end', 0)))}] "
            f"{str(s.get('text', '')).strip()}"
            for s in self._transcript
        ]
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.status.setText("Транскрипция скопирована в буфер обмена")

    # Отдельные ролики

    def _output_folder(self) -> Path | None:
        if self.project_id is None:
            return None
        project = self.ctx.db.get_project(self.project_id)
        media = self._current_media()
        if project is None or media is None:
            return None
        base = Path(project.folder or ".")
        return base / f"{project.name} — клипы" / media.stem

    def create_separate_clips(self) -> None:
        if self._clip_worker is not None:
            return
        indices = sorted(self._selected_indices())
        if not indices:
            self.status.setText("Выберите моменты для создания роликов")
            return
        media = self._current_media()
        out_dir = self._output_folder()
        if media is None or out_dir is None:
            return
        # Файлы нумеруются в порядке времени в исходном видео: clip_01 — самый ранний момент.
        chosen = [self._candidates[i] for i in indices]
        chosen.sort(key=lambda c: c.start)
        edits = self._sub_edits()
        requests = [
            ClipRequest(c.start, c.end, c.title, c.score, c.text,
                        words=tuple(subs.words_for_moment(self._subtitle_segments(), c.start, c.end, edits)))
            for c in chosen
        ]
        aspect = self.aspect_combo.currentData()
        mode = self.mode_combo.currentData()
        style = self.subtitle_panel.style()
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            QMessageBox.warning(self, "Ролики", str(exc))
            return
        finisher = None
        if template is not None:
            # Клипы из движка уже готовы; рекламный слой добавляется вторым проходом тем же энкодером.
            encoder = self.ctx.encoder_for("h264")
            if encoder is None:
                QMessageBox.warning(self, "Ролики", "Нет работающего энкодера H.264 для наложения рекламы.")
                return
            finisher = make_finisher(template, self.ctx.ffmpeg, self.ctx.ffprobe or "ffprobe", encoder,
                                     self.ctx.thumbs_dir / "ad_text")

        try:
            ad_settings = self.ad_insert.settings()
            ad_settings.validate()
        except AdError as exc:
            QMessageBox.warning(self, "Ролики", str(exc))
            return
        if ad_settings.enabled:
            encoder = self.ctx.encoder_for("h264")
            if encoder is None:
                QMessageBox.warning(self, "Ролики", "Нет работающего энкодера H.264 для рекламы.")
                return
            ffprobe = self.ctx.ffprobe or "ffprobe"

            def job(report, cancel):
                return render_clips_with_ads(
                    media, requests, out_dir, aspect=aspect, mode=mode, subtitles=style, settings=ad_settings,
                    ffmpeg=self.ctx.ffmpeg, ffprobe=ffprobe, encoder=encoder, cancel=cancel,
                    on_progress=report, extra_finish=finisher,
                )
        else:
            def job(report, cancel):
                return render_separate_clips(
                    media, requests, out_dir, aspect=aspect, mode=mode,
                    subtitles=style, on_progress=report, cancel=cancel, resume=True, finish=finisher,
                )
        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.progress.connect(lambda fraction, text: (self.clip_progress.setValue(int(fraction * 100)),
                                                        self.status.setText(text)))
        worker.succeeded.connect(lambda files: self._on_clips_done(files, out_dir))
        worker.failed.connect(lambda msg: QMessageBox.critical(self, "Ошибка создания роликов", msg))
        worker.cancelled.connect(lambda: self.status.setText("Создание роликов отменено"))
        worker.finished.connect(self._on_clips_finished)
        self._clip_worker = worker
        self.clip_progress.setValue(0)
        self.clip_progress.setVisible(True)
        self.clip_cancel_btn.setVisible(True)
        self.create_btn.setEnabled(False)
        worker.start()

    def _cancel_clips(self) -> None:
        if self._clip_worker is not None:
            self._clip_worker.request_cancel()
            self.status.setText("Отмена создания роликов…")

    def _on_clips_done(self, files: object, out_dir: Path) -> None:
        paths = [str(f) for f in files]  # type: ignore[union-attr]
        count = len(paths)
        self.clips_ready.emit(paths)
        self.status.setText(f"Создано роликов: {count}. Папка: {out_dir}")
        QMessageBox.information(self, "Ролики готовы", f"Создано отдельных роликов: {count}\n\n{out_dir}")

    def _on_clips_finished(self) -> None:
        self._clip_worker = None
        self.clip_progress.setVisible(False)
        self.clip_cancel_btn.setVisible(False)
        self._set_moment_controls(bool(self._candidates))
        self._update_selection_info()

    # Субтитры

    def _word_edits(self) -> dict:
        media = self._current_media()
        if media is None:
            return {}
        return subs.load_word_edits(analysis_workdir(media, analysis_root()))

    def _single_candidate(self) -> Candidate | None:
        chosen = self._selected_candidates()
        if len(chosen) != 1:
            self.sub_status.setText("Выберите ровно один момент")
            return None
        return chosen[0]

    # Язык субтитров ---------------------------------------------------------

    def _subtitle_segments(self) -> list[dict]:
        """Сегменты для субтитров: переведённые, если выбран язык, иначе исходные."""
        return self._sub_segments if self._sub_lang and self._sub_segments else self._transcript

    def _sub_edits(self) -> dict:
        return {} if self._sub_lang else self._word_edits()

    def _reset_sub_language(self) -> None:
        self._sub_lang = ""
        self._sub_segments = []
        self._translated = {}
        self.sub_lang_combo.blockSignals(True)
        self.sub_lang_combo.setCurrentIndex(0)
        self.sub_lang_combo.blockSignals(False)

    def _on_sub_language(self, _index: int) -> None:
        code = str(self.sub_lang_combo.currentData() or "")
        if code == self._sub_lang:
            return
        if not code:
            self._sub_lang = ""
            self._sub_segments = []
            self.sub_status.setText("Субтитры на языке видео")
            self._update_subtitle_buttons()
            return
        if not self._transcript:
            self._revert_sub_language("Сначала выполните AI-анализ этого видео.")
            return
        if code in self._translated:
            self._apply_translation(code, self._translated[code])
            return
        source = self._source_language or "ru"
        segments = list(self._transcript)

        def job(_report, _cancel):
            translator = ArgosTranslator()
            if not translator.has_pair(source, code):
                translator.install_pair(source, code)  # первый раз нужен интернет
            return translate_segments(segments, translator, source, code)

        worker = TaskWorker(job, self)
        worker.succeeded.connect(lambda result: self._on_translated(code, result))
        worker.failed.connect(lambda msg: self._revert_sub_language(msg))
        worker.finished.connect(lambda: setattr(self, "_translate_worker", None))
        self._translate_worker = worker
        self.sub_lang_combo.setEnabled(False)
        self.sub_status.setText("Переводим субтитры… это может занять несколько минут")
        worker.start()

    def _on_translated(self, code: str, segments: object) -> None:
        self.sub_lang_combo.setEnabled(True)
        self._translated[code] = list(segments)  # type: ignore[arg-type]
        self._apply_translation(code, self._translated[code])

    def _apply_translation(self, code: str, segments: list[dict]) -> None:
        self._sub_lang = code
        self._sub_segments = segments
        self.sub_lang_combo.setEnabled(True)
        self.sub_status.setText("Субтитры переведены. Ролики получат текст на выбранном языке.")
        self._update_subtitle_buttons()

    def _revert_sub_language(self, message: str) -> None:
        self.sub_lang_combo.setEnabled(True)
        self.sub_lang_combo.blockSignals(True)
        self.sub_lang_combo.setCurrentIndex(0)
        self.sub_lang_combo.blockSignals(False)
        self._sub_lang = ""
        self._sub_segments = []
        self.sub_status.setText("Перевод не выполнен")
        self._update_subtitle_buttons()
        QMessageBox.warning(self, "Перевод субтитров", message)

    def _moment_request(self, cand: Candidate) -> ClipRequest:
        words = subs.words_for_moment(self._subtitle_segments(), cand.start, cand.end, self._sub_edits())
        return ClipRequest(cand.start, cand.end, cand.title, cand.score, cand.text, words=tuple(words))

    def preview_subtitles(self) -> None:
        """Рендер первых секунд момента с текущим оформлением, затем воспроизведение файла."""
        if self._preview_worker is not None:
            return
        media = self._current_media()
        cand = self._single_candidate()
        if media is None or cand is None:
            return
        style = self.subtitle_panel.style()
        if not style.enabled:
            self.sub_status.setText("Субтитры выключены: включите их, чтобы увидеть оформление")
            return
        request = self._moment_request(cand)
        if not request.words:
            self.sub_status.setText("В этом фрагменте нет речи: субтитров для предпросмотра нет")
            return
        aspect = self.aspect_combo.currentData()
        mode = self.mode_combo.currentData()
        out = analysis_root() / "previews" / f"preview_{cand.start:.2f}_{cand.end:.2f}_{style.preset}.mp4"

        worker = TaskWorker(
            lambda report, cancel: render_subtitle_preview(
                media, request, out, aspect=aspect, mode=mode, subtitles=style,
                on_progress=report, cancel=cancel,
            ),
            self,
        )
        worker.progress.connect(lambda fraction, text: self.sub_status.setText(f"{text} · {int(fraction * 100)}%"))
        worker.succeeded.connect(lambda path: self._on_subtitle_preview_done(path, cand))
        worker.failed.connect(lambda msg: QMessageBox.critical(self, "Предпросмотр субтитров", msg))
        worker.cancelled.connect(lambda: self.sub_status.setText("Предпросмотр отменён"))
        worker.finished.connect(self._on_subtitle_preview_finished)
        self._preview_worker = worker
        self.preview_sub_btn.setEnabled(False)
        self.sub_status.setText("Готовлю предпросмотр…")
        worker.start()

    def _on_subtitle_preview_done(self, path: object, cand: Candidate) -> None:
        self.sub_status.setText("Предпросмотр готов")
        self._play_file(Path(str(path)), f"Субтитры: {cand.title}")

    def _on_subtitle_preview_finished(self) -> None:
        self._preview_worker = None
        self._update_subtitle_buttons()

    def _play_file(self, path: Path, label: str) -> None:
        self._player.stop()
        self._play_end_ms = None
        self._pending_seek_ms = None
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self.preview_info.setText(label)
        self._player.play()

    def edit_words(self) -> None:
        media = self._current_media()
        cand = self._single_candidate()
        if media is None or cand is None:
            return
        edits = self._word_edits()
        current = subs.words_for_moment(self._transcript, cand.start, cand.end, edits)
        if not current:
            self.sub_status.setText("В этом фрагменте нет распознанных слов для правки")
            return
        dialog = WordEditorDialog(current, cand.start, cand.end, self)
        if not dialog.exec():  # 1 — сохранено, 0 — отмена
            return
        workdir = analysis_workdir(media, analysis_root())
        try:
            if dialog.reset_requested:
                updated = subs.reset_moment_words(edits, cand.start, cand.end)
                message = "Слова возвращены из транскрипта"
            else:
                updated = subs.set_moment_words(edits, cand.start, cand.end, dialog.result_words or [])
                message = "Правки слов сохранены"
        except ValueError as exc:
            QMessageBox.warning(self, "Правки не сохранены", str(exc))
            return
        subs.save_word_edits(workdir, updated)
        self.sub_status.setText(message)

    # Завершение

    def shutdown(self) -> None:
        """Останавливает фоновые задачи перед закрытием окна."""
        self._player.stop()
        for worker in (self._worker, self._clip_worker, self._preview_worker):
            if worker is not None:
                worker.request_cancel()
                worker.wait(15000)
