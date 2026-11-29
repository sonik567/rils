"""Хранилище рекламных шаблонов и правило выбора для каждого создания ролика.

Шаблоны лежат в настройках базы (ключ ad_templates) вместе с именем шаблона по умолчанию.
Выбор при создании ролика: NONE — без рекламы, DEFAULT — шаблон по умолчанию (если задан),
иначе имя конкретного шаблона. Исходные видео никогда не меняются: слои накладываются при сборке.
"""
from __future__ import annotations

from ai_video_editor.core.overlay import OverlayError, OverlayTemplate
from ai_video_editor.storage.db import Database

TEMPLATES_KEY = "ad_templates"
DEFAULT_KEY = "ad_default_template"
NONE = "none"
DEFAULT = "default"
MAX_TEMPLATES = 50


class AdTemplateError(ValueError):
    pass


class AdTemplateStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def list(self) -> list[OverlayTemplate]:
        out: list[OverlayTemplate] = []
        for item in self.db.get_setting(TEMPLATES_KEY, []) or []:
            try:
                out.append(OverlayTemplate.from_dict(item))
            except (OverlayError, TypeError, ValueError):
                continue  # испорченную запись пропускаем, остальные остаются доступны
        return out

    def get(self, name: str) -> OverlayTemplate | None:
        return next((t for t in self.list() if t.name == name), None)

    def save(self, template: OverlayTemplate) -> None:
        try:
            template.validate()
        except OverlayError as exc:
            raise AdTemplateError(str(exc)) from exc
        items = [t for t in self.list() if t.name != template.name]
        if len(items) >= MAX_TEMPLATES:
            raise AdTemplateError(f"Не больше {MAX_TEMPLATES} шаблонов")
        items.append(template)
        self.db.set_setting(TEMPLATES_KEY, [t.to_dict() for t in items])

    def delete(self, name: str) -> None:
        items = [t for t in self.list() if t.name != name]
        self.db.set_setting(TEMPLATES_KEY, [t.to_dict() for t in items])
        if self.default_name() == name:
            self.set_default(None)

    def default_name(self) -> str:
        name = self.db.get_setting(DEFAULT_KEY, "") or ""
        return name if self.get(name) is not None else ""

    def set_default(self, name: str | None) -> None:
        if name and self.get(name) is None:
            raise AdTemplateError(f"Шаблона «{name}» нет")
        self.db.set_setting(DEFAULT_KEY, name or "")

    def resolve(self, choice: str) -> OverlayTemplate | None:
        """Что накладывать по выбору: None — ничего; иначе шаблон."""
        if not choice or choice == NONE:
            return None
        if choice == DEFAULT:
            name = self.default_name()
            return self.get(name) if name else None
        template = self.get(choice)
        if template is None:
            raise AdTemplateError(f"Шаблон «{choice}» не найден. Выберите другой или «без рекламы».")
        return template

    def choices(self) -> list[tuple[str, str]]:
        """Варианты для выпадающего списка: (ключ, подпись)."""
        default = self.default_name()
        out = [(NONE, "Без рекламы")]
        out.append((DEFAULT, f"По умолчанию: {default}" if default else "По умолчанию (не задан)"))
        out.extend((t.name, t.name) for t in self.list())
        return out
