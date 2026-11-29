"""Хранилище токенов вне базы и вне репозитория.

Файл лежит в папке данных пользователя (macOS: ~/Library/Application Support/AIVideoEditor,
Windows: %APPDATA%\\AIVideoEditor). На Unix его права ставятся 0600, то есть читает только владелец.
Предпочтительно токены хранятся в системном хранилище (macOS Keychain, Windows Credential Manager),
см. core.system_keychain. Файл — резервный режим, если системное хранилище недоступно.
В файле токены не шифруются: это защита от случайного доступа, не от злоумышленника с доступом
к учётной записи.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ai_video_editor.core.system_keychain import KeychainError, SystemKeychain


class SecretStoreError(RuntimeError):
    pass


class SecretStore:
    def __init__(self, path: Path, keychain: SystemKeychain | None = None) -> None:
        self.path = Path(path)
        self.keychain = keychain

    @property
    def backend_title(self) -> str:
        """Где сейчас лежат токены, для показа пользователю."""
        if self.keychain is not None:
            return self.keychain.title
        return "файл в папке данных (резервный режим)"

    @staticmethod
    def _name(key: str) -> str:
        return f"tokens:{key}"

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError) as exc:
            raise SecretStoreError(f"Файл токенов повреждён: {self.path}. Удалите его и подключите аккаунты заново.") from exc
        if not isinstance(data, dict):
            raise SecretStoreError(f"Файл токенов повреждён: {self.path}")
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass  # Windows не использует Unix-права; защита там — папка пользователя
        os.replace(tmp, self.path)

    def get(self, key: str) -> dict | None:
        if self.keychain is not None:
            try:
                text = self.keychain.get(self._name(key))
            except KeychainError:
                text = None  # хранилище недоступно: пробуем файл
            if text is not None:
                try:
                    value = json.loads(text)
                except ValueError as exc:
                    raise SecretStoreError(f"Токены в системном хранилище повреждены: {key}") from exc
                return value if isinstance(value, dict) else None
        value = self._load().get(key)
        return value if isinstance(value, dict) else None

    def set(self, key: str, value: dict) -> None:
        if self.keychain is not None:
            try:
                self.keychain.set(self._name(key), json.dumps(value, ensure_ascii=False))
            except KeychainError:
                pass  # не записалось: сохраняем в файл ниже
            else:
                self._drop_from_file(key)  # старая копия в файле не должна жить рядом
                return
        data = self._load()
        data[key] = value
        self._save(data)

    def delete(self, key: str) -> None:
        if self.keychain is not None:
            try:
                self.keychain.delete(self._name(key))
            except KeychainError:
                pass
        self._drop_from_file(key)

    def _drop_from_file(self, key: str) -> None:
        if not self.path.exists():
            return
        data = self._load()
        if key in data:
            del data[key]
            self._save(data)
