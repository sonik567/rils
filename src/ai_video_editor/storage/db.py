"""SQLite: проекты, материалы, фрагменты таймлайна и настройки приложения.

Каждая запись сразу фиксируется в базе (autocommit через `with conn`),
поэтому состояние проекта сохраняется при каждом действии, а не по таймеру.
Работа с базой идёт только из главного потока.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.media import MediaInfo

SCHEMA_VERSION = 5

_SCHEMA = """
CREATE TABLE projects (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    folder          TEXT NOT NULL,
    export_settings TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE TABLE media (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    path        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    duration    REAL NOT NULL,
    width       INTEGER NOT NULL DEFAULT 0,
    height      INTEGER NOT NULL DEFAULT 0,
    fps         REAL NOT NULL DEFAULT 0,
    has_audio   INTEGER NOT NULL DEFAULT 0,
    codec       TEXT NOT NULL DEFAULT '',
    thumb_path  TEXT,
    added_at    TEXT NOT NULL,
    UNIQUE (project_id, path)
);
CREATE TABLE clips (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    media_id    INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    in_point    REAL NOT NULL,
    out_point   REAL NOT NULL
);
CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Версия 2: библиотека. Папки и записи ссылаются на файлы на диске, сами файлы не копируются и не удаляются.
_LIBRARY_SCHEMA = """
CREATE TABLE library_folders (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    parent_id   INTEGER REFERENCES library_folders(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE library_items (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    folder_id   INTEGER REFERENCES library_folders(id) ON DELETE SET NULL,
    kind        TEXT NOT NULL,
    duration    REAL NOT NULL DEFAULT 0,
    width       INTEGER NOT NULL DEFAULT 0,
    height      INTEGER NOT NULL DEFAULT 0,
    fps         REAL NOT NULL DEFAULT 0,
    has_audio   INTEGER NOT NULL DEFAULT 0,
    codec       TEXT NOT NULL DEFAULT '',
    size_bytes  INTEGER NOT NULL DEFAULT 0,
    thumb_path  TEXT,
    added_at    TEXT NOT NULL
);
"""

# Версия 3: сохранённые монтажи редактора. data — JSON модели core.timeline.Timeline.
_EDITOR_SCHEMA = """
CREATE TABLE editor_timelines (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    data        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

# Версия 4: история публикаций в YouTube и TikTok.
_PUBLISH_SCHEMA = """
CREATE TABLE publications (
    id          INTEGER PRIMARY KEY,
    platform    TEXT NOT NULL,
    file_path   TEXT NOT NULL,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    privacy     TEXT NOT NULL,
    status      TEXT NOT NULL,
    remote_id   TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

# Версия 5: несколько аккаунтов на платформу, очередь и расписание публикаций.
# Токены в таблицу не попадают: они лежат в отдельном файле с правами только для пользователя.
_ACCOUNTS_SCHEMA = """
CREATE TABLE accounts (
    id          INTEGER PRIMARY KEY,
    platform    TEXT NOT NULL,
    name        TEXT NOT NULL,
    remote_id   TEXT NOT NULL DEFAULT '',
    remote_name TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'new',
    error       TEXT NOT NULL DEFAULT '',
    checked_at  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
ALTER TABLE publications ADD COLUMN account_id INTEGER NOT NULL DEFAULT 0;
ALTER TABLE publications ADD COLUMN file_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE publications ADD COLUMN scheduled_at TEXT NOT NULL DEFAULT '';
ALTER TABLE publications ADD COLUMN batch_id TEXT NOT NULL DEFAULT '';
"""

CATEGORIES = ("source", "clip", "audio", "image")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Project:
    id: int
    name: str
    folder: str
    export_settings: ExportSettings
    updated_at: str


@dataclass(frozen=True)
class MediaRow:
    id: int
    info: MediaInfo
    thumb_path: str | None


@dataclass(frozen=True)
class ClipRow:
    id: int
    media_id: int
    position: int
    in_point: float
    out_point: float


@dataclass(frozen=True)
class LibraryFolder:
    id: int
    name: str
    parent_id: int | None


@dataclass(frozen=True)
class LibraryItem:
    id: int
    path: str
    name: str
    category: str  # source | clip | audio | image
    folder_id: int | None
    kind: str  # video | audio | image
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    codec: str
    size_bytes: int
    thumb_path: str | None
    added_at: str


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        try:
            self._migrate()
        except BaseException:
            self.conn.close()  # не оставляем открытое соединение, если база не подходит
            raise

    def close(self) -> None:
        self.conn.close()

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        # Каждая ступень добавляет всё, чего не хватает от её версии до текущей.
        steps = {
            0: _SCHEMA + _LIBRARY_SCHEMA + _EDITOR_SCHEMA + _PUBLISH_SCHEMA + _ACCOUNTS_SCHEMA,
            1: _LIBRARY_SCHEMA + _EDITOR_SCHEMA + _PUBLISH_SCHEMA + _ACCOUNTS_SCHEMA,
            2: _EDITOR_SCHEMA + _PUBLISH_SCHEMA + _ACCOUNTS_SCHEMA,
            3: _PUBLISH_SCHEMA + _ACCOUNTS_SCHEMA,
            4: _ACCOUNTS_SCHEMA,
        }
        if version in steps:
            with self.conn:
                self.conn.executescript(
                    "BEGIN;" + steps[version] + f"PRAGMA user_version = {SCHEMA_VERSION};COMMIT;"
                )
        elif version > SCHEMA_VERSION:
            raise RuntimeError("База создана более новой версией приложения")

    # Настройки приложения

    def get_setting(self, key: str, default: object = None) -> object:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        return json.loads(row["value"])

    def set_setting(self, key: str, value: object) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    # Проекты

    def create_project(self, name: str, folder: str) -> int:
        now = _now()
        settings = ExportSettings().to_dict()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO projects (name, folder, export_settings, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (name, folder, json.dumps(settings), now, now),
            )
        return int(cur.lastrowid)

    def list_projects(self) -> list[Project]:
        rows = self.conn.execute("SELECT * FROM projects ORDER BY updated_at DESC, id DESC").fetchall()
        return [self._project(r) for r in rows]

    def get_project(self, project_id: int) -> Project | None:
        row = self.conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._project(row) if row else None

    def _project(self, row: sqlite3.Row) -> Project:
        return Project(
            id=row["id"],
            name=row["name"],
            folder=row["folder"],
            export_settings=ExportSettings.from_dict(json.loads(row["export_settings"] or "{}")),
            updated_at=row["updated_at"],
        )

    def rename_project(self, project_id: int, name: str) -> None:
        self._touch_project(project_id, "name = ?", (name,))

    def set_project_folder(self, project_id: int, folder: str) -> None:
        self._touch_project(project_id, "folder = ?", (folder,))

    def set_export_settings(self, project_id: int, settings: ExportSettings) -> None:
        self._touch_project(project_id, "export_settings = ?", (json.dumps(settings.to_dict()),))

    def delete_project(self, project_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    def _touch_project(self, project_id: int, assignment: str, params: tuple) -> None:
        with self.conn:
            self.conn.execute(
                f"UPDATE projects SET {assignment}, updated_at = ? WHERE id = ?",
                (*params, _now(), project_id),
            )

    # Материалы

    def add_media(self, project_id: int, info: MediaInfo, thumb_path: str | None) -> int | None:
        """Возвращает id новой записи или None, если такой файл уже в проекте."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO media "
                "(project_id, path, kind, duration, width, height, fps, has_audio, codec, thumb_path, added_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id, info.path, info.kind, info.duration, info.width, info.height,
                    info.fps, int(info.has_audio), info.codec, thumb_path, _now(),
                ),
            )  # fmt: skip
        if cur.rowcount == 0:
            return None
        self._touch_project(project_id, "name = name", ())
        return int(cur.lastrowid)

    def list_media(self, project_id: int) -> list[MediaRow]:
        rows = self.conn.execute(
            "SELECT * FROM media WHERE project_id = ? ORDER BY added_at, id", (project_id,)
        ).fetchall()
        return [
            MediaRow(
                id=r["id"],
                info=MediaInfo(
                    path=r["path"],
                    kind=r["kind"],
                    duration=r["duration"],
                    width=r["width"],
                    height=r["height"],
                    fps=r["fps"],
                    has_audio=bool(r["has_audio"]),
                    codec=r["codec"],
                ),
                thumb_path=r["thumb_path"],
            )
            for r in rows
        ]

    def remove_media(self, media_id: int) -> None:
        """Удаляет материал и все его фрагменты в таймлайне (через ON DELETE CASCADE)."""
        with self.conn:
            self.conn.execute("DELETE FROM media WHERE id = ?", (media_id,))

    # Таймлайн

    def list_clips(self, project_id: int) -> list[ClipRow]:
        rows = self.conn.execute(
            "SELECT * FROM clips WHERE project_id = ? ORDER BY position, id", (project_id,)
        ).fetchall()
        return [
            ClipRow(r["id"], r["media_id"], r["position"], r["in_point"], r["out_point"]) for r in rows
        ]

    def add_clip(self, project_id: int, media_id: int, in_point: float, out_point: float) -> int:
        with self.conn:
            pos = self.conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM clips WHERE project_id = ?", (project_id,)
            ).fetchone()[0]
            cur = self.conn.execute(
                "INSERT INTO clips (project_id, media_id, position, in_point, out_point) VALUES (?, ?, ?, ?, ?)",
                (project_id, media_id, pos, in_point, out_point),
            )
        self._touch_project(project_id, "name = name", ())
        return int(cur.lastrowid)

    def update_clip_range(self, clip_id: int, in_point: float, out_point: float) -> None:
        with self.conn:
            self.conn.execute("UPDATE clips SET in_point = ?, out_point = ? WHERE id = ?", (in_point, out_point, clip_id))

    def remove_clip(self, clip_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))

    def move_clip(self, project_id: int, clip_id: int, step: int) -> None:
        """Меняет местами фрагмент с соседним (step = -1 или +1)."""
        clips = self.list_clips(project_id)
        index = next((i for i, c in enumerate(clips) if c.id == clip_id), None)
        if index is None or not 0 <= index + step < len(clips):
            return
        other = clips[index + step]
        current = clips[index]
        with self.conn:
            self.conn.execute("UPDATE clips SET position = ? WHERE id = ?", (other.position, current.id))
            self.conn.execute("UPDATE clips SET position = ? WHERE id = ?", (current.position, other.id))

    # Библиотека: папки и записи о файлах. Файлы на диске не копируются и не удаляются.

    def create_library_folder(self, name: str, parent_id: int | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO library_folders (name, parent_id, created_at) VALUES (?, ?, ?)",
                (name, parent_id, _now()),
            )
        return int(cur.lastrowid)

    def list_library_folders(self) -> list[LibraryFolder]:
        rows = self.conn.execute("SELECT * FROM library_folders ORDER BY name COLLATE NOCASE").fetchall()
        return [LibraryFolder(id=r["id"], name=r["name"], parent_id=r["parent_id"]) for r in rows]

    def rename_library_folder(self, folder_id: int, name: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE library_folders SET name = ? WHERE id = ?", (name, folder_id))

    def delete_library_folder(self, folder_id: int) -> None:
        """Удаляет папку. Записи из неё попадают в корень библиотеки, файлы остаются на диске."""
        with self.conn:
            self.conn.execute("DELETE FROM library_folders WHERE id = ?", (folder_id,))

    def add_library_item(
        self,
        info: MediaInfo,
        category: str,
        thumb_path: str | None = None,
        size_bytes: int = 0,
        folder_id: int | None = None,
    ) -> int | None:
        """Добавляет файл в библиотеку. Если путь уже есть, возвращает None и ничего не меняет."""
        if category not in CATEGORIES:
            raise ValueError(f"Неизвестная категория: {category}")
        name = Path(info.path).name
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO library_items (path, name, category, folder_id, kind, duration, width, "
                "height, fps, has_audio, codec, size_bytes, thumb_path, added_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (info.path, name, category, folder_id, info.kind, info.duration, info.width, info.height,
                 info.fps, int(info.has_audio), info.codec, size_bytes, thumb_path, _now()),
            )
        return int(cur.lastrowid) if cur.rowcount else None

    def library_item_exists(self, path: str) -> bool:
        return self.conn.execute("SELECT 1 FROM library_items WHERE path = ?", (path,)).fetchone() is not None

    def list_library(
        self,
        folder_id: int | None = None,
        category: str | None = None,
        search: str = "",
        sort: str = "added",
    ) -> list[LibraryItem]:
        """folder_id: None — все папки, 0 — только без папки, иначе id папки."""
        where: list[str] = []
        params: list[object] = []
        if folder_id is not None:
            if folder_id == 0:
                where.append("folder_id IS NULL")
            else:
                where.append("folder_id = ?")
                params.append(folder_id)
        if category:
            where.append("category = ?")
            params.append(category)
        if search.strip():
            where.append("name LIKE ? ESCAPE '\\'")
            escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        order = {
            "name": "name COLLATE NOCASE",
            "added": "added_at DESC, id DESC",
            "duration": "duration DESC",
            "size": "size_bytes DESC",
        }.get(sort, "added_at DESC, id DESC")
        sql = "SELECT * FROM library_items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order}"
        return [self._library_item(r) for r in self.conn.execute(sql, params).fetchall()]

    def get_library_item(self, item_id: int) -> LibraryItem | None:
        row = self.conn.execute("SELECT * FROM library_items WHERE id = ?", (item_id,)).fetchone()
        return self._library_item(row) if row else None

    def _library_item(self, row: sqlite3.Row) -> LibraryItem:
        return LibraryItem(
            id=row["id"],
            path=row["path"],
            name=row["name"],
            category=row["category"],
            folder_id=row["folder_id"],
            kind=row["kind"],
            duration=row["duration"],
            width=row["width"],
            height=row["height"],
            fps=row["fps"],
            has_audio=bool(row["has_audio"]),
            codec=row["codec"],
            size_bytes=row["size_bytes"],
            thumb_path=row["thumb_path"],
            added_at=row["added_at"],
        )

    def rename_library_item(self, item_id: int, name: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE library_items SET name = ? WHERE id = ?", (name, item_id))

    def move_library_item(self, item_id: int, folder_id: int | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE library_items SET folder_id = ? WHERE id = ?", (folder_id, item_id))

    def remove_library_item(self, item_id: int) -> None:
        """Убирает запись из библиотеки. Файл на диске не трогает."""
        with self.conn:
            self.conn.execute("DELETE FROM library_items WHERE id = ?", (item_id,))

    # Монтажи редактора

    def save_timeline(self, name: str, data: str, timeline_id: int | None = None) -> int:
        now = _now()
        with self.conn:
            if timeline_id is None:
                cur = self.conn.execute(
                    "INSERT INTO editor_timelines (name, data, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (name, data, now, now),
                )
                return int(cur.lastrowid)
            self.conn.execute(
                "UPDATE editor_timelines SET name = ?, data = ?, updated_at = ? WHERE id = ?",
                (name, data, now, timeline_id),
            )
            return timeline_id

    def list_timelines(self) -> list[tuple[int, str, str]]:
        """(id, название, время изменения) — новые сверху."""
        rows = self.conn.execute(
            "SELECT id, name, updated_at FROM editor_timelines ORDER BY updated_at DESC, id DESC"
        ).fetchall()
        return [(r["id"], r["name"], r["updated_at"]) for r in rows]

    def get_timeline(self, timeline_id: int) -> tuple[str, str] | None:
        row = self.conn.execute("SELECT name, data FROM editor_timelines WHERE id = ?", (timeline_id,)).fetchone()
        return (row["name"], row["data"]) if row else None

    def delete_setting(self, key: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    # Аккаунты

    def list_accounts(self, platform: str | None = None) -> list[sqlite3.Row]:
        if platform is None:
            return self.conn.execute("SELECT * FROM accounts ORDER BY platform, id").fetchall()
        return self.conn.execute("SELECT * FROM accounts WHERE platform = ? ORDER BY id", (platform,)).fetchall()

    def get_account(self, account_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()

    def insert_account(self, platform: str, name: str) -> int:
        now = _now()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO accounts (platform, name, status, created_at, updated_at) VALUES (?, ?, 'new', ?, ?)",
                (platform, name, now, now),
            )
        return int(cur.lastrowid)

    def update_account(self, account_id: int, **fields: object) -> None:
        allowed = {"name", "remote_id", "remote_name", "status", "error", "checked_at"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Нельзя менять поля аккаунта: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        with self.conn:
            self.conn.execute(
                f"UPDATE accounts SET {assignments}, updated_at = ? WHERE id = ?",
                (*fields.values(), _now(), account_id),
            )

    def delete_account(self, account_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))

    def delete_timeline(self, timeline_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM editor_timelines WHERE id = ?", (timeline_id,))

    # История публикаций

    def add_publication(
        self,
        platform: str,
        file_path: str,
        title: str,
        description: str,
        privacy: str,
        account_id: int = 0,
        file_hash: str = "",
        scheduled_at: str = "",
        batch_id: str = "",
        status: str = "queued",
    ) -> int:
        now = _now()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO publications (platform, file_path, title, description, privacy, status, account_id, "
                "file_hash, scheduled_at, batch_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (platform, file_path, title, description, privacy, status, account_id, file_hash,
                 scheduled_at, batch_id, now, now),
            )
        return int(cur.lastrowid)

    def update_publication(self, publication_id: int, **fields: object) -> None:
        allowed = {"status", "remote_id", "error", "attempts", "privacy", "title", "description",
                   "account_id", "scheduled_at"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Нельзя менять поля: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        with self.conn:
            self.conn.execute(
                f"UPDATE publications SET {assignments}, updated_at = ? WHERE id = ?",
                (*fields.values(), _now(), publication_id),
            )

    def find_publication_by_hash(self, account_id: int, file_hash: str) -> sqlite3.Row | None:
        """Уже отправленный на этот аккаунт файл с тем же содержимым (для защиты от повторной загрузки)."""
        return self.conn.execute(
            "SELECT * FROM publications WHERE account_id = ? AND file_hash = ? AND status IN ('published', 'processing') "
            "ORDER BY id DESC LIMIT 1",
            (account_id, file_hash),
        ).fetchone()

    def list_publications(self, limit: int = 200) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM publications ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()

    def get_publication(self, publication_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM publications WHERE id = ?", (publication_id,)).fetchone()
