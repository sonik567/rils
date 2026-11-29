"""Перевод субтитров: текст речи переводится на другой язык, тайминги сохраняются.

Как работает:
- Берётся транскрипт (сегменты с временем и, если есть, пословными метками).
- Текст каждого сегмента переводится переводчиком (по умолчанию Argos Translate, офлайн после установки
  языковой пары).
- Переведённые слова распределяются по времени сегмента равномерно. Это приближение: точного
  соответствия слов между языками нет, поэтому подсветка по словам у переведённых субтитров грубее.

Переводчик подменяется в тестах. Пакет argostranslate не входит в обязательные зависимости: без него
перевод просто выключен, а пользователю показывается понятная подсказка.
"""
from __future__ import annotations

from typing import Any, Protocol, Sequence

# Языки, которые предлагает интерфейс. Коды совпадают с кодами распознавания речи.
TARGET_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("ru", "Русский"),
    ("en", "Английский"),
    ("es", "Испанский"),
    ("de", "Немецкий"),
    ("fr", "Французский"),
    ("it", "Итальянский"),
    ("pt", "Португальский"),
    ("tr", "Турецкий"),
    ("uk", "Украинский"),
    ("ar", "Арабский"),
    ("zh", "Китайский"),
    ("ja", "Японский"),
)


class TranslateError(RuntimeError):
    pass


class Translator(Protocol):
    def translate(self, texts: Sequence[str], source: str, target: str) -> list[str]:
        """Переводит строки по порядку. Пустая строка остаётся пустой."""


def language_name(code: str) -> str:
    for key, name in TARGET_LANGUAGES:
        if key == code:
            return name
    return code


def spread_words(text: str, start: float, end: float) -> list[dict[str, Any]]:
    """Слова текста равномерно внутри [start, end]. Пустой текст или нулевая длина — без слов."""
    tokens = text.split()
    if not tokens or end <= start:
        return []
    step = (end - start) / len(tokens)
    return [
        {"word": token, "start": round(start + index * step, 3), "end": round(start + (index + 1) * step, 3)}
        for index, token in enumerate(tokens)
    ]


def translate_segments(
    segments: Sequence[dict[str, Any]],
    translator: Translator,
    source: str,
    target: str,
) -> list[dict[str, Any]]:
    """Сегменты на языке target с теми же временными границами."""
    if source == target:
        return [dict(seg) for seg in segments]
    texts = [str(seg.get("text", "")).strip() for seg in segments]
    translated = translator.translate(texts, source, target)
    if len(translated) != len(segments):
        raise TranslateError("Переводчик вернул другое число фраз")
    result: list[dict[str, Any]] = []
    for seg, text in zip(segments, translated):
        start = float(seg["start"])
        end = float(seg["end"])
        result.append({"start": start, "end": end, "text": text, "words": spread_words(text, start, end)})
    return result


class ArgosTranslator:
    """Офлайн-перевод через Argos Translate. Языковая пара ставится один раз (нужен интернет)."""

    def __init__(self) -> None:
        try:
            import argostranslate.package as package
            import argostranslate.translate as translate
        except ImportError as exc:
            raise TranslateError(
                "Для перевода субтитров нужен пакет argostranslate. Установите его и повторите."
            ) from exc
        self._package = package
        self._translate = translate

    def has_pair(self, source: str, target: str) -> bool:
        languages = {lang.code: lang for lang in self._translate.get_installed_languages()}
        src, dst = languages.get(source), languages.get(target)
        return bool(src and dst and src.get_translation(dst))

    def install_pair(self, source: str, target: str) -> None:
        self._package.update_package_index()
        for pkg in self._package.get_available_packages():
            if pkg.from_code == source and pkg.to_code == target:
                self._package.install_from_path(pkg.download())
                return
        raise TranslateError(f"Для пары {source} → {target} нет готового пакета языков")

    def translate(self, texts: Sequence[str], source: str, target: str) -> list[str]:
        if not self.has_pair(source, target):
            raise TranslateError(
                f"Языковая пара {language_name(source)} → {language_name(target)} не установлена. "
                "Установите её (нужен интернет один раз)."
            )
        return [self._translate.translate(text, source, target) if text else "" for text in texts]
