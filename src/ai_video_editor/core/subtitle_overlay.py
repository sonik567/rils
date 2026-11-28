"""Субтитры без libass: кадры Pillow + наложение ffmpeg.

Запасной путь для сборок ffmpeg без фильтра `ass` (на части Mac его нет ни в
встроенной сборке, ни в Homebrew). Результат тот же: пословная подсветка, тот же
шрифт, размер, положение, обводка и тень, а реплики делятся тем же кодом, что и в ASS.

Как это работает:
1. Для каждого момента произнесения слова строится состояние: какие слова уже
   подсвечены. Состояние — PNG на весь кадр с прозрачностью.
2. Состояния склеиваются concat-списком по длительностям (тайминги слов).
3. Видео рендерится движком без субтитров, затем ffmpeg накладывает слой overlay.
Тайминги абсолютные, как и в ASS-пути, поэтому синхронизация та же.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from PIL import Image, ImageColor, ImageDraw, ImageFont

from ai_video_editor.core.subtitles import SubtitleStyle

PLAY_W, PLAY_H = 1080, 1920
_SAFE_WIDTH = 940.0
_RENDER_FACTOR = 0.700  # та же высота заглавных, что и в движке ASS (cap для Montserrat)
_POS_Y = {"bottom": 1580, "middle": 960, "top": 260}


@dataclass(frozen=True)
class OverlayState:
    start: float  # секунды относительно начала клипа
    end: float
    image: Optional[Path]  # None — пустой кадр (между репликами)


def _engine():
    from ai_video_editor.engine import subtitles as es

    return es


def _font_path(font_key: str) -> Path:
    from ai_video_editor.engine import custom_fonts

    es = _engine()
    info = es.font_info(font_key)
    base = Path(custom_fonts.libass_dir())
    candidate = base / str(info.get("file", ""))
    if candidate.is_file():
        return candidate
    return base / es.FONTS["montserrat"]["file"]


def _font_size(style: SubtitleStyle) -> int:
    es = _engine()
    info = es.font_info(style.font)
    scale = _RENDER_FACTOR / float(info["cap"])
    return max(40, min(240, int(round(style.size * scale))))


def _hex(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = ImageColor.getrgb(value)
    return r, g, b, alpha


def _cue_plan(words: Sequence[Dict[str, Any]], clip_start: float, clip_end: float,
              style: SubtitleStyle):
    """Реплики и их слова в координатах клипа — теми же правилами, что и build_ass."""
    es = _engine()
    clip_len = max(0.1, clip_end - clip_start)
    local: List[Dict[str, Any]] = []
    for w in words:
        if float(w["end"]) <= clip_start:
            continue
        s = max(0.0, float(w["start"]) - clip_start)
        e = max(s + 0.05, float(w["end"]) - clip_start)
        if s >= clip_len:
            continue
        token = es._clean(str(w.get("word") or ""))
        if not token:
            continue
        if style.uppercase:
            token = token.upper()
        local.append({"word": token, "start": min(s, round(clip_len, 2) - 0.01), "end": min(e, clip_len)})
    local.sort(key=lambda item: item["start"])

    info = es.font_info(style.font)
    size = _font_size(style)
    chars = es._chars_per_line(info, size)
    preset = es.SPEED_PRESETS.get(style.speed, es.SPEED_PRESETS["calm"])
    cue_chars = max(12, min(int(chars * 2 - 2), int(preset["max_chars"])))
    cues = es._cues(local, max_chars=cue_chars, max_words=int(preset["max_words"]),
                    max_gap=float(preset["max_gap"]))
    cues = es._merge_short_cues(cues, clip_len, cue_chars, int(preset["max_words"]))

    plan = []
    for index, cue in enumerate(cues):
        cue_start = cue[0]["start"]
        spoken_end = max(word["end"] for word in cue)
        next_start = cues[index + 1][0]["start"] if index + 1 < len(cues) else clip_len
        cue_end = min(next_start, max(spoken_end + float(preset["hold"]),
                                     cue_start + float(preset["min_cue"])))
        plan.append((cue, cue_start, cue_end))
    return plan, size, chars


def _lines_for(tokens: List[str], chars: int) -> List[List[int]]:
    """Перенос как в движке: одна строка или две, сбалансированные по длине."""
    total = sum(len(t) + 1 for t in tokens) - 1
    if total <= chars or len(tokens) <= 1:
        return [list(range(len(tokens)))]
    best, best_score = None, None
    for split in range(1, len(tokens)):
        left, right = " ".join(tokens[:split]), " ".join(tokens[split:])
        score = (max(len(left), len(right)), abs(len(left) - len(right)))
        if best_score is None or score < best_score:
            best, best_score = split, score
    return [list(range(best)), list(range(best, len(tokens)))]


def _draw_state(path: Path, tokens: List[str], lit_upto: int, style: SubtitleStyle,
                font: ImageFont.FreeTypeFont, lines: List[List[int]], position: str) -> None:
    es = _engine()
    img = Image.new("RGBA", (PLAY_W, PLAY_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text_rgba = _hex(style.text_color)
    lit_rgba = _hex(es.ACCENT_PALETTE.get(style.highlight, es.ACCENT_PALETTE["yellow"])[0])
    outline_rgba = _hex(style.outline_color)
    shadow_rgba = (0, 0, 0, 170)
    line_h = int(font.size * 1.18)

    total_h = line_h * len(lines)
    if position == "top":
        top = _POS_Y["top"]
    elif position == "middle":
        top = _POS_Y["middle"] - total_h // 2
    else:
        top = _POS_Y["bottom"] - total_h

    for row, group in enumerate(lines):
        space = font.getlength(" ")
        widths = [font.getlength(tokens[i]) for i in group]
        line_w = sum(widths) + space * (len(group) - 1)
        x = PLAY_W / 2 - line_w / 2
        baseline = top + row * line_h + font.size
        positions = []
        for i, w in zip(group, widths):
            positions.append((i, x, w))
            x += w + space
        # Тень: тот же текст со смещением, затем обводка, затем цветные слова.
        for i, wx, _w in positions:
            draw.text((wx + style.shadow, baseline + style.shadow), tokens[i], font=font,
                      fill=shadow_rgba, anchor="ls", stroke_width=style.outline,
                      stroke_fill=shadow_rgba)
        for i, wx, _w in positions:
            color = lit_rgba if i <= lit_upto else text_rgba
            draw.text((wx, baseline), tokens[i], font=font, fill=color, anchor="ls",
                      stroke_width=style.outline, stroke_fill=outline_rgba)
    img.save(path, format="PNG", compress_level=1)


def build_states(words: Sequence[Dict[str, Any]], clip_start: float, clip_end: float,
                 style: SubtitleStyle, work_dir: Path) -> List[OverlayState]:
    """Временная шкала состояний слоя от 0 до длины клипа. Пустой список — речи нет."""
    plan, size, chars = _cue_plan(words, clip_start, clip_end, style)
    if not plan:
        return []
    font = ImageFont.truetype(str(_font_path(style.font)), size)
    if max(font.getlength(" ".join(t)) for t in [[w["word"] for w in c] for c, _s, _e in plan]) > _SAFE_WIDTH:
        # Слишком длинная строка: уменьшаем кегль, как и движок, чтобы текст не выходил из кадра.
        widest = max(font.getlength(" ".join(w["word"] for w in c)) for c, _s, _e in plan)
        font = ImageFont.truetype(str(_font_path(style.font)), max(40, int(size * max(0.6, _SAFE_WIDTH / widest))))

    work_dir.mkdir(parents=True, exist_ok=True)
    clip_len = max(0.1, clip_end - clip_start)
    blank: Optional[Path] = None
    states: List[OverlayState] = []
    counter = 0
    for cue, cue_start, cue_end in plan:
        tokens = [w["word"] for w in cue]
        lines = _lines_for(tokens, chars)
        for j, word in enumerate(cue):
            seg_end = cue[j + 1]["start"] if j + 1 < len(cue) else cue_end
            counter += 1
            image = work_dir / f"state_{counter:04d}.png"
            _draw_state(image, tokens, j, style, font, lines, style.position)
            states.append(OverlayState(word["start"], max(seg_end, word["start"] + 0.02), image))
    # Пустые кадры заполняют промежутки между состояниями, чтобы шкала покрывала клип.
    filled: List[OverlayState] = []
    cursor = 0.0
    for state in sorted(states, key=lambda s: s.start):
        if state.start > cursor + 1e-6:
            if blank is None:
                blank = work_dir / "blank.png"
                Image.new("RGBA", (PLAY_W, PLAY_H), (0, 0, 0, 0)).save(blank, format="PNG", compress_level=1)
            filled.append(OverlayState(cursor, state.start, None))
        start = max(state.start, cursor)
        end = min(state.end, clip_len)
        if end > start:
            filled.append(OverlayState(start, end, state.image))
            cursor = end
    if cursor < clip_len - 1e-6:
        if blank is None:
            blank = work_dir / "blank.png"
            Image.new("RGBA", (PLAY_W, PLAY_H), (0, 0, 0, 0)).save(blank, format="PNG", compress_level=1)
        filled.append(OverlayState(cursor, clip_len, None))
    return filled


def write_concat_list(states: Sequence[OverlayState], work_dir: Path, clip_len: float) -> Optional[Path]:
    """concat-список для ffmpeg. Пути относительные: concat разрешает их от файла списка."""
    if not states:
        return None
    blank = work_dir / "blank.png"
    if not blank.exists():
        Image.new("RGBA", (PLAY_W, PLAY_H), (0, 0, 0, 0)).save(blank, format="PNG", compress_level=1)
    lines: List[str] = []
    for state in states:
        name = (state.image or blank).name
        lines.append(f"file '{name}'")
        lines.append(f"duration {max(0.02, state.end - state.start):.3f}")
    last = (states[-1].image or blank).name
    lines.append(f"file '{last}'")  # последний кадр concat берёт с длительностью предыдущей записи
    path = work_dir / "overlay.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def overlay_args(base: Path, concat_list: Path, out: Path, has_audio: bool) -> list[str]:
    """Аргументы ffmpeg для второго прохода: наложить слой и перекодировать видео."""
    graph = ("[1:v]format=rgba,fps=30[ov];[0:v]format=rgba[bg];"
             "[bg][ov]overlay=format=auto:shortest=0,format=yuv420p[v]")
    args = ["-i", str(base), "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-filter_complex", graph, "-map", "[v]"]
    if has_audio:
        args += ["-map", "0:a:0", "-c:a", "copy"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", "30",
             "-movflags", "+faststart", "-shortest", str(out)]
    return args
