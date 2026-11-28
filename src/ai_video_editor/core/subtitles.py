"""Субтитры для роликов: пословная синхронизация, подсветка и ручные правки.

Тайминги берутся из того же транскрипта, что и моменты (word-level timestamps
faster-whisper, сохранённые в transcript.json). Сборку ASS делает движок
(engine.subtitles.build_ass), здесь — настройки, пресеты, выбор слов клипа и
ручные правки. Ничего не распознаётся заново.

Синхронизация: слова хранят абсолютное время в исходном видео, а клип рендерится
из того же исходного времени, поэтому субтитры совпадают с речью без сдвига.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

WordList = List[Dict[str, Any]]

TEXT_COLORS: Dict[str, str] = {
    "Белый": "#FFFFFF",
    "Чёрный": "#000000",
    "Жёлтый": "#FFE24A",
}
POSITIONS: Dict[str, str] = {"bottom": "Внизу", "middle": "По центру", "top": "Вверху"}
SPEEDS: Dict[str, str] = {"calm": "Спокойно", "normal": "Обычно", "fast": "Быстро"}


@dataclass(frozen=True)
class SubtitleStyle:
    enabled: bool = True
    preset: str = "classic"
    font: str = "montserrat"
    size: int = 118
    text_color: str = "#FFFFFF"
    highlight: str = "yellow"
    outline: int = 7
    outline_color: str = "#000000"
    shadow: int = 3
    position: str = "bottom"
    offset: int = 0
    uppercase: bool = True
    speed: str = "normal"

    def validate(self) -> None:
        if not 60 <= self.size <= 200:
            raise ValueError("Размер субтитров: от 60 до 200")
        if not 0 <= self.outline <= 20 or not 0 <= self.shadow <= 10:
            raise ValueError("Обводка 0–20, тень 0–10")
        if self.position not in POSITIONS:
            raise ValueError(f"Неизвестное положение: {self.position}")
        if self.speed not in SPEEDS:
            raise ValueError(f"Неизвестный темп: {self.speed}")


# Пресеты комбинируют параметры, которые движок уже умеет. Значения подобраны по
# типичным форматам Shorts/Reels/TikTok; визуально их нужно проверить на реальном видео.
PRESETS: Dict[str, Dict[str, Any]] = {
    "classic": {
        "label": "Классические белые",
        "values": dict(size=96, text_color="#FFFFFF", highlight="yellow", outline=5, shadow=2,
                       uppercase=False, speed="normal"),
    },
    "big_dynamic": {
        "label": "Крупные динамические",
        "values": dict(size=130, text_color="#FFFFFF", highlight="yellow", outline=7, shadow=3,
                       uppercase=True, speed="fast"),
    },
    "word_highlight": {
        "label": "Подсветка каждого слова",
        "values": dict(size=118, text_color="#FFFFFF", highlight="mint", outline=6, shadow=2,
                       uppercase=True, speed="fast"),
    },
    "contrast": {
        "label": "Контрастные с обводкой",
        "values": dict(size=110, text_color="#FFFFFF", highlight="pink", outline=12, shadow=0,
                       uppercase=True, speed="normal"),
    },
    "gaming": {
        "label": "Игровые и развлекательные",
        "values": dict(size=112, text_color="#FFFFFF", highlight="lime", outline=9, shadow=4,
                       uppercase=True, speed="fast"),
    },
}


def preset_style(key: str, enabled: bool = True) -> SubtitleStyle:
    if key not in PRESETS:
        raise ValueError(f"Неизвестный пресет: {key}")
    return replace(SubtitleStyle(preset=key, enabled=enabled), **PRESETS[key]["values"])


def clip_words(segments: Sequence[Dict[str, Any]], start: float, end: float) -> WordList:
    """Слова, которые звучат в окне [start, end], с абсолютными таймкодами.

    Если у сегмента нет пословных меток, движок уже разложил текст по времени при
    распознавании (см. transcribe._segment_payload), поэтому пустой список означает
    только отсутствие речи в окне.
    """
    words: WordList = []
    for seg in segments:
        for word in seg.get("words") or []:
            try:
                w_start, w_end = float(word["start"]), float(word["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if w_end <= start or w_start >= end:
                continue
            token = str(word.get("word", "")).strip()
            if token:
                words.append({"word": token, "start": w_start, "end": max(w_end, w_start + 0.05)})
    words.sort(key=lambda w: w["start"])
    return words


def _edits_path(workdir: Path) -> Path:
    return workdir / "word_edits.json"


def _moment_key(start: float, end: float) -> str:
    return f"{start:.3f}-{end:.3f}"


def load_word_edits(workdir: Path) -> Dict[str, WordList]:
    path = _edits_path(workdir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_word_edits(workdir: Path, edits: Dict[str, WordList]) -> None:
    workdir.mkdir(parents=True, exist_ok=True)
    tmp = _edits_path(workdir).with_suffix(".tmp")
    tmp.write_text(json.dumps(edits, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_edits_path(workdir))


def validate_words(words: WordList, start: float, end: float) -> WordList:
    """Проверка ручных правок: тайминги внутри окна, по порядку, не пустые слова."""
    cleaned: WordList = []
    last = start
    for item in words:
        token = str(item.get("word", "")).strip()
        if not token:
            continue
        w_start, w_end = float(item["start"]), float(item["end"])
        if w_end <= w_start:
            raise ValueError(f"«{token}»: конец должен быть позже начала")
        if w_start < start - 1e-3 or w_end > end + 1e-3:
            raise ValueError(f"«{token}»: время вне фрагмента {start:.2f}–{end:.2f} с")
        if w_start < last - 1e-3:
            raise ValueError(f"«{token}»: слово идёт раньше предыдущего")
        cleaned.append({"word": token, "start": round(w_start, 3), "end": round(w_end, 3)})
        last = w_end
    return cleaned


def words_for_moment(segments: Sequence[Dict[str, Any]], start: float, end: float,
                     edits: Dict[str, WordList]) -> WordList:
    """Ручная версия слов, если пользователь её сохранял, иначе — из транскрипта."""
    key = _moment_key(start, end)
    if key in edits:
        return [dict(w) for w in edits[key]]
    return clip_words(segments, start, end)


def set_moment_words(edits: Dict[str, WordList], start: float, end: float, words: WordList) -> Dict[str, WordList]:
    updated = dict(edits)
    updated[_moment_key(start, end)] = validate_words(words, start, end)
    return updated


def reset_moment_words(edits: Dict[str, WordList], start: float, end: float) -> Dict[str, WordList]:
    updated = dict(edits)
    updated.pop(_moment_key(start, end), None)
    return updated


def build_clip_ass(words: WordList, clip_start: float, clip_end: float,
                   style: SubtitleStyle, hook: str = "") -> Optional[str]:
    """Текст ASS для клипа или None, если в окне нет речи."""
    style.validate()
    if not style.enabled or not words:
        return None
    from ai_video_editor.engine import subtitles as engine_subtitles

    ass = engine_subtitles.build_ass(
        words, clip_start, clip_end,
        hook=hook, accent=style.highlight, uppercase=style.uppercase, show_hook=False,
        sub_size=style.size, font=style.font, position=style.position, offset=style.offset,
        speed=style.speed, text_color=style.text_color, outline=style.outline,
        shadow=style.shadow, outline_color=style.outline_color,
    )
    if "Dialogue: 0," not in ass:
        return None
    return ass


def style_to_dict(style: SubtitleStyle) -> Dict[str, Any]:
    return asdict(style)
