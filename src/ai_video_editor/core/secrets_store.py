"""Хранилище токенов вне базы и вне репозитория.

Файл лежит в папке данных пользователя (macOS: ~/Library/Application Support/AIVideoEditor,
Windows: %APPDATA%\\AIVideoEditor). На Unix его права ставятся 0600, то есть читает только владелец.
Токены здесь не шифруются: это защита от случайного доступа, не от злоумышленника с доступом
к учётной записи. Системная связка ключей (Keychain, Credential Manager) — отдельный шаг.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


class SecretStoreError(RuntimeError):
    pass


class SecretStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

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
        value = self._load().get(key)
        return value if isinstance(value, dict) else None

    def set(self, key: str, value: dict) -> None:
        data = self._load()
        data[key] = value
        self._save(data)

    def delete(self, key: str) -> None:
        data = self._load()
        if key in data:
            del data[key]
            self._save(data)
