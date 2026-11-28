"""Публикация: подключение YouTube и TikTok, отправка ролика, история с повтором ошибок."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.app_platform.paths import data_dir
from ai_video_editor.core.publish import (
    PRIVACY_TIKTOK,
    PRIVACY_YOUTUBE,
    AppCredentials,
    PublishError,
    TokenSet,
    load_app_credentials,
    login,
    youtube_platform,
    tiktok_platform,
)
from ai_video_editor.core.publish_jobs import run_publish
from ai_video_editor.core.resources import limited
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

PLATFORMS = {"youtube": "YouTube Shorts", "tiktok": "TikTok"}
STATUS_TITLES = {
    "queued": "в очереди",
    "processing": "обработка на стороне платформы",
    "published": "опубликовано",
    "failed": "ошибка",
}
OAUTH_FILE_HINT = "Ключи приложений: см. docs/OAUTH_SETUP.md. Файл oauth.json в папке данных Rils."


def oauth_file() -> Path:
    override = os.environ.get("RILS_OAUTH_FILE")
    return Path(override) if override else data_dir() / "oauth.json"


class PublishPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._queue: list[dict] = []
        self._worker: TaskWorker | None = None
        self._login_worker: TaskWorker | None = None
        self._current: dict | None = None

        # Аккаунты
        self.account_labels: dict[str, QLabel] = {}
        self.account_buttons: dict[str, QPushButton] = {}
        accounts = QGroupBox("Аккаунты")
        acc_layout = QVBoxLayout(accounts)
        for name, title in PLATFORMS.items():
            row = QHBoxLayout()
            label = QLabel(title)
            label.setMinimumWidth(160)
            state = QLabel("")
            state.setObjectName("hint")
            connect = QPushButton("Подключить")
            connect.clicked.connect(lambda _c=False, n=name: self.login_platform(n))
            disconnect = QPushButton("Отключить")
            disconnect.setObjectName("danger")
            disconnect.clicked.connect(lambda _c=False, n=name: self.logout_platform(n))
            row.addWidget(label)
            row.addWidget(state, 1)
            row.addWidget(connect)
            row.addWidget(disconnect)
            acc_layout.addLayout(row)
            self.account_labels[name] = state
            self.account_buttons[name] = connect
            self.account_buttons[name + "_out"] = disconnect
        self.creds_label = QLabel("")
        self.creds_label.setObjectName("hint")
        self.creds_label.setWordWrap(True)
        acc_layout.addWidget(self.creds_label)

        # Публикация
        self.clip_combo = QComboBox()
        self.refresh_btn = QPushButton("Обновить список роликов")
        self.refresh_btn.clicked.connect(self.refresh_clips)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Название ролика")
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Описание (для YouTube добавится #Shorts)")
        self.description.setFixedHeight(80)
        self.yt_check = QCheckBox("YouTube Shorts")
        self.tt_check = QCheckBox("TikTok")
        self.yt_privacy = QComboBox()
        for key in PRIVACY_YOUTUBE:
            self.yt_privacy.addItem({"public": "Публичное", "unlisted": "По ссылке", "private": "Личное"}[key], key)
        self.yt_privacy.setCurrentIndex(self.yt_privacy.findData("private"))
        self.tt_privacy = QComboBox()
        titles = {"SELF_ONLY": "Только я", "PUBLIC_TO_EVERYONE": "Всем", "MUTUAL_FOLLOW_FRIENDS": "Взаимные подписчики",
                  "FOLLOWER_OF_CREATOR": "Подписчики"}
        for key in PRIVACY_TIKTOK:
            self.tt_privacy.addItem(titles[key], key)
        self.tt_privacy.setCurrentIndex(self.tt_privacy.findData("SELF_ONLY"))
        self.tt_hint = QLabel("Неаудированное приложение TikTok публикует только с видимостью «Только я». Публичная публикация требует аудита TikTok.")
        self.tt_hint.setObjectName("hint")
        self.tt_hint.setWordWrap(True)
        self.publish_btn = QPushButton("Опубликовать")
        self.publish_btn.setObjectName("primary")
        self.publish_btn.clicked.connect(self.publish)
        self.publish_status = QLabel("")
        self.publish_status.setObjectName("hint")
        self.publish_status.setWordWrap(True)

        form_box = QGroupBox("Публикация ролика")
        form = QFormLayout(form_box)
        clip_row = QHBoxLayout()
        clip_row.addWidget(self.clip_combo, 1)
        clip_row.addWidget(self.refresh_btn)
        form.addRow("Ролик:", clip_row)
        form.addRow("Название:", self.title_edit)
        form.addRow("Описание:", self.description)
        targets = QHBoxLayout()
        targets.addWidget(self.yt_check)
        targets.addWidget(self.yt_privacy)
        targets.addWidget(self.tt_check)
        targets.addWidget(self.tt_privacy)
        targets.addStretch(1)
        form.addRow("Куда:", targets)
        form.addRow(self.tt_hint)
        form.addRow(self.publish_btn)
        form.addRow(self.publish_status)

        # История
        self.history = QTableWidget(0, 5)
        self.history.setHorizontalHeaderLabels(["Дата", "Платформа", "Название", "Статус", "Результат"])
        self.history.verticalHeader().setVisible(False)
        self.history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.retry_btn = QPushButton("Повторить выбранное")
        self.retry_btn.clicked.connect(self.retry_selected)
        self.open_btn = QPushButton("Открыть в браузере")
        self.open_btn.clicked.connect(self.open_selected)
        self.refresh_history_btn = QPushButton("Обновить историю")
        self.refresh_history_btn.clicked.connect(self.refresh_history)
        hist_buttons = QHBoxLayout()
        hist_buttons.addWidget(self.retry_btn)
        hist_buttons.addWidget(self.open_btn)
        hist_buttons.addWidget(self.refresh_history_btn)
        hist_buttons.addStretch(1)
        history_box = QGroupBox("История публикаций")
        hist_layout = QVBoxLayout(history_box)
        hist_layout.addWidget(self.history, 1)
        hist_layout.addLayout(hist_buttons)

        title = QLabel("Публикация")
        title.setObjectName("title")
        hint = QLabel("Ролики отправляются в YouTube Shorts и TikTok через официальные API. Токены хранятся в базе приложения на этом компьютере.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(accounts)
        layout.addWidget(form_box)
        layout.addWidget(history_box, 1)

        self.refresh_clips()
        self.refresh_accounts()
        self.refresh_history()

    # Аккаунты

    def credentials(self, platform: str) -> AppCredentials | None:
        return load_app_credentials(oauth_file()).get(platform)

    def tokens(self, platform: str) -> TokenSet | None:
        stored = self.ctx.db.get_setting(f"oauth_{platform}")
        return TokenSet.from_dict(stored) if stored else None

    def refresh_accounts(self) -> None:
        creds = load_app_credentials(oauth_file())
        for name in PLATFORMS:
            tokens = self.tokens(name)
            if tokens and tokens.access_token:
                state = "подключено" + (f" · {tokens.open_id}" if tokens.open_id else "")
            else:
                state = "не подключено"
            self.account_labels[name].setText(state)
            self.account_buttons[name].setEnabled(name in creds and self._login_worker is None)
            self.account_buttons[name + "_out"].setEnabled(bool(tokens and tokens.access_token))
        missing = [PLATFORMS[n] for n in PLATFORMS if n not in creds]
        self.creds_label.setText(
            f"Ключи приложений не найдены для: {', '.join(missing)}. {OAUTH_FILE_HINT}" if missing
            else f"Ключи приложений найдены: {oauth_file()}"
        )

    def login_platform(self, name: str) -> None:
        creds = self.credentials(name)
        if creds is None:
            QMessageBox.information(self, "Подключение", f"Ключи для {PLATFORMS[name]} не заданы.\n\n{OAUTH_FILE_HINT}")
            return
        platform = youtube_platform() if name == "youtube" else tiktok_platform()

        def job(_report, _cancel):
            return login(platform, creds, lambda url: QDesktopServices.openUrl(QUrl(url)), timeout=180)

        worker = TaskWorker(job, self)
        worker.succeeded.connect(lambda tokens: self._on_logged_in(name, tokens))
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Подключение", msg))
        worker.finished.connect(self._on_login_finished)
        self._login_worker = worker
        self.publish_status.setText(f"Откройте браузер и разрешите доступ для {PLATFORMS[name]}…")
        self.refresh_accounts()
        worker.start()

    def _on_logged_in(self, name: str, tokens: object) -> None:
        self.ctx.db.set_setting(f"oauth_{name}", tokens.to_dict())  # type: ignore[attr-defined]
        self.publish_status.setText(f"{PLATFORMS[name]} подключён")

    def _on_login_finished(self) -> None:
        self._login_worker = None
        self.refresh_accounts()

    def logout_platform(self, name: str) -> None:
        answer = QMessageBox.question(self, "Отключение", f"Отключить {PLATFORMS[name]} на этом компьютере?")
        if answer == QMessageBox.StandardButton.Yes:
            self.ctx.db.set_setting(f"oauth_{name}", {})
            self.refresh_accounts()

    # Ролики

    def refresh_clips(self) -> None:
        current = self.clip_combo.currentData()
        self.clip_combo.clear()
        for item in self.ctx.db.list_library():
            if item.kind == "video":
                self.clip_combo.addItem(f"{item.name}  ({item.category})", item.path)
        index = self.clip_combo.findData(current)
        if index >= 0:
            self.clip_combo.setCurrentIndex(index)

    # Публикация

    def publish(self) -> None:
        if self._worker is not None:
            QMessageBox.information(self, "Публикация", "Дождитесь окончания текущей отправки.")
            return
        path = self.clip_combo.currentData()
        if not path or not Path(path).exists():
            QMessageBox.information(self, "Публикация", "Выберите ролик из библиотеки. Файл должен существовать на диске.")
            return
        targets = []
        if self.yt_check.isChecked():
            targets.append("youtube")
        if self.tt_check.isChecked():
            targets.append("tiktok")
        if not targets:
            QMessageBox.information(self, "Публикация", "Отметьте, куда публиковать.")
            return
        title = self.title_edit.text().strip() or Path(str(path)).stem
        description = self.description.toPlainText().strip()
        for name in targets:
            if self.tokens(name) is None or not (self.tokens(name).access_token):  # type: ignore[union-attr]
                QMessageBox.information(self, "Публикация", f"Сначала подключите {PLATFORMS[name]}.")
                return
        for name in targets:
            if name == "youtube":
                text = description if "#Shorts" in description else (description + "\n#Shorts").strip()
                privacy = self.yt_privacy.currentData()
            else:
                text = description
                privacy = self.tt_privacy.currentData()
            pid = self.ctx.db.add_publication(name, str(path), title, text, privacy)
            self._queue.append({"id": pid, "platform": name, "path": str(path), "title": title,
                                "description": text, "privacy": privacy})
        self.refresh_history()
        self._run_next()

    def _run_next(self) -> None:
        if self._worker is not None or not self._queue:
            return
        job = self._queue.pop(0)
        self._current = job
        tokens = self.tokens(job["platform"])
        creds = self.credentials(job["platform"])
        self.ctx.db.update_publication(job["id"], status="processing", attempts=self._attempts(job["id"]) + 1)
        self.refresh_history()
        self.publish_status.setText(f"{PLATFORMS[job['platform']]}: отправка «{job['title']}»")

        def run(report, cancel):
            if tokens is None:
                raise PublishError("Нет токенов: подключите аккаунт")
            return run_publish(job["platform"], tokens, creds, Path(job["path"]), job["title"],
                               job["description"], job["privacy"], report, cancel)

        worker = TaskWorker(limited(self.ctx.governor, run), self)
        worker.progress.connect(lambda fraction, text: self.publish_status.setText(
            f"{PLATFORMS[job['platform']]}: {text} {int(fraction * 100)}%"))
        worker.succeeded.connect(self._on_published)
        worker.failed.connect(self._on_failed)
        worker.cancelled.connect(lambda: self._on_failed_message("Отменено"))
        worker.finished.connect(self._on_job_finished)
        self._worker = worker
        worker.start()

    def _attempts(self, publication_id: int) -> int:
        row = self.ctx.db.get_publication(publication_id)
        return int(row["attempts"]) if row else 0

    def _on_published(self, result: object) -> None:
        job = self._current
        if job is None:
            return
        self.ctx.db.set_setting(f"oauth_{result.platform}", result.tokens.to_dict())  # type: ignore[attr-defined]
        self.ctx.db.update_publication(job["id"], status=result.status,  # type: ignore[attr-defined]
                                       remote_id=result.remote_id, error="")  # type: ignore[attr-defined]
        self.publish_status.setText(f"{PLATFORMS[job['platform']]}: готово")

    def _on_failed(self, message: str) -> None:
        self._on_failed_message(message)

    def _on_failed_message(self, message: str) -> None:
        job = self._current
        if job is not None:
            self.ctx.db.update_publication(job["id"], status="failed", error=message)
        self.publish_status.setText(f"Ошибка: {message}")

    def _on_job_finished(self) -> None:
        self._worker = None
        self._current = None
        self.refresh_history()
        self._run_next()

    # История

    def refresh_history(self) -> None:
        rows = self.ctx.db.list_publications()
        self.history.setRowCount(len(rows))
        for r, row in enumerate(rows):
            when = row["created_at"][:16].replace("T", " ")
            values = [
                when,
                PLATFORMS.get(row["platform"], row["platform"]),
                row["title"],
                STATUS_TITLES.get(row["status"], row["status"]),
                row["error"] or row["remote_id"],
            ]
            for c, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, int(row["id"]))
                self.history.setItem(r, c, item)

    def _selected_row(self):
        row = self.history.currentRow()
        if row < 0:
            return None
        return self.ctx.db.get_publication(int(self.history.item(row, 0).data(Qt.ItemDataRole.UserRole)))

    def retry_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        if row["status"] != "failed":
            QMessageBox.information(self, "Повтор", "Повторять можно только публикации с ошибкой.")
            return
        if not Path(row["file_path"]).exists():
            QMessageBox.warning(self, "Повтор", "Файл ролика не найден на диске.")
            return
        self._queue.append({"id": int(row["id"]), "platform": row["platform"], "path": row["file_path"],
                            "title": row["title"], "description": row["description"], "privacy": row["privacy"]})
        self.ctx.db.update_publication(int(row["id"]), status="queued", error="")
        self.refresh_history()
        self._run_next()

    def open_selected(self) -> None:
        row = self._selected_row()
        if row is None or not row["remote_id"]:
            return
        if row["platform"] == "youtube":
            QDesktopServices.openUrl(QUrl(f"https://youtube.com/shorts/{row['remote_id']}"))

    def shutdown(self) -> None:
        for worker in (self._worker, self._login_worker):
            if worker is not None:
                worker.request_cancel()
                worker.wait(15000)
