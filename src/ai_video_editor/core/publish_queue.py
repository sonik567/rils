"""Очередь массовой и запланированной публикации.

Очередь хранится в таблице publications (статусы: queued, scheduled, processing, paused,
published, failed, cancelled). Здесь только чистая логика: план заданий, защита от повторной
загрузки по хешу файла, шаблоны заголовков, выбор следующего задания. Сеть и база — в UI.

Статусы:
- scheduled: время публикации ещё не наступило. Переходит в queued, когда время пришло.
- queued: ждёт своей очереди. Пауза очереди останавливает выбор новых заданий.
- processing: идёт отправка. Отмена у идущей отправки работает через флаг отмены.
- failed: ошибка, можно повторить вручную. cancelled: отменено пользователем.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

ACTIVE_STATUSES = ("queued", "scheduled", "processing", "paused")
FINISHED_STATUSES = ("published", "failed", "cancelled", "missed")
# Запланированное время, которое прошло, пока приложение было закрыто. Дольше этого срока
# публикация не выполняется сама: её помечаем «пропущено», чтобы пользователь решил сам.
MISSED_AFTER = timedelta(hours=1)
MAX_TITLE = 100
TEMPLATE_PLACEHOLDERS = ("{name}", "{n}")


class QueueError(ValueError):
    pass


def file_sha256(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def render_text(template: str, stem: str, index: int) -> str:
    """Подставляет {name} (имя файла без расширения) и {n} (номер в пакете, с 1)."""
    return template.replace("{name}", stem).replace("{n}", str(index)).strip()


def render_title(template: str, stem: str, index: int) -> str:
    title = render_text(template or "{name}", stem, index)
    return (title or stem)[:MAX_TITLE]


def parse_when(value: str) -> datetime | None:
    """Время из строки ISO (локальное). Пустая строка — публиковать сразу."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise QueueError(f"Не понятно время публикации: {value}") from exc


def is_due(scheduled_at: str, now: datetime) -> bool:
    when = parse_when(scheduled_at)
    return when is None or when <= now


@dataclass(frozen=True)
class PublishSettings:
    title_template: str = "{name}"
    description_template: str = ""
    youtube_privacy: str = "private"
    tiktok_privacy: str = "SELF_ONLY"
    scheduled_at: str = ""  # пусто — сразу в очередь


@dataclass
class PlannedJob:
    clip_path: str
    account_id: int
    platform: str
    title: str
    description: str
    privacy: str
    file_hash: str
    scheduled_at: str
    status: str
    duplicate_of: int = 0  # id уже отправленной публикации с тем же файлом на этот аккаунт
    notes: list[str] = field(default_factory=list)


def youtube_description(text: str) -> str:
    """Для Shorts нужна метка #Shorts. Добавляем её один раз."""
    return text if "#Shorts" in text else (text + "\n#Shorts").strip()


def plan_jobs(
    clips: Sequence[Path],
    accounts: Iterable[object],
    settings: PublishSettings,
    now: datetime,
    find_duplicate: Callable[[int, str], Mapping | None],
    hash_fn: Callable[[Path], str] = file_sha256,
) -> tuple[list[PlannedJob], str]:
    """План пакета: каждый ролик на каждый выбранный аккаунт.

    Возвращает (задания, batch_id). Дубликаты не отбрасываются молча: они попадают в список
    с duplicate_of, а UI решает, что с ними делать (обычно пропустить и показать пользователю).
    """
    when = parse_when(settings.scheduled_at)
    status = "scheduled" if when is not None and when > now else "queued"
    jobs: list[PlannedJob] = []
    for index, clip in enumerate(clips, start=1):
        clip = Path(clip)
        if not clip.exists():
            raise QueueError(f"Файл не найден: {clip}")
        digest = hash_fn(clip)
        stem = clip.stem
        for account in accounts:
            platform = account.platform  # type: ignore[attr-defined]
            if platform == "youtube":
                text = youtube_description(render_text(settings.description_template, stem, index))
                privacy = settings.youtube_privacy
            else:
                text = render_text(settings.description_template, stem, index)
                privacy = settings.tiktok_privacy
            duplicate = find_duplicate(account.id, digest)  # type: ignore[attr-defined]
            jobs.append(PlannedJob(
                clip_path=str(clip),
                account_id=account.id,  # type: ignore[attr-defined]
                platform=platform,
                title=render_title(settings.title_template, stem, index),
                description=text,
                privacy=privacy,
                file_hash=digest,
                scheduled_at=settings.scheduled_at,
                status=status,
                duplicate_of=int(duplicate["id"]) if duplicate else 0,
            ))
    return jobs, uuid.uuid4().hex[:12]


def pick_next(rows: Sequence[Mapping], now: datetime, paused: bool) -> Mapping | None:
    """Следующее задание для отправки: самое раннее queued (или scheduled, время которого наступило).

    Пауза очереди не даёт взять новое задание; уже идущая отправка не прерывается.
    """
    if paused:
        return None
    ready = []
    for row in rows:
        status = row["status"]
        if status == "queued" or (status == "scheduled" and is_due(row["scheduled_at"], now)):
            ready.append(row)
    if not ready:
        return None
    ready.sort(key=lambda r: (r["created_at"], int(r["id"])))
    return ready[0]


def can_cancel(status: str) -> bool:
    return status in ("queued", "scheduled", "paused")


def can_retry(status: str) -> bool:
    return status in ("failed", "cancelled", "missed")


def pending_work(rows: Sequence[Mapping]) -> int:
    """Сколько заданий ещё не выполнено или выполняется: для предупреждения при закрытии."""
    return sum(1 for row in rows if row["status"] in ACTIVE_STATUSES)


def startup_plan(rows: Sequence[Mapping], now: datetime) -> dict[int, str]:
    """Что сделать с запланированными заданиями после запуска: {id: новый статус}.

    Время наступило недавно (не дольше MISSED_AFTER) — задание переходит в очередь и уйдёт сейчас.
    Время прошло давно — статус «missed». Очередь и сами задания не удаляются.
    """
    changes: dict[int, str] = {}
    for row in rows:
        if row["status"] != "scheduled":
            continue
        when = parse_when(row["scheduled_at"])
        if when is not None and when > now:
            continue
        if when is None or now - when <= MISSED_AFTER:  # без времени считаем наступившим, как is_due
            changes[int(row["id"])] = "queued"
        else:
            changes[int(row["id"])] = "missed"
    return changes
