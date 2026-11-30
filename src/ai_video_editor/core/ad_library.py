"""Постоянная библиотека рекламных шаблонов.

Материал добавляется один раз: файл копируется в папку Rils (не остаётся в проекте), а запись
попадает в индекс index.json. Шаблоны доступны после перезапуска и в любых проектах.

Удаление шаблона не трогает уже готовые ролики: они отрендерены и хранят свою картинку и звук.
Проект, который ссылался на удалённый шаблон, получает понятное сообщение, а не падает.
"""
from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from ai_video_editor.core.media import MediaError, probe

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
ANIMATED_EXTENSIONS = (".gif",)


class AdLibraryError(RuntimeError):
    pass


@dataclass
class AdTemplate:
    id: str
    name: str
    kind: str  # "image" | "video" | "animated"
    file: str  # путь внутри библиотеки
    duration: float  # для картинки и GIF 0 — длительность задаётся в настройках
    width: int
    height: int
    added: str  # дата добавления, ISO


class AdLibrary:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.files_dir = self.root / "files"
        self.index_path = self.root / "index.json"
        self.files_dir.mkdir(parents=True, exist_ok=True)

    # Индекс ------------------------------------------------------------------

    def _load(self) -> list[AdTemplate]:
        if not self.index_path.exists():
            return []
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            return [AdTemplate(**item) for item in raw]
        except (OSError, ValueError, TypeError) as exc:
            # Испорченный индекс не должен закрывать приложение: сохраняем копию и начинаем заново.
            backup = self.index_path.with_suffix(".broken.json")
            shutil.copy(self.index_path, backup)
            raise AdLibraryError(f"Индекс библиотеки повреждён, его копия: {backup.name} ({exc})") from exc

    def _save(self, items: list[AdTemplate]) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(t) for t in items], ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    # Чтение --------------------------------------------------------------------

    def list(self) -> list[AdTemplate]:
        return sorted(self._load(), key=lambda t: t.added, reverse=True)

    def get(self, template_id: str) -> Optional[AdTemplate]:
        return next((t for t in self._load() if t.id == template_id), None)

    def path_of(self, template_id: str) -> Optional[Path]:
        item = self.get(template_id)
        if item is None or not Path(item.file).exists():
            return None
        return Path(item.file)

    # Изменение -----------------------------------------------------------------

    def add(self, source: Path, ffprobe: str, name: str | None = None) -> AdTemplate:
        source = Path(source)
        if not source.exists():
            raise AdLibraryError(f"Файл не найден: {source.name}")
        suffix = source.suffix.lower()
        allowed = IMAGE_EXTENSIONS + VIDEO_EXTENSIONS + ANIMATED_EXTENSIONS
        if suffix not in allowed:
            raise AdLibraryError(f"Формат {suffix or '?'} не подходит для рекламы")
        kind = "animated" if suffix in ANIMATED_EXTENSIONS else ("image" if suffix in IMAGE_EXTENSIONS else "video")
        try:
            info = probe(source, ffprobe)
        except MediaError as exc:
            raise AdLibraryError(f"Не удалось прочитать файл: {exc}") from exc
        template_id = uuid.uuid4().hex[:12]
        target = self.files_dir / f"{template_id}{suffix}"
        shutil.copy2(source, target)
        item = AdTemplate(
            id=template_id,
            name=(name or source.stem).strip() or source.stem,
            kind=kind,
            file=str(target),
            duration=float(info.duration) if kind == "video" else 0.0,
            width=int(info.width),
            height=int(info.height),
            added=datetime.now().isoformat(timespec="seconds"),
        )
        items = self._load()
        items.append(item)
        self._save(items)
        return item

    def rename(self, template_id: str, name: str) -> None:
        name = name.strip()
        if not name:
            raise AdLibraryError("Название не может быть пустым")
        items = self._load()
        for item in items:
            if item.id == template_id:
                item.name = name
                self._save(items)
                return
        raise AdLibraryError("Шаблон не найден")

    def duplicate(self, template_id: str) -> AdTemplate:
        original = self.get(template_id)
        if original is None or not Path(original.file).exists():
            raise AdLibraryError("Шаблон не найден")
        new_id = uuid.uuid4().hex[:12]
        suffix = Path(original.file).suffix
        target = self.files_dir / f"{new_id}{suffix}"
        shutil.copy2(original.file, target)
        copy = AdTemplate(**{**asdict(original), "id": new_id, "file": str(target),
                             "name": f"{original.name} (копия)",
                             "added": datetime.now().isoformat(timespec="seconds")})
        items = self._load()
        items.append(copy)
        self._save(items)
        return copy

    def delete(self, template_id: str) -> None:
        items = self._load()
        keep = [t for t in items if t.id != template_id]
        if len(keep) == len(items):
            raise AdLibraryError("Шаблон не найден")
        for item in items:
            if item.id == template_id:
                Path(item.file).unlink(missing_ok=True)
        self._save(keep)
