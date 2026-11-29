"""Публикация: аккаунты YouTube и TikTok, массовая и запланированная отправка роликов.

Аккаунтов на платформу до 10. Пакет — это ролики × выбранные аккаунты. Задания лежат в таблице
publications и переживают перезапуск. Отправка идёт по одному заданию за раз; очередь можно
поставить на паузу. Повторная загрузка того же файла на тот же аккаунт пропускается.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.app_platform.paths import data_dir
from ai_video_editor.core.accounts import PLATFORM_TITLES, AccountError, AccountStore
from ai_video_editor.core.publish import (
    PRIVACY_TIKTOK,
    PRIVACY_YOUTUBE,
    AppCredentials,
    env_path_override,
    key_problems,
    load_app_credentials,
)
from ai_video_editor.core.publish_jobs import run_publish
from ai_video_editor.core.publish_queue import (
    PublishSettings,
    QueueError,
    can_cancel,
    can_retry,
    is_due,
    pending_work,
    pick_next,
    plan_jobs,
    startup_plan,
)
from ai_video_editor.core.resources import run_limited
from ai_video_editor.core.secrets_store import SecretStore
from ai_video_editor.core.system_keychain import default_keychain
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

PLATFORMS = ("youtube", "tiktok")
STATUS_TITLES = {
    "queued": "в очереди",
    "scheduled": "запланировано",
    "processing": "отправляется",
    "published": "опубликовано",
    "failed": "ошибка",
    "cancelled": "отменено",
    "missed": "пропущено",
}
PRIVACY_TITLES_YT = {"public": "Публичное", "unlisted": "По ссылке", "private": "Личное"}
PRIVACY_TITLES_TT = {"SELF_ONLY": "Только я", "PUBLIC_TO_EVERYONE": "Всем",
                     "MUTUAL_FOLLOW_FRIENDS": "Взаимные подписчики", "FOLLOWER_OF_CREATOR": "Подписчики"}
TICK_MS = 4000
PAUSE_KEY = "publish_queue_paused"
TEMPLATES_KEY = "publish_templates"
DEFAULT_TEMPLATES = [{"name": "Без шаблона", "title": "{name}", "description": ""}]


def oauth_file() -> Path:
    return env_path_override() or data_dir() / "oauth.json"


class PublishPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.secrets = SecretStore(data_dir() / "secrets.json", keychain=default_keychain())
        self.accounts = AccountStore(ctx.db, self.secrets)
        self._login_worker: TaskWorker | None = None
        self._worker: TaskWorker | None = None
        self._current_id: int | None = None
        self._check_worker: TaskWorker | None = None

        # --- аккаунты
        self.accounts_table = QTableWidget(0, 5)
        self.accounts_table.setHorizontalHeaderLabels(["Платформа", "Имя", "Канал / профиль", "Статус", "Заметка"])
        self.accounts_table.verticalHeader().setVisible(False)
        self.accounts_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.accounts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.accounts_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.accounts_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.add_btn = QPushButton("Добавить аккаунт…")
        self.add_btn.setObjectName("primary")
        self.add_btn.clicked.connect(self.add_account)
        self.login_btn = QPushButton("Войти / войти заново")
        self.login_btn.clicked.connect(self.login_selected)
        self.check_btn = QPushButton("Проверить подключение")
        self.check_btn.clicked.connect(self.check_selected)
        # Переименование, отключение, удаление и проверка ключей — в одном меню «Ещё».
        self.account_more = more_button([
            ("Переименовать…", self.rename_selected),
            ("Отключить", self.disconnect_selected),
            ("Проверить ключи приложения", self.refresh_accounts),
            None,
            ("Удалить аккаунт", self.remove_selected),
        ])
        self.rename_btn = self.account_more.action_map["Переименовать…"]
        self.disconnect_btn = self.account_more.action_map["Отключить"]
        self.keys_btn = self.account_more.action_map["Проверить ключи приложения"]
        self.remove_btn = self.account_more.action_map["Удалить аккаунт"]
        acc_buttons = FlowBox()
        for button in (self.add_btn, self.login_btn, self.check_btn, self.account_more):
            acc_buttons.addWidget(button)
        acc_buttons.addStretch(1)
        self.keys_label = QLabel("")
        self.keys_label.setObjectName("hint")
        self.keys_label.setWordWrap(True)
        accounts_box = QGroupBox("Аккаунты (до 10 на платформу)")
        acc_layout = QVBoxLayout(accounts_box)
        acc_layout.addWidget(self.accounts_table)
        acc_layout.addWidget(acc_buttons)
        acc_layout.addWidget(self.keys_label)

        # --- пакет
        self.clip_list = QListWidget()
        self.clip_list.setMinimumHeight(120)
        self.acc_list = QListWidget()
        self.acc_list.setMinimumHeight(120)
        self.template_combo = QComboBox()
        self.template_combo.currentIndexChanged.connect(self._apply_template)
        self.template_more = more_button([
            ("Сохранить шаблон…", self.save_template),
            ("Обновить списки", self.refresh_lists),
        ])
        self.save_template_btn = self.template_more.action_map["Сохранить шаблон…"]
        self.refresh_lists_btn = self.template_more.action_map["Обновить списки"]
        self.title_edit = QLineEdit("{name}")
        self.title_edit.setPlaceholderText("Название: {name} — имя файла, {n} — номер в пакете")
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Описание. Для YouTube метка #Shorts добавится сама.")
        self.description.setFixedHeight(70)
        self.yt_privacy = QComboBox()
        for key in PRIVACY_YOUTUBE:
            self.yt_privacy.addItem(PRIVACY_TITLES_YT[key], key)
        self.yt_privacy.setCurrentIndex(self.yt_privacy.findData("private"))
        self.tt_privacy = QComboBox()
        for key in PRIVACY_TIKTOK:
            self.tt_privacy.addItem(PRIVACY_TITLES_TT[key], key)
        self.tt_privacy.setCurrentIndex(self.tt_privacy.findData("SELF_ONLY"))
        self.schedule_check = QCheckBox("Запланировать на время:")
        self.schedule_when = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.schedule_when.setCalendarPopup(True)
        self.schedule_when.setDisplayFormat("dd.MM.yyyy HH:mm")
        self.schedule_when.setEnabled(False)
        self.schedule_check.toggled.connect(self.schedule_when.setEnabled)
        self.tt_hint = QLabel("Неаудированное приложение TikTok публикует только с видимостью «Только я». "
                              "Публичная публикация требует аудита TikTok.")
        self.tt_hint.setObjectName("hint")
        self.tt_hint.setWordWrap(True)
        self.enqueue_btn = QPushButton("Добавить в очередь")
        self.enqueue_btn.setObjectName("primary")
        self.enqueue_btn.clicked.connect(self.enqueue)
        self.pack_status = QLabel("")
        self.pack_status.setObjectName("hint")
        self.pack_status.setWordWrap(True)

        pack_box = QGroupBox("Пакет публикации")
        pack = QFormLayout(pack_box)
        tpl_row = QHBoxLayout()
        tpl_row.addWidget(self.template_combo, 1)
        tpl_row.addWidget(self.template_more)
        lists_row = QHBoxLayout()
        clips_col = QVBoxLayout()
        clips_col.addWidget(QLabel("Ролики из библиотеки (отметьте):"))
        clips_col.addWidget(self.clip_list)
        acc_col = QVBoxLayout()
        acc_col.addWidget(QLabel("Аккаунты (отметьте):"))
        acc_col.addWidget(self.acc_list)
        lists_row.addLayout(clips_col, 1)
        lists_row.addLayout(acc_col, 1)
        pack.addRow("Шаблон:", tpl_row)
        pack.addRow(lists_row)
        pack.addRow("Название:", self.title_edit)
        pack.addRow("Описание:", self.description)
        privacy_row = QHBoxLayout()
        privacy_row.addWidget(QLabel("YouTube:"))
        privacy_row.addWidget(self.yt_privacy)
        privacy_row.addWidget(QLabel("TikTok:"))
        privacy_row.addWidget(self.tt_privacy)
        privacy_row.addStretch(1)
        pack.addRow("Видимость:", privacy_row)
        schedule_row = QHBoxLayout()
        schedule_row.addWidget(self.schedule_check)
        schedule_row.addWidget(self.schedule_when)
        schedule_row.addStretch(1)
        pack.addRow("Время:", schedule_row)
        pack.addRow(self.tt_hint)
        pack.addRow(self.enqueue_btn)
        pack.addRow(self.pack_status)

        # --- очередь
        self.queue_table = QTableWidget(0, 6)
        self.queue_table.setHorizontalHeaderLabels(["Когда", "Аккаунт", "Ролик", "Название", "Статус", "Результат"])
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.pause_btn = QPushButton("Пауза очереди")
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._toggle_pause)
        # Действия над выбранной строкой очереди — в одном меню.
        self.queue_more = more_button([
            ("Отменить выбранное", self.cancel_selected),
            ("Повторить выбранное", self.retry_selected),
            ("Открыть в браузере", self.open_selected),
            None,
            ("Обновить", self.refresh_queue),
        ])
        self.cancel_btn = self.queue_more.action_map["Отменить выбранное"]
        self.retry_btn = self.queue_more.action_map["Повторить выбранное"]
        self.open_btn = self.queue_more.action_map["Открыть в браузере"]
        self.refresh_queue_btn = self.queue_more.action_map["Обновить"]
        q_buttons = FlowBox()
        q_buttons.addWidget(self.pause_btn)
        q_buttons.addWidget(self.queue_more)
        q_buttons.addStretch(1)
        self.queue_status = QLabel("")
        self.queue_status.setObjectName("hint")
        self.queue_status.setWordWrap(True)
        queue_box = QGroupBox("Очередь и история")
        q_layout = QVBoxLayout(queue_box)
        q_layout.addWidget(self.queue_table, 1)
        q_layout.addWidget(q_buttons)
        q_layout.addWidget(self.queue_status)

        title = QLabel("Публикация")
        title.setObjectName("title")
        hint = QLabel("Ролики уходят в YouTube Shorts и TikTok через официальные API. Токены хранятся в файле "
                      "с правами только для вашей учётной записи, не в базе и не в репозитории.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(accounts_box)
        layout.addWidget(pack_box)
        layout.addWidget(queue_box, 1)

        self._ticker = QTimer(self)
        self._ticker.timeout.connect(self._tick)
        self._ticker.start(TICK_MS)

        self._recover_interrupted()
        self.accounts.migrate_legacy()
        self.load_templates()
        self.refresh_accounts()
        self.refresh_lists()
        self.refresh_queue()
        self.report_missed()
        self.pause_btn.setChecked(bool(self.ctx.db.get_setting(PAUSE_KEY, False)))

    # --- ключи и аккаунты

    def _creds(self, platform: str) -> AppCredentials | None:
        return load_app_credentials(oauth_file()).get(platform)

    def refresh_accounts(self) -> None:
        rows = self.accounts.list()
        self.accounts_table.setRowCount(len(rows))
        for r, acc in enumerate(rows):
            values = [PLATFORM_TITLES[acc.platform], acc.name, acc.remote_name or "—",
                      acc.status_title, acc.error or ""]
            for c, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, acc.id)
                self.accounts_table.setItem(r, c, item)
        problems = key_problems(oauth_file())
        if problems:
            self.keys_label.setText("\n".join(p.message() for p in problems.values()))
        else:
            self.keys_label.setText(f"Ключи приложений на месте: {oauth_file()}")
        self.keys_label.setToolTip(f"Токены аккаунтов хранятся в: {self.secrets.backend_title}")
        busy = self._login_worker is not None or self._check_worker is not None
        self.login_btn.setEnabled(not busy)
        self.check_btn.setEnabled(not busy)

    def _selected_account(self):
        row = self.accounts_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Аккаунты", "Выберите аккаунт в таблице.")
            return None
        return self.accounts.get(int(self.accounts_table.item(row, 0).data(Qt.ItemDataRole.UserRole)))

    def add_account(self) -> None:
        platform_title, ok = QInputDialog.getItem(self, "Новый аккаунт", "Платформа:",
                                                  [PLATFORM_TITLES[p] for p in PLATFORMS], 0, False)
        if not ok:
            return
        platform = PLATFORMS[[PLATFORM_TITLES[p] for p in PLATFORMS].index(platform_title)]
        name, ok = QInputDialog.getText(self, "Новый аккаунт", "Имя аккаунта (для вас, например «Основной»):")
        if not ok:
            return
        try:
            acc = self.accounts.add(platform, name)
        except AccountError as exc:
            QMessageBox.warning(self, "Аккаунт", str(exc))
            return
        self.refresh_accounts()
        self._start_login(acc.id)

    def login_selected(self) -> None:
        acc = self._selected_account()
        if acc is not None:
            self._start_login(acc.id)

    def _start_login(self, account_id: int) -> None:
        acc = self.accounts.get(account_id)
        creds = self._creds(acc.platform)
        if creds is None:
            problem = key_problems(oauth_file()).get(acc.platform)
            QMessageBox.information(self, "Вход", problem.message() if problem else "Ключи не найдены.")
            return
        if self._login_worker is not None:
            return

        def job(_report, _cancel):
            return self.accounts.login(account_id, creds, lambda url: QDesktopServices.openUrl(QUrl(url)),
                                       timeout=180)

        worker = TaskWorker(job, self)
        worker.succeeded.connect(lambda result: self.publish_status_text(
            f"«{result.name}»: {result.status_title}" + (f" — {result.error}" if result.error else "")))
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Вход", msg))
        worker.finished.connect(self._on_login_finished)
        self._login_worker = worker
        self.publish_status_text(f"Откройте браузер и разрешите доступ для «{acc.name}»…")
        self.refresh_accounts()
        worker.start()

    def _on_login_finished(self) -> None:
        self._login_worker = None
        self.refresh_accounts()
        self.refresh_lists()

    def check_selected(self) -> None:
        acc = self._selected_account()
        if acc is None or self._check_worker is not None:
            return
        creds = self._creds(acc.platform)
        accounts = self.accounts

        def job(_report, _cancel):
            return accounts.check(acc.id, creds)

        worker = TaskWorker(job, self)
        worker.succeeded.connect(lambda result: self.publish_status_text(
            f"«{result.name}»: {result.status_title}" + (f" — {result.error}" if result.error else "")))
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Проверка", msg))
        worker.finished.connect(self._on_check_finished)
        self._check_worker = worker
        self.publish_status_text(f"Проверяем «{acc.name}»…")
        worker.start()

    def _on_check_finished(self) -> None:
        self._check_worker = None
        self.refresh_accounts()
        self.refresh_lists()

    def rename_selected(self) -> None:
        acc = self._selected_account()
        if acc is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать", "Новое имя:", text=acc.name)
        if not ok:
            return
        try:
            self.accounts.rename(acc.id, name)
        except AccountError as exc:
            QMessageBox.warning(self, "Переименование", str(exc))
            return
        self.refresh_accounts()
        self.refresh_lists()

    def disconnect_selected(self) -> None:
        acc = self._selected_account()
        if acc is None:
            return
        answer = QMessageBox.question(self, "Отключение",
                                      f"Отключить «{acc.name}»? Токены будут удалены с этого компьютера. "
                                      "Аккаунт останется в списке, его можно подключить заново.")
        if answer == QMessageBox.StandardButton.Yes:
            self.accounts.disconnect(acc.id)
            self.refresh_accounts()
            self.refresh_lists()

    def remove_selected(self) -> None:
        acc = self._selected_account()
        if acc is None:
            return
        answer = QMessageBox.question(self, "Удаление",
                                      f"Удалить «{acc.name}» из приложения? История публикаций останется.")
        if answer == QMessageBox.StandardButton.Yes:
            self.accounts.remove(acc.id)
            self.refresh_accounts()
            self.refresh_lists()

    # --- списки пакета

    def refresh_lists(self) -> None:
        checked_clips = set(self._checked(self.clip_list))
        self.clip_list.clear()
        for item in self.ctx.db.list_library():
            if item.kind != "video":
                continue
            entry = QListWidgetItem(f"{item.name}  ({item.category})")
            entry.setData(Qt.ItemDataRole.UserRole, item.path)
            entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            entry.setCheckState(Qt.CheckState.Checked if item.path in checked_clips else Qt.CheckState.Unchecked)
            self.clip_list.addItem(entry)
        checked_accounts = set(self._checked(self.acc_list))
        self.acc_list.clear()
        for acc in self.accounts.list():
            usable = acc.has_tokens and acc.status in ("checked", "connected")
            label = f"{PLATFORM_TITLES[acc.platform]} · {acc.name} · {acc.status_title}"
            entry = QListWidgetItem(label)
            entry.setData(Qt.ItemDataRole.UserRole, acc.id)
            entry.setFlags(Qt.ItemFlag.ItemIsUserCheckable | (Qt.ItemFlag.ItemIsEnabled if usable else Qt.ItemFlag.NoItemFlags))
            entry.setCheckState(Qt.CheckState.Checked if acc.id in checked_accounts and usable else Qt.CheckState.Unchecked)
            self.acc_list.addItem(entry)

    @staticmethod
    def _checked(widget: QListWidget) -> list:
        out = []
        for i in range(widget.count()):
            item = widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(item.data(Qt.ItemDataRole.UserRole))
        return out

    # --- шаблоны

    def load_templates(self) -> None:
        templates = self.ctx.db.get_setting(TEMPLATES_KEY, None) or DEFAULT_TEMPLATES
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        for tpl in templates:
            self.template_combo.addItem(str(tpl.get("name", "Шаблон")), tpl)
        self.template_combo.blockSignals(False)
        self._apply_template(0)

    def _apply_template(self, index: int) -> None:
        tpl = self.template_combo.itemData(index) if index >= 0 else None
        if not tpl:
            return
        self.title_edit.setText(str(tpl.get("title", "{name}")))
        self.description.setPlainText(str(tpl.get("description", "")))

    def save_template(self) -> None:
        name, ok = QInputDialog.getText(self, "Шаблон", "Имя шаблона:")
        if not ok or not name.strip():
            return
        templates = [t for t in (self.ctx.db.get_setting(TEMPLATES_KEY, None) or DEFAULT_TEMPLATES)
                     if t.get("name") != name.strip()]
        templates.append({"name": name.strip(), "title": self.title_edit.text(),
                          "description": self.description.toPlainText()})
        self.ctx.db.set_setting(TEMPLATES_KEY, templates)
        self.load_templates()
        index = self.template_combo.findText(name.strip())
        self.template_combo.setCurrentIndex(max(0, index))

    # --- постановка в очередь

    def enqueue(self) -> None:
        clip_paths = [str(p) for p in self._checked(self.clip_list)]
        account_ids = [int(a) for a in self._checked(self.acc_list)]
        if not clip_paths:
            QMessageBox.information(self, "Пакет", "Отметьте хотя бы один ролик.")
            return
        if not account_ids:
            QMessageBox.information(self, "Пакет", "Отметьте хотя бы один подключённый аккаунт.")
            return
        when = ""
        if self.schedule_check.isChecked():
            when = self.schedule_when.dateTime().toPython().isoformat(timespec="seconds")
        settings = PublishSettings(
            title_template=self.title_edit.text().strip() or "{name}",
            description_template=self.description.toPlainText().strip(),
            youtube_privacy=self.yt_privacy.currentData(),
            tiktok_privacy=self.tt_privacy.currentData(),
            scheduled_at=when,
        )
        accounts = [self.accounts.get(a) for a in account_ids]
        db = self.ctx.db
        try:
            jobs, batch = plan_jobs(
                [Path(p) for p in clip_paths], accounts, settings, datetime.now(),
                find_duplicate=lambda a, h: db.find_publication_by_hash(a, h),
            )
        except QueueError as exc:
            QMessageBox.warning(self, "Пакет", str(exc))
            return
        fresh = [j for j in jobs if not j.duplicate_of]
        skipped = len(jobs) - len(fresh)
        if skipped:
            answer = QMessageBox.question(
                self, "Повторная загрузка",
                f"{skipped} из {len(jobs)} заданий пропущены: этот ролик уже отправлен на этот аккаунт. "
                "Поставить в очередь остальные?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        for job in fresh:
            db.add_publication(job.platform, job.clip_path, job.title, job.description, job.privacy,
                               account_id=job.account_id, file_hash=job.file_hash,
                               scheduled_at=job.scheduled_at, batch_id=batch, status=job.status)
        self.pack_status.setText(f"В очередь добавлено: {len(fresh)}. Пропущено дубликатов: {skipped}.")
        self.refresh_queue()
        self._tick()

    # --- очередь

    def refresh_queue(self) -> None:
        rows = self.ctx.db.list_publications()
        self.queue_table.setRowCount(len(rows))
        names = {a.id: a.name for a in self.accounts.list()}
        for r, row in enumerate(rows):
            when = row["scheduled_at"] or row["created_at"]
            when = when[:16].replace("T", " ")
            values = [
                when,
                names.get(int(row["account_id"]), PLATFORM_TITLES.get(row["platform"], row["platform"])),
                Path(row["file_path"]).name,
                row["title"],
                STATUS_TITLES.get(row["status"], row["status"]),
                row["error"] or row["remote_id"],
            ]
            for c, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, int(row["id"]))
                self.queue_table.setItem(r, c, item)
        self.queue_status.setText(self._summary(rows))

    @staticmethod
    def _summary(rows) -> str:
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        parts = [f"{STATUS_TITLES.get(k, k)}: {v}" for k, v in counts.items()]
        return "Всего заданий: " + (", ".join(parts) if parts else "нет")

    def _selected_publication(self):
        row = self.queue_table.currentRow()
        if row < 0:
            return None
        return self.ctx.db.get_publication(int(self.queue_table.item(row, 0).data(Qt.ItemDataRole.UserRole)))

    def _toggle_pause(self, paused: bool) -> None:
        self.ctx.db.set_setting(PAUSE_KEY, bool(paused))
        self.pause_btn.setText("Продолжить очередь" if paused else "Пауза очереди")
        self.publish_status_text("Очередь на паузе" if paused else "Очередь работает")
        if not paused:
            self._tick()

    def cancel_selected(self) -> None:
        row = self._selected_publication()
        if row is None:
            return
        if self._worker is not None and self._current_id == int(row["id"]):
            self._worker.request_cancel()
            self.publish_status_text("Отменяем текущую отправку…")
            return
        if not can_cancel(row["status"]):
            QMessageBox.information(self, "Отмена", "Отменить можно задания в очереди или запланированные.")
            return
        self.ctx.db.update_publication(int(row["id"]), status="cancelled", error="Отменено пользователем")
        self.refresh_queue()

    def retry_selected(self) -> None:
        row = self._selected_publication()
        if row is None:
            return
        if not can_retry(row["status"]):
            QMessageBox.information(self, "Повтор", "Повторять можно задания с ошибкой или отменённые.")
            return
        if not Path(row["file_path"]).exists():
            QMessageBox.warning(self, "Повтор", "Файл ролика не найден на диске.")
            return
        self.ctx.db.update_publication(int(row["id"]), status="queued", error="")
        self.refresh_queue()
        self._tick()

    def open_selected(self) -> None:
        row = self._selected_publication()
        if row is None or not row["remote_id"]:
            return
        if row["platform"] == "youtube":
            QDesktopServices.openUrl(QUrl(f"https://youtube.com/shorts/{row['remote_id']}"))

    def _recover_interrupted(self) -> None:
        """После запуска: прерванные отправки помечаем ошибкой, просроченные расписания — пропущенными."""
        rows = self.ctx.db.list_publications(limit=1000)
        for row in rows:
            if row["status"] == "processing":
                self.ctx.db.update_publication(int(row["id"]), status="failed",
                                               error="Прервано: приложение закрыли во время отправки")
        self.missed_count = 0
        for pub_id, status in startup_plan(rows, datetime.now()).items():
            if status == "missed":
                self.ctx.db.update_publication(pub_id, status="missed",
                                               error="Время публикации прошло, пока Rils был закрыт. "
                                                     "Повторите задание или удалите его.")
                self.missed_count += 1
            else:
                self.ctx.db.update_publication(pub_id, status="queued")

    def confirm_close(self) -> bool:
        """Перед закрытием: если есть невыполненные задания, спрашиваем. True — можно закрывать."""
        pending = pending_work(self.ctx.db.list_publications(limit=1000))
        if pending == 0:
            return True
        answer = QMessageBox.question(
            self, "Публикация",
            f"В очереди публикаций есть невыполненные задания: {pending}.\n"
            "Запланированные публикации выполняются только пока Rils открыт. "
            "Закрыть приложение?")
        return answer == QMessageBox.StandardButton.Yes

    def report_missed(self) -> None:
        if getattr(self, "missed_count", 0):
            self.queue_status.setText(
                f"Пропущено при закрытом приложении: {self.missed_count}. "
                "Откройте задание и нажмите «Повторить выбранное», чтобы опубликовать его сейчас.")
            QMessageBox.information(self, "Публикация",
                                    f"Пропущено заданий: {self.missed_count}. Их время прошло, пока Rils был закрыт. "
                                    "Они остались в очереди со статусом «пропущено».")

    # --- планировщик и отправка

    def _tick(self) -> None:
        """Раз в несколько секунд: переводит созревшие запланированные задания и запускает следующее."""
        now = datetime.now()
        for row in self.ctx.db.list_publications(limit=1000):
            if row["status"] == "scheduled" and is_due(row["scheduled_at"], now):
                self.ctx.db.update_publication(int(row["id"]), status="queued")
        if self._worker is not None:
            return
        paused = bool(self.ctx.db.get_setting(PAUSE_KEY, False))
        rows = self.ctx.db.list_publications(limit=1000)
        candidate = pick_next(rows, now, paused)
        if candidate is not None:
            self._run(candidate)
        else:
            self.refresh_queue()

    def _run(self, row) -> None:
        pub_id = int(row["id"])
        acc = self.accounts.get(int(row["account_id"])) if int(row["account_id"]) else None
        self._current_id = pub_id
        self.ctx.db.update_publication(pub_id, status="processing", error="")
        self.refresh_queue()
        if acc is None:
            self._fail(pub_id, "Аккаунт не найден. Удалите задание или добавьте аккаунт заново.")
            return
        tokens = self.accounts.tokens(acc.id)
        if tokens is None:
            self._fail(pub_id, "Нет входа в аккаунт. Войдите заново и повторите задание.")
            return
        problem = key_problems(oauth_file()).get(row["platform"])
        if problem is not None:
            self._fail(pub_id, problem.message())
            return
        creds = self._creds(row["platform"])
        governor = self.ctx.governor
        path = Path(row["file_path"])
        platform = row["platform"]
        title, description, privacy = row["title"], row["description"], row["privacy"]

        def job(report, cancel):
            return run_limited(governor, lambda: run_publish(platform, tokens, creds, path, title, description,
                                                             privacy, report, cancel), cancel)

        worker = TaskWorker(job, self)
        worker.progress.connect(lambda fraction, text: self.publish_status_text(
            f"{PLATFORM_TITLES[platform]} · {acc.name}: {text} {int(fraction * 100)}%"))
        worker.succeeded.connect(lambda result: self._on_published(pub_id, acc.id, result))
        worker.failed.connect(lambda msg: self._fail(pub_id, msg))
        worker.cancelled.connect(lambda: self._cancelled(pub_id))
        worker.finished.connect(self._on_job_finished)
        self._worker = worker
        self.publish_status_text(f"{PLATFORM_TITLES[platform]} · {acc.name}: отправка «{title}»")
        worker.start()

    def _on_published(self, pub_id: int, account_id: int, result) -> None:
        self.accounts.save_tokens(account_id, result.tokens)
        self.ctx.db.update_publication(pub_id, status=result.status, remote_id=result.remote_id, error="")
        self.publish_status_text(f"Готово: {PLATFORM_TITLES.get(result.platform, result.platform)}")

    def _fail(self, pub_id: int, message: str) -> None:
        self.ctx.db.update_publication(pub_id, status="failed", error=message)
        self.publish_status_text(f"Ошибка: {message}")

    def _cancelled(self, pub_id: int) -> None:
        self.ctx.db.update_publication(pub_id, status="cancelled", error="Отменено пользователем")
        self.publish_status_text("Отправка отменена")

    def _on_job_finished(self) -> None:
        self._worker = None
        self._current_id = None
        self.refresh_queue()
        self._tick()

    def publish_status_text(self, text: str) -> None:
        self.pack_status.setText(text)

    def shutdown(self) -> None:
        self._ticker.stop()
        for worker in (self._worker, self._login_worker, self._check_worker):
            if worker is not None:
                worker.request_cancel()
                worker.wait(15000)
