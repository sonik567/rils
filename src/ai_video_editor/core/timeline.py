"""Модель монтажа: последовательность фрагментов из разных файлов.

Чистая логика без Qt: разрезание, удаление, обрезка, перестановка, пересчёт
общего времени и сохранение в JSON. Экспорт использует тот же core.export.export,
что и страница «Создание видео», поэтому форматы совпадают.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

from ai_video_editor.core.export import FOCUS_OPTIONS, Segment

MIN_SEGMENT = 0.1  # секунд; короче фрагмент не получается


class TimelineError(ValueError):
    pass


@dataclass
class TimelineItem:
    path: str
    kind: str  # "video" | "image"
    start: float  # начало в исходном файле, секунды
    end: float  # конец в исходном файле, секунды
    has_audio: bool = False
    name: str = ""
    source_duration: float = 0.0  # длина исходного файла, нужна для проверки границ
    # center | left | right | top | bottom | face (отслеживание лица при экспорте)
    framing: str = "center"

    @property
    def length(self) -> float:
        return self.end - self.start

    def validate(self) -> None:
        if self.framing not in FOCUS_OPTIONS + ("face",):
            raise TimelineError(f"Неизвестное кадрирование: {self.framing}")
        if self.start < 0:
            raise TimelineError("Начало фрагмента не может быть отрицательным")
        if self.source_duration and self.end > self.source_duration + 1e-6:
            raise TimelineError("Конец фрагмента выходит за пределы исходного файла")
        if self.length < MIN_SEGMENT:
            raise TimelineError(f"Фрагмент короче {MIN_SEGMENT} с")


@dataclass
class Timeline:
    items: list[TimelineItem] = field(default_factory=list)

    # Чтение

    @property
    def duration(self) -> float:
        return sum(item.length for item in self.items)

    def starts(self) -> list[float]:
        """Начало каждого фрагмента на общей шкале монтажа."""
        out: list[float] = []
        t = 0.0
        for item in self.items:
            out.append(t)
            t += item.length
        return out

    def locate(self, t: float) -> tuple[int, float] | None:
        """Какой фрагмент виден в момент t общей шкалы и смещение внутри него."""
        if not self.items:
            return None
        t = max(0.0, t)
        acc = 0.0
        for index, item in enumerate(self.items):
            if t < acc + item.length or index == len(self.items) - 1:
                offset = min(max(0.0, t - acc), item.length)
                return index, offset
            acc += item.length
        return None

    def to_segments(self, crop_paths: dict[int, dict] | None = None) -> list[Segment]:
        """crop_paths: кривые отслеживания лица по индексу фрагмента (для framing == face)."""
        crop_paths = crop_paths or {}
        out: list[Segment] = []
        for index, item in enumerate(self.items):
            focus = "center" if item.framing == "face" else item.framing
            out.append(Segment(path=item.path, kind=item.kind, start=item.start, end=item.end,
                               has_audio=item.has_audio, focus=focus, crop_path=crop_paths.get(index)))
        return out

    # Правка

    def add(self, item: TimelineItem, index: int | None = None) -> None:
        item.validate()
        if index is None:
            self.items.append(item)
        else:
            self.items.insert(index, item)

    def split_at(self, t: float) -> tuple[int, int]:
        """Разрезает фрагмент в момент общей шкалы. Возвращает индексы двух частей.

        Если разрез попадает в край фрагмента или слишком близко к нему, бросает TimelineError.
        """
        located = self.locate(t)
        if located is None:
            raise TimelineError("Монтаж пуст")
        index, offset = located
        item = self.items[index]
        if offset < MIN_SEGMENT or item.length - offset < MIN_SEGMENT:
            raise TimelineError("Разрез слишком близко к краю фрагмента")
        cut = item.start + offset
        left = TimelineItem(item.path, item.kind, item.start, cut, item.has_audio, item.name, item.source_duration)
        right = TimelineItem(item.path, item.kind, cut, item.end, item.has_audio, item.name, item.source_duration)
        self.items[index:index + 1] = [left, right]
        return index, index + 1

    def replace(self, index: int, items: list["TimelineItem"]) -> None:
        """Заменяет один фрагмент несколькими (например, после удаления пауз)."""
        self._check_index(index)
        for item in items:
            item.validate()
        self.items[index:index + 1] = items

    def delete(self, index: int) -> None:
        self._check_index(index)
        del self.items[index]

    def move(self, index: int, step: int) -> None:
        self._check_index(index)
        target = index + step
        if not 0 <= target < len(self.items):
            return
        self.items[index], self.items[target] = self.items[target], self.items[index]

    def set_start(self, index: int, value: float) -> None:
        self._check_index(index)
        item = self.items[index]
        candidate = TimelineItem(**{**asdict(item), "start": value})
        candidate.validate()
        item.start = value

    def set_end(self, index: int, value: float) -> None:
        self._check_index(index)
        item = self.items[index]
        candidate = TimelineItem(**{**asdict(item), "end": value})
        candidate.validate()
        item.end = value

    def _check_index(self, index: int) -> None:
        if not 0 <= index < len(self.items):
            raise TimelineError("Нет такого фрагмента")

    # Сохранение

    def to_json(self) -> str:
        return json.dumps({"version": 1, "items": [asdict(i) for i in self.items]}, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "Timeline":
        data = json.loads(text or "{}")
        items = [TimelineItem(**raw) for raw in data.get("items", [])]
        return cls(items=items)

