"""AI-сплит-экран: два источника по ссылке или файлу, автоматический подбор роликов.

Слева — предпросмотр выбранного ролика и список вариантов; справа — источники и настройки.
Анализ и сборка идут в фоне. В библиотеку ролики добавляются в окне, а не в фоновом потоке,
потому что база открыта только для потока интерфейса.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.app_platform.paths import cache_dir
from ai_video_editor.core import ai_split
from ai_video_editor.core.ad_templates import AdTemplateError
from ai_video_editor.core.analysis import AnalysisCancelled, AnalysisParams, analyze_media, load_transcript
from ai_video_editor.core.export import CODECS, FPS_OPTIONS, SHORT_SIDES
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.core.process import Cancelled
from ai_video_editor.core.resources import limited
from ai_video_editor.core.split_screen import SplitError, render_preview
from ai_video_editor.core.subtitles import SubtitleStyle
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

RATIO_TITLES = {"50/50": "50 / 50", "45/55": "45 / 55", "40/60": "40 / 60"}
CODEC_TITLES = {"h264": "H.264", "h265": "H.265"}


def _default_folder() -> Path:
    movies = Path.home() / "Movies"
    return movies if movies.is_dir() else Path.home()


class AiSplitPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._main: Path | None = None
        self._secondary: Path | None = None
        self._main_duration = 0.0
        self._secondary_duration = 0.0
        self._candidates: list = []
        self._profile = None
        self._pairs: list = []
        self._segments: list = []
        self._worker: TaskWorker | None = None
        self._download_worker: TaskWorker | None = None

        title = QLabel("AI-сплит-экран")
        title.setObjectName("title")
        hint = QLabel("Основное видео (интервью, стрим, разговор) задаёт содержание. Дополнительное "
                      "(игра, паркур) нижним рядом подбирается по своей динамике. Таймкоды двух видео "
                      "не связаны: длина ролика — длина основного фрагмента.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        # Предпросмотр и варианты
        self.preview = QLabel("Предпросмотр появится после анализа")
        self.preview.setObjectName("hint")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(200, 300)
        self.preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.variants = QListWidget()
        self.variants.currentRowChanged.connect(lambda _row: self._show_preview())
        self.replace_btn = QPushButton("Заменить основной фрагмент")
        self.replace_btn.setObjectName("primary")
        self.replace_btn.clicked.connect(self._replace)
        self.preview_more = more_button([("Обновить предпросмотр", self._show_preview)])
        self.preview_btn = self.preview_more.action_map["Обновить предпросмотр"]
        left = QVBoxLayout()
        left.addWidget(QLabel("Предпросмотр варианта (верх — основное, низ — дополнительное)"))
        left.addWidget(self.preview, 1)
        left.addWidget(QLabel("Найденные варианты (отметьте нужные для создания)"))
        left.addWidget(self.variants, 1)
        row = FlowBox()
        row.addWidget(self.replace_btn)
        row.addWidget(self.preview_more)
        left.addWidget(row)

        # Источники
        self.main_edit = QLineEdit()
        self.main_edit.setReadOnly(True)
        self.main_edit.setPlaceholderText("Основное видео: файл или ссылка")
        self.main_url = QLineEdit()
        self.main_url.setPlaceholderText("Ссылка YouTube или Twitch")
        self.main_add = more_button([
            ("Файл на диске…", lambda: self._pick("main")),
            ("Скачать по ссылке", lambda: self._download("main")),
        ], text="Добавить ▾")
        self.main_btn = self.main_add.action_map["Файл на диске…"]
        self.main_get = self.main_add.action_map["Скачать по ссылке"]
        self.sec_edit = QLineEdit()
        self.sec_edit.setReadOnly(True)
        self.sec_edit.setPlaceholderText("Дополнительное видео: файл или ссылка")
        self.sec_url = QLineEdit()
        self.sec_url.setPlaceholderText("Ссылка YouTube или Twitch")
        self.sec_add = more_button([
            ("Файл на диске…", lambda: self._pick("secondary")),
            ("Скачать по ссылке", lambda: self._download("secondary")),
        ], text="Добавить ▾")
        self.sec_btn = self.sec_add.action_map["Файл на диске…"]
        self.sec_get = self.sec_add.action_map["Скачать по ссылке"]
        sources = QGroupBox("Источники")
        grid = QVBoxLayout(sources)
        for label, edit, button, url in (
            ("Основное", self.main_edit, self.main_add, self.main_url),
            ("Дополнительное", self.sec_edit, self.sec_add, self.sec_url),
        ):
            grid.addWidget(QLabel(label))
            line = QHBoxLayout()
            line.addWidget(edit, 1)
            line.addWidget(button)
            grid.addLayout(line)
            grid.addWidget(url)

        # Настройки
        self.count = QSpinBox()
        self.count.setRange(1, 20)
        self.count.setValue(5)
        self.min_dur = QDoubleSpinBox()
        self.min_dur.setRange(5.0, 120.0)
        self.min_dur.setValue(15.0)
        self.min_dur.setSuffix(" с")
        self.max_dur = QDoubleSpinBox()
        self.max_dur.setRange(10.0, 180.0)
        self.max_dur.setValue(60.0)
        self.max_dur.setSuffix(" с")
        self.ratio = QComboBox()
        for key, title_text in RATIO_TITLES.items():
            self.ratio.addItem(f"Основное {title_text.split(' / ')[0]} % сверху", key)
        self.ratio.setCurrentIndex(0)
        self.short_side = QComboBox()
        for value in SHORT_SIDES:
            self.short_side.addItem(f"{value}p", value)
        self.short_side.setCurrentIndex(max(0, self.short_side.findData(1080)))
        self.fps = QComboBox()
        for value in FPS_OPTIONS:
            self.fps.addItem(str(value), value)
        self.fps.setCurrentIndex(max(0, self.fps.findData(30)))
        self.codec = QComboBox()
        for value in CODECS:
            self.codec.addItem(CODEC_TITLES.get(value, value), value)
        self.subtitles = QCheckBox("Субтитры по основному видео")
        self.subtitles.setChecked(True)
        self.ad = AdChoice(self._ad_store())
        self.folder_edit = QLineEdit(str(_default_folder()))
        self.folder_btn = QPushButton("Папка…")
        self.folder_btn.clicked.connect(self._pick_folder)
        settings = QGroupBox("Настройки")
        form = QVBoxLayout(settings)
        for label, widget in (("Роликов:", self.count), ("Мин. длительность:", self.min_dur),
                              ("Макс. длительность:", self.max_dur), ("Расположение:", self.ratio),
                              ("Разрешение:", self.short_side), ("Кадров в секунду:", self.fps),
                              ("Кодек:", self.codec)):
            line = QHBoxLayout()
            line.addWidget(QLabel(label))
            line.addWidget(widget, 1)
            form.addLayout(line)
        form.addWidget(self.subtitles)
        form.addWidget(self.ad)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(self.folder_btn)
        form.addWidget(QLabel("Папка для роликов:"))
        form.addLayout(folder_row)

        self.analyze_btn = QPushButton("Найти варианты")
        self.analyze_btn.setObjectName("primary")
        self.analyze_btn.clicked.connect(self._analyze)
        self.create_btn = QPushButton("Создать отмеченные ролики")
        self.create_btn.setObjectName("primary")
        self.create_btn.clicked.connect(self._create)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setObjectName("danger")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        actions = FlowBox()
        actions.addWidget(self.analyze_btn)
        actions.addWidget(self.create_btn)
        actions.addWidget(self.cancel_btn)

        right = QVBoxLayout()
        right.addWidget(sources)
        right.addWidget(settings, 1)
        right.addWidget(actions)
        right.addWidget(self.progress)
        right.addWidget(self.status)

        body = QHBoxLayout()
        body.addLayout(left, 3)
        body.addLayout(right, 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(body, 1)

    # --- вспомогательное

    def _ad_store(self):
        from ai_video_editor.core.ad_templates import AdTemplateStore
        return AdTemplateStore(self.ctx.db)

    def _busy(self) -> bool:
        return self._worker is not None

    def _set_busy(self, busy: bool) -> None:
        self.analyze_btn.setEnabled(not busy)
        self.create_btn.setEnabled(not busy)
        self.cancel_btn.setVisible(busy)
        self.progress.setVisible(busy)
        if not busy:
            self.progress.setValue(0)

    def _duration_of(self, path: Path) -> float:
        try:
            return float(probe(path, self.ctx.ffprobe or "ffprobe").duration)
        except MediaError as exc:
            raise SplitError(f"Не удалось прочитать файл {path.name}: {exc}") from exc

    def _pick(self, which: str) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите видео", "",
                                              "Видео (*.mp4 *.mov *.m4v *.mkv *.webm)")
        if path:
            self._set_source(which, Path(path))

    def _set_source(self, which: str, path: Path) -> None:
        if which == "main":
            self._main = path
            self.main_edit.setText(str(path))
        else:
            self._secondary = path
            self.sec_edit.setText(str(path))
        # Старые варианты относятся к прежним источникам: сбрасываем.
        self._pairs, self._candidates, self._profile = [], [], None
        self.variants.clear()
        self.preview.setText("Предпросмотр появится после анализа")
        self.preview.setPixmap(QPixmap())

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Папка для роликов", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    # --- скачивание по ссылке

    def _download(self, which: str) -> None:
        url = (self.main_url if which == "main" else self.sec_url).text().strip()
        if not url.startswith(("http://", "https://")):
            QMessageBox.information(self, "Ссылка", "Вставьте ссылку, которая начинается с https://")
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Нет ffmpeg", "Не найдены ffmpeg и ffprobe. Скачивание невозможно.")
            return
        if self._download_worker is not None:
            return
        from ai_video_editor.engine import downloader  # импорт здесь: движку нужна настроенная среда

        dest = cache_dir() / "downloads"

        def job(report, _cancel):
            return downloader.download(url, dest, progress=report)

        worker = TaskWorker(job, self)
        worker.progress.connect(lambda f, t: self.status.setText(f"Скачивание: {t or ''} {round(f * 100)} %"))
        worker.succeeded.connect(lambda info: self._on_downloaded(which, info))
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Ссылка", f"Не скачалось: {msg}"))
        worker.finished.connect(lambda: setattr(self, "_download_worker", None))
        self._download_worker = worker
        self.status.setText("Скачивание…")
        worker.start()

    def _on_downloaded(self, which: str, info) -> None:
        path = info.get("path") if isinstance(info, dict) else None
        if not path:
            QMessageBox.warning(self, "Ссылка", "Загрузчик не вернул файл.")
            return
        self._set_source(which, Path(str(path)))
        self.status.setText(f"Скачано: {Path(str(path)).name}")

    # --- анализ

    def _analyze(self) -> None:
        if self._busy():
            return
        if self._main is None or self._secondary is None:
            QMessageBox.information(self, "Источники", "Укажите оба видео: файлом или ссылкой.")
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Нет ffmpeg", "Не найдены ffmpeg и ffprobe.")
            return
        try:
            self._main_duration = self._duration_of(self._main)
            self._secondary_duration = self._duration_of(self._secondary)
            params = AnalysisParams(count=max(10, self.count.value() * 3),
                                    min_dur=self.min_dur.value(), max_dur=self.max_dur.value(),
                                    target_dur=min(max((self.min_dur.value() + self.max_dur.value()) / 2,
                                                       self.min_dur.value()), self.max_dur.value()))
            params.validate()
        except (SplitError, ValueError) as exc:
            QMessageBox.warning(self, "Анализ", str(exc))
            return
        main, secondary = self._main, self._secondary
        count = self.count.value()
        ffmpeg = self.ctx.ffmpeg
        cache_root = cache_dir() / "analysis"
        same = main.resolve() == secondary.resolve()

        def job(report, cancel):
            try:
                report(0.02, "Анализ основного видео")
                candidates, _language = analyze_media(
                    main, cache_root, params,
                    on_progress=lambda f, t: report(0.02 + 0.7 * f, t), cancel=cancel)
            except AnalysisCancelled as exc:
                raise Cancelled() from exc
            try:
                report(0.75, "Анализ дополнительного видео")
                profile = ai_split.motion_profile(secondary, ffmpeg, self._secondary_duration, cancel=cancel)
            except ai_split.AiSplitError as exc:
                raise Cancelled() from exc
            pairs = ai_split.plan_pairs(candidates, profile, secondary_duration=self._secondary_duration,
                                        count=count, same_file=same)
            transcript = load_transcript(main, cache_root)
            segments = transcript.get("segments", []) if transcript else []
            return {"candidates": candidates, "profile": profile, "pairs": pairs, "segments": segments}

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.progress.connect(lambda f, t: (self.progress.setValue(int(f * 100)), self.status.setText(t)))
        worker.succeeded.connect(self._on_analyzed)
        worker.failed.connect(lambda msg: self.status.setText(f"Анализ не завершён: {msg}"))
        worker.cancelled.connect(lambda: self.status.setText("Анализ отменён"))
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        self._set_busy(True)
        self.status.setText("Анализ запущен. Это может занять несколько минут на длинном видео.")
        worker.start()

    def _on_analyzed(self, result) -> None:
        self._candidates = result["candidates"]
        self._profile = result["profile"]
        self._pairs = result["pairs"]
        self._segments = result["segments"]
        self._refresh_variants()
        if not self._pairs:
            self.status.setText("Подходящих фрагментов не нашлось. Попробуйте другие длительности.")
        else:
            self.status.setText(f"Найдено вариантов: {len(self._pairs)}. Отметьте нужные и создайте ролики.")

    def _refresh_variants(self) -> None:
        self.variants.clear()
        for pair in self._pairs:
            item = QListWidgetItem(ai_split.describe_pair(pair))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.variants.addItem(item)
        if self._pairs:
            self.variants.setCurrentRow(0)

    def _on_worker_finished(self) -> None:
        self._worker = None
        self._set_busy(False)

    def _cancel(self) -> None:
        if self._worker is not None:
            self._worker.request_cancel()
            self.status.setText("Отменяем…")

    # --- предпросмотр и замена

    def _settings(self):
        return ai_split.settings_for_vertical(short_side=int(self.short_side.currentData()),
                                              fps=int(self.fps.currentData()),
                                              codec=str(self.codec.currentData()))

    def _show_preview(self) -> None:
        row = self.variants.currentRow()
        if not (0 <= row < len(self._pairs)) or self._main is None or self._secondary is None:
            return
        pair = self._pairs[row]
        if not self.ctx.tools_ready:
            self.preview.setText("Не найден ffmpeg — предпросмотр недоступен.")
            return
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            self.status.setText(str(exc))
            template = None
        sources = ai_split.compose_pair_inputs(pair, self._main, self._secondary,
                                               main_has_audio=True, secondary_has_audio=True)
        out = self.ctx.thumbs_dir / "ai_split_preview.png"
        text_dir = self.ctx.thumbs_dir / "ad_text"
        try:
            png = render_preview(sources, ai_split.LAYOUT, self._settings(), out, self.ctx.ffmpeg,
                                 at=min(1.0, pair.duration / 2), ratio=ai_split.ratio_for(self.ratio.currentData()),
                                 duration_mode="custom", custom_duration=pair.duration, audio_index=0,
                                 overlay=template, text_dir=text_dir)
        except (SplitError, OSError) as exc:
            self.status.setText(f"Предпросмотр не построен: {exc}")
            return
        pixmap = QPixmap(str(png))
        if pixmap.isNull():
            self.status.setText("Кадр не удалось загрузить.")
            return
        self.preview.setPixmap(pixmap.scaledToHeight(520, Qt.TransformationMode.SmoothTransformation))

    def _replace(self) -> None:
        row = self.variants.currentRow()
        if not (0 <= row < len(self._pairs)) or self._profile is None:
            return
        same = self._main is not None and self._secondary is not None and \
            self._main.resolve() == self._secondary.resolve()
        try:
            self._pairs = ai_split.replace_pair(self._pairs, row, self._candidates, self._profile,
                                                secondary_duration=self._secondary_duration, same_file=same)
        except ai_split.AiSplitError as exc:
            self.status.setText(str(exc))
            return
        self._refresh_variants()
        self.variants.setCurrentRow(row)
        self.status.setText("Фрагмент заменён. Проверьте предпросмотр.")

    # --- сборка

    def _create(self) -> None:
        if self._busy():
            return
        if not self._pairs or self._main is None or self._secondary is None:
            QMessageBox.information(self, "Ролики", "Сначала найдите варианты.")
            return
        chosen = [i for i in range(self.variants.count())
                  if self.variants.item(i).checkState() == Qt.CheckState.Checked]
        if not chosen:
            QMessageBox.information(self, "Ролики", "Отметьте хотя бы один вариант.")
            return
        folder = Path(self.folder_edit.text().strip() or ".")
        if not folder.is_dir():
            QMessageBox.warning(self, "Ролики", f"Папка не существует:\n{folder}")
            return
        encoder = self.ctx.encoder_for(str(self.codec.currentData()))
        if encoder is None:
            QMessageBox.warning(self, "Ролики", "Нет работающего энкодера для выбранного кодека.")
            return
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            QMessageBox.warning(self, "Ролики", str(exc))
            return
        use_subs = self.subtitles.isChecked()
        if use_subs and not self._segments:
            self.status.setText("Субтитры пропущены: нет транскрипта основного видео. Ролики создаются без них.")
        style = SubtitleStyle()
        pairs = [(n, self._pairs[i]) for n, i in enumerate(chosen, start=1)]
        main, secondary = self._main, self._secondary
        ratio = ai_split.ratio_for(str(self.ratio.currentData()))
        settings = self._settings()
        ffmpeg, ffprobe = self.ctx.ffmpeg, self.ctx.ffprobe or "ffprobe"
        segments = self._segments if use_subs else []
        text_dir = self.ctx.thumbs_dir / "ad_text"
        main_has_audio = self._has_audio(main)
        sec_has_audio = self._has_audio(secondary)
        stem = main.stem

        def job(report, cancel):
            done, errors = [], []
            total = len(pairs)
            for k, (number, pair) in enumerate(pairs):
                if cancel.is_set():
                    raise Cancelled()
                out = folder / f"{stem}_ai_{number:02d}.mp4"
                words = ai_split.words_in_range(segments, pair.main.start, pair.main.end) if segments else []
                try:
                    ai_split.render_pair(
                        pair, main, secondary, out, ratio=ratio, settings=settings, encoder=encoder,
                        ffmpeg=ffmpeg, main_has_audio=main_has_audio, secondary_has_audio=sec_has_audio,
                        subtitles=style if words else None, words=words, ad_template=template,
                        ffprobe=ffprobe, text_dir=text_dir,
                        on_progress=lambda f, k=k: report((k + f) / total, f"Ролик {k + 1} из {total}"),
                        cancel=cancel)
                    done.append(str(out))
                except Cancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 — один сбой не должен терять остальные ролики
                    errors.append(f"Ролик {number}: {exc}")
            return {"done": done, "errors": errors}

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.progress.connect(lambda f, t: (self.progress.setValue(int(f * 100)), self.status.setText(t)))
        worker.succeeded.connect(self._on_created)
        worker.failed.connect(lambda msg: self.status.setText(f"Сборка не завершена: {msg}"))
        worker.cancelled.connect(lambda: self.status.setText("Сборка отменена"))
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        self._set_busy(True)
        self.status.setText(f"Создаём роликов: {len(pairs)}")
        worker.start()

    def _has_audio(self, path: Path) -> bool:
        try:
            return bool(probe(path, self.ctx.ffprobe or "ffprobe").has_audio)
        except MediaError:
            return False

    def _on_created(self, result) -> None:
        added = 0
        for path in result.get("done", []):
            file = Path(path)
            try:
                info = probe(file, self.ctx.ffprobe or "ffprobe")
                self.ctx.db.add_library_item(info, "clip", None, file.stat().st_size)
                added += 1
            except (MediaError, OSError):
                pass
        message = f"Готово роликов: {len(result.get('done', []))}, добавлено в библиотеку: {added}."
        errors = result.get("errors", [])
        if errors:
            message += " Ошибки: " + "; ".join(errors)
        self.status.setText(message)

    def refresh_sources(self) -> None:
        """Совместимость с главным окном: источники задаются здесь же, обновлять нечего."""

    def shutdown(self) -> None:
        for worker in (self._worker, self._download_worker):
            if worker is not None:
                worker.request_cancel()
                worker.wait(15000)
