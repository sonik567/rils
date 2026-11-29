"""Несколько аккаунтов YouTube и TikTok (до MAX_ACCOUNTS_PER_PLATFORM на платформу).

Каждый аккаунт имеет своё имя, свои токены и результат последней проверки. Проверка подключения
спрашивает у API, какой канал или профиль стоит за токенами, и не даёт подключить один канал дважды.
Токены лежат в SecretStore, в базе только метаданные аккаунта.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from ai_video_editor.core.publish import (
    GOOGLE_API,
    TIKTOK_API,
    AppCredentials,
    OAuthPlatform,
    PublishError,
    TikTokUploader,
    TokenSet,
    YouTubeUploader,
    login,
    tiktok_platform,
    youtube_platform,
)
from ai_video_editor.core.secrets_store import SecretStore, SecretStoreError
from ai_video_editor.storage.db import Database

MAX_ACCOUNTS_PER_PLATFORM = 10
PLATFORMS = ("youtube", "tiktok")
PLATFORM_TITLES = {"youtube": "YouTube Shorts", "tiktok": "TikTok"}
STATUS_TITLES = {
    "new": "не подключён",
    "connected": "вход выполнен, не проверен",
    "checked": "подключён",
    "needs_login": "нужен вход заново",
    "disconnected": "отключён",
    "error": "ошибка",
}
MAX_NAME_LENGTH = 40
LEGACY_NAME = "Основной аккаунт"


class AccountError(ValueError):
    pass


@dataclass(frozen=True)
class Account:
    id: int
    platform: str
    name: str
    remote_id: str
    remote_name: str
    status: str
    error: str
    checked_at: str
    has_tokens: bool

    @property
    def status_title(self) -> str:
        return STATUS_TITLES.get(self.status, self.status)


def _tokens_key(account_id: int) -> str:
    return f"account:{account_id}"


def clean_name(name: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", name or "").strip()
    if not cleaned:
        raise AccountError("Укажите имя аккаунта")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise AccountError(f"Имя аккаунта не длиннее {MAX_NAME_LENGTH} символов")
    return cleaned


class AccountStore:
    def __init__(self, db: Database, secrets: SecretStore) -> None:
        self.db = db
        self.secrets = secrets

    # Чтение

    def _to_account(self, row) -> Account:
        return Account(
            id=int(row["id"]),
            platform=row["platform"],
            name=row["name"],
            remote_id=row["remote_id"],
            remote_name=row["remote_name"],
            status=row["status"],
            error=row["error"],
            checked_at=row["checked_at"],
            has_tokens=self._has_tokens(int(row["id"])),
        )

    def _has_tokens(self, account_id: int) -> bool:
        try:
            return self.secrets.get(_tokens_key(account_id)) is not None
        except SecretStoreError:
            return False  # список аккаунтов остаётся доступен; ошибку покажет проверка или вход

    def list(self, platform: str | None = None) -> list[Account]:
        return [self._to_account(row) for row in self.db.list_accounts(platform)]

    def get(self, account_id: int) -> Account:
        row = self.db.get_account(account_id)
        if row is None:
            raise AccountError("Аккаунт не найден. Возможно, его удалили.")
        return self._to_account(row)

    def tokens(self, account_id: int) -> TokenSet | None:
        data = self.secrets.get(_tokens_key(account_id))
        if not data or not data.get("access_token"):
            return None
        return TokenSet.from_dict(data)

    # Изменение

    def add(self, platform: str, name: str) -> Account:
        if platform not in PLATFORMS:
            raise AccountError(f"Неизвестная платформа: {platform}")
        clean = clean_name(name)
        existing = self.list(platform)
        if len(existing) >= MAX_ACCOUNTS_PER_PLATFORM:
            raise AccountError(
                f"Для {PLATFORM_TITLES[platform]} подключено максимум {MAX_ACCOUNTS_PER_PLATFORM} аккаунтов. "
                "Удалите ненужный, чтобы добавить новый."
            )
        self._check_unique_name(platform, clean, exclude=None)
        return self.get(self.db.insert_account(platform, clean))

    def rename(self, account_id: int, name: str) -> Account:
        account = self.get(account_id)
        clean = clean_name(name)
        self._check_unique_name(account.platform, clean, exclude=account_id)
        self.db.update_account(account_id, name=clean)
        return self.get(account_id)

    def _check_unique_name(self, platform: str, name: str, exclude: int | None) -> None:
        for other in self.list(platform):
            if other.id != exclude and other.name.casefold() == name.casefold():
                raise AccountError(f"Аккаунт с именем «{name}» уже есть")

    def remove(self, account_id: int) -> None:
        self.get(account_id)  # проверка, что аккаунт существует
        self.secrets.delete(_tokens_key(account_id))
        self.db.delete_account(account_id)

    def disconnect(self, account_id: int) -> Account:
        self.get(account_id)
        self.secrets.delete(_tokens_key(account_id))
        self.db.update_account(account_id, status="disconnected", error="")
        return self.get(account_id)

    def save_tokens(self, account_id: int, tokens: TokenSet) -> None:
        self.secrets.set(_tokens_key(account_id), tokens.to_dict())
        self.db.update_account(account_id, status="connected", error="")

    def _set_checked(self, account_id: int, remote_id: str, remote_name: str) -> None:
        self.db.update_account(account_id, remote_id=remote_id, remote_name=remote_name, status="checked",
                               error="", checked_at=time.strftime("%Y-%m-%d %H:%M:%S"))

    def _set_failed(self, account_id: int, status: str, message: str) -> None:
        self.db.update_account(account_id, status=status, error=message,
                               checked_at=time.strftime("%Y-%m-%d %H:%M:%S"))

    def migrate_legacy(self) -> list[int]:
        """Переносит старую одну запись на платформу (настройка oauth_<платформа>) в аккаунт."""
        moved: list[int] = []
        for platform in PLATFORMS:
            legacy = self.db.get_setting(f"oauth_{platform}", None)
            if legacy is None:
                continue
            if isinstance(legacy, dict) and legacy.get("access_token") and not self.list(platform):
                account_id = self.db.insert_account(platform, LEGACY_NAME)
                self.secrets.set(_tokens_key(account_id), dict(legacy))
                self.db.update_account(account_id, status="connected")
                moved.append(account_id)
            self.db.delete_setting(f"oauth_{platform}")
        return moved

    # Проверка и вход

    def check(self, account_id: int, creds: AppCredentials | None, sleep: Callable[[float], None] = time.sleep,
              bases: dict[str, str] | None = None, oauth: dict[str, OAuthPlatform] | None = None) -> Account:
        """Проверяет подключение: существует ли канал/профиль, не занят ли он другим аккаунтом.

        bases и oauth переопределяют адреса API и OAuth-адреса по платформам (для тестов с локальным сервером).
        """
        bases = bases or {}
        oauth = oauth or {}
        account = self.get(account_id)
        tokens = self.tokens(account_id)
        if tokens is None:
            self._set_failed(account_id, "needs_login", "Входа нет. Нажмите «Войти заново».")
            return self.get(account_id)
        if creds is None:
            self._set_failed(account_id, "error", "Ключи приложения не найдены: см. docs/OAUTH_SETUP.md")
            return self.get(account_id)
        try:
            if account.platform == "youtube":
                uploader = YouTubeUploader(tokens, creds, base=bases.get("youtube", GOOGLE_API),
                                           platform=oauth.get("youtube"), sleep=sleep)
                remote_id, remote_name = uploader.check_channel()
            else:
                uploader = TikTokUploader(tokens, creds, base=bases.get("tiktok", TIKTOK_API),
                                          platform=oauth.get("tiktok"), sleep=sleep)
                remote_id, remote_name = uploader.check_user()
        except PublishError as exc:
            if exc.status in (400, 401):
                self._set_failed(account_id, "needs_login", f"{exc}. Войдите заново.")
            else:
                self._set_failed(account_id, "error", str(exc))
            return self.get(account_id)
        if uploader.tokens.to_dict() != tokens.to_dict():
            self.save_tokens(account_id, uploader.tokens)
        for other in self.list(account.platform):
            if other.id != account_id and other.remote_id and other.remote_id == remote_id:
                self._set_failed(account_id, "error", f"Этот канал уже подключён как «{other.name}»")
                return self.get(account_id)
        self._set_checked(account_id, remote_id, remote_name)
        return self.get(account_id)

    def login(self, account_id: int, creds: AppCredentials, open_browser: Callable[[str], None],
              timeout: float = 180, sleep: Callable[[float], None] = time.sleep,
              platform: OAuthPlatform | None = None, bases: dict[str, str] | None = None,
              oauth: dict[str, OAuthPlatform] | None = None) -> Account:
        """Вход в аккаунт (первый или повторный) и сразу проверка подключения."""
        account = self.get(account_id)
        if platform is None:
            platform = youtube_platform() if account.platform == "youtube" else tiktok_platform()
        tokens = login(platform, creds, open_browser, timeout=timeout)
        self.save_tokens(account_id, tokens)
        return self.check(account_id, creds, sleep=sleep, bases=bases, oauth=oauth)
