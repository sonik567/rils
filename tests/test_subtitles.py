"""Субтитры: синхронизация слов, встраивание в MP4, предпросмотр, ручные правки.

Тесты на кадрах используют настоящий ffmpeg с libass: сравниваются два рендера одного
клипа, с субтитрами и без них. Различие должно быть в нижней части кадра (где текст),
а в верхней — ноль. Так проверяется не только наличие файла, но и то, что текст
реально попал в картинку.
"""
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

os.environ.setdefault("VIRALCUT_DATA", str(Path(tempfile.mkdtemp(prefix="aive-engine-subs-")) / "data"))

from ai_video_editor.core import subtitles as subs  # noqa: E402
from ai_video_editor.core.clips import ClipRequest, render_separate_clips, render_subtitle_preview  # noqa: E402
from ai_video_editor.core.process import Cancelled, run_capture  # noqa: E402
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg  # noqa: E402

# Путь ASS доступен только там, где ffmpeg собран с libass. На части Mac его нет,
# и тогда проверяется путь через Pillow (см. OverlayBurnInTests).
from ai_video_editor.core.ffmpeg_select import choose, supports_ass  # noqa: E402
from ai_video_editor.engine import config as engine_config  # noqa: E402

# Приложение берёт ffmpeg с libass через ffmpeg_select.choose (см. bootstrap.configure_environment).
# Тест должен использовать ту же сборку, иначе он проверял бы статический ffmpeg без libass и пропускался.
_CHOICE = choose()
if _CHOICE is not None:
    engine_config._ffmpeg_cache = _CHOICE.path
HAS_ASS = _CHOICE is not None and supports_ass(_CHOICE.path)

# Слова в окне 0.5–2.5 с исходника (фикстура длится 3 с).
SEGMENTS = [{
    "start": 0.4, "end": 2.6, "text": "привет всем сегодня",
    "words": [
        {"word": "привет", "start": 0.5, "end": 1.0},
        {"word": "всем", "start": 1.1, "end": 1.5},
        {"word": "сегодня", "start": 1.6, "end": 2.4},
    ],
}]


def _size(path: Path) -> tuple[int, int]:
    out = run_capture([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                       "stream=width,height", "-of", "csv=p=0", str(path)])
    w, h = out.strip().split(",")
    return int(w), int(h)


def _frame(path: Path, at: float, size: tuple[int, int]) -> bytes:
    proc = subprocess.run(
        [FFMPEG, "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        capture_output=True, check=True,
    )
    expected = size[0] * size[1] * 3
    if len(proc.stdout) != expected:
        raise AssertionError(f"кадр {len(proc.stdout)} байт, ожидалось {expected}")
    return proc.stdout


def _changed_rows(a: bytes, b: bytes, size: tuple[int, int], threshold: int = 100,
                  min_pixels: int = 20) -> list[int]:
    """Строки, где заметно изменилась картинка.

    Кодек даёт шум 2–9 по яркости по всему кадру, поэтому считаем только сильные
    отличия (текст белый на контрастной обводке, это сотни единиц) и требуем,
    чтобы таких пикселей в строке было не меньше min_pixels.
    """
    width = size[0] * 3
    rows = []
    for y in range(size[1]):
        base = y * width
        strong = 0
        for i in range(base, base + width):
            if abs(a[i] - b[i]) > threshold:
                strong += 1
                if strong >= min_pixels:
                    rows.append(y)
                    break
    return rows


class WordSelectionTests(unittest.TestCase):
    def test_words_keep_absolute_source_times(self):
        words = subs.clip_words(SEGMENTS, 0.0, 3.0)
        self.assertEqual([w["word"] for w in words], ["привет", "всем", "сегодня"])
        self.assertEqual(words[0]["start"], 0.5)

    def test_only_words_inside_window_are_taken(self):
        # «привет» заканчивается в 1.0 — на границе окна, поэтому окно начинаем раньше.
        words = subs.clip_words(SEGMENTS, 0.9, 1.4)
        self.assertEqual([w["word"] for w in words], ["привет", "всем"])
        self.assertEqual([w["word"] for w in subs.clip_words(SEGMENTS, 1.0, 1.4)], ["всем"])
        self.assertEqual(subs.clip_words(SEGMENTS, 5.0, 6.0), [])

    def test_ass_events_are_relative_to_clip_start(self):
        words = subs.clip_words(SEGMENTS, 0.0, 3.0)
        ass = subs.build_clip_ass(words, 0.0, 3.0, subs.preset_style("classic"))
        self.assertIn("Dialogue: 0,0:00:00.50", ass)
        shifted = subs.build_clip_ass(subs.clip_words(SEGMENTS, 0.4, 2.6), 0.4, 2.6,
                                      subs.preset_style("classic"))
        self.assertIn("Dialogue: 0,0:00:00.10", shifted)  # 0.5 - 0.4

    def test_no_speech_gives_no_subtitles(self):
        self.assertIsNone(subs.build_clip_ass([], 0.0, 3.0, subs.preset_style("classic")))
        self.assertIsNone(subs.build_clip_ass(subs.clip_words(SEGMENTS, 0.0, 3.0), 0.0, 3.0,
                                              subs.preset_style("classic", enabled=False)))


class StyleTests(unittest.TestCase):
    def test_every_preset_is_valid_and_builds(self):
        words = subs.clip_words(SEGMENTS, 0.0, 3.0)
        for key in subs.PRESETS:
            style = subs.preset_style(key)
            style.validate()
            self.assertIsNotNone(subs.build_clip_ass(words, 0.0, 3.0, style), key)

    def test_user_colours_and_outline_reach_the_file(self):
        style = subs.SubtitleStyle(text_color="#00FF00", highlight="pink", outline=9, shadow=4,
                                   outline_color="#112233")
        ass = subs.build_clip_ass(subs.clip_words(SEGMENTS, 0.0, 3.0), 0.0, 3.0, style)
        style_line = next(line for line in ass.splitlines() if line.startswith("Style: Sub"))
        self.assertIn("&H0000FF00&", style_line)      # текст: зелёный (BGR)
        self.assertIn("&H00332211&", style_line)      # обводка #112233
        self.assertIn(",9,4,", style_line)            # толщина обводки и тени

    def test_invalid_style_rejected(self):
        for bad in (subs.SubtitleStyle(size=10), subs.SubtitleStyle(position="left"),
                    subs.SubtitleStyle(speed="warp"), subs.SubtitleStyle(outline=50)):
            with self.assertRaises(ValueError):
                bad.validate()


class ManualEditTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_edits_replace_transcript_words_for_that_moment_only(self):
        edits = subs.set_moment_words({}, 0.0, 3.0, [
            {"word": "здравствуйте", "start": 0.2, "end": 1.0},
            {"word": "друзья", "start": 1.1, "end": 2.0},
        ])
        subs.save_word_edits(self.workdir, edits)
        loaded = subs.load_word_edits(self.workdir)
        words = subs.words_for_moment(SEGMENTS, 0.0, 3.0, loaded)
        self.assertEqual([w["word"] for w in words], ["здравствуйте", "друзья"])
        other = subs.words_for_moment(SEGMENTS, 0.4, 2.6, loaded)  # другой момент — без правок
        self.assertEqual([w["word"] for w in other], ["привет", "всем", "сегодня"])

    def test_reset_returns_transcript_words(self):
        edits = subs.set_moment_words({}, 0.0, 3.0, [{"word": "х", "start": 0.2, "end": 0.5}])
        edits = subs.reset_moment_words(edits, 0.0, 3.0)
        self.assertEqual(subs.words_for_moment(SEGMENTS, 0.0, 3.0, edits)[0]["word"], "привет")

    def test_bad_edits_rejected(self):
        bad_cases = [
            [{"word": "а", "start": 0.5, "end": 0.4}],          # конец раньше начала
            [{"word": "а", "start": 2.5, "end": 3.5}],          # вне окна
            [{"word": "а", "start": 1.0, "end": 1.5},
             {"word": "б", "start": 1.2, "end": 1.8}],           # перекрытие по порядку
        ]
        for words in bad_cases:
            with self.assertRaises(ValueError):
                subs.set_moment_words({}, 0.0, 3.0, words)

    def test_corrupt_edits_file_is_ignored(self):
        (self.workdir / "word_edits.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(subs.load_word_edits(self.workdir), {})


@requires_ffmpeg
class BurnInTests(FixtureCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _request(self) -> ClipRequest:
        words = tuple(subs.clip_words(SEGMENTS, 0.0, 3.0))
        return ClipRequest(0.0, 3.0, "тест", 5.0, "привет всем сегодня", words=words)

    @unittest.skipUnless(HAS_ASS, "ffmpeg без libass: путь ASS недоступен")
    def test_subtitles_are_burned_into_the_frames(self):
        from ai_video_editor.engine import render as engine_render

        req = self._request()
        style = subs.preset_style("big_dynamic")
        styled_dir = self.out / "styled"
        styled = render_separate_clips(self.fixtures.video_av, [req], styled_dir, subtitles=style)[0]
        # Эталон: тот же путь рендера (ASS-фильтр), но без строк диалога. Так различие
        # между кадрами — только текст субтитров, а не разница цветовых преобразований.
        ass_text = (styled_dir / "clip_01.ass").read_text(encoding="utf-8")
        empty = "\n".join(l for l in ass_text.splitlines() if not l.startswith("Dialogue:")) + "\n"
        empty_ass = self.out / "empty.ass"
        empty_ass.write_text(empty, encoding="utf-8")
        reference = self.out / "reference.mp4"
        engine_render.render_clip(self.fixtures.video_av, 0.0, 3.0, reference, ass_path=empty_ass,
                                  aspect="9:16", mode="blur", crf=21, preset="veryfast")
        size = _size(styled)
        for at in (0.8, 1.3):  # слова звучат: в кадре должны быть буквы
            rows = _changed_rows(_frame(reference, at, size), _frame(styled, at, size), size)
            self.assertTrue(rows, f"в {at} с субтитры не попали в кадр")
            self.assertGreater(min(rows), size[1] * 0.5, f"в {at} с текст должен быть в нижней части кадра")
        # Текста нет до первого слова и после окончания последнего: отличий не должно быть.
        rows = _changed_rows(_frame(reference, 0.2, size), _frame(styled, 0.2, size), size)
        self.assertEqual(rows, [], "до первого слова кадры должны совпадать")

    def test_no_speech_clip_is_rendered_without_subtitles(self):
        req = ClipRequest(0.0, 2.0, "тишина")
        files = render_separate_clips(self.fixtures.video_av, [req], self.out,
                                      subtitles=subs.preset_style("classic"))
        self.assertTrue(files[0].is_file())
        meta = json.loads((self.out / "clip_01.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["subtitles"], "no_speech")
        self.assertFalse((self.out / "clip_01.ass").exists())

    def test_metadata_records_subtitle_backend(self):
        render_separate_clips(self.fixtures.video_av, [self._request()], self.out,
                              subtitles=subs.preset_style("classic"))
        meta = json.loads((self.out / "clip_01.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["subtitles"], "on")
        self.assertIn(meta["subtitle_backend"], ("ass", "overlay"))
        self.assertNotIn("words", meta)
        if meta["subtitle_backend"] == "ass":
            self.assertEqual(meta["subtitle_file"], "clip_01.ass")
            self.assertTrue((self.out / "clip_01.ass").is_file())
        else:
            self.assertNotIn("subtitle_file", meta)

    def test_preview_is_short_and_uses_same_render(self):
        preview = render_subtitle_preview(self.fixtures.video_av, self._request(), self.out / "p.mp4",
                                          subtitles=subs.preset_style("gaming"), seconds=1.5)
        duration = float(run_capture([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                                      "-of", "csv=p=0", str(preview)]).strip())
        self.assertAlmostEqual(duration, 1.5, delta=0.2)

    def test_cancel_during_subtitled_render_leaves_no_partial(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            render_separate_clips(self.fixtures.video_av, [self._request()], self.out,
                                  subtitles=subs.preset_style("classic"), cancel=cancel)
        self.assertFalse(list(self.out.glob("*.partial.mp4")))



class OverlayTimelineTests(unittest.TestCase):
    """Запасной путь без libass: шкала состояний и цвета кадров Pillow."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_timeline_covers_clip_without_gaps(self):
        from ai_video_editor.core import subtitle_overlay as ov

        words = subs.clip_words(SEGMENTS, 0.0, 3.0)
        states = ov.build_states(words, 0.0, 3.0, subs.preset_style("word_highlight"), self.work)
        self.assertGreater(len(states), 3)
        self.assertAlmostEqual(states[0].start, 0.0)
        self.assertAlmostEqual(states[-1].end, 3.0)
        for a, b in zip(states, states[1:]):
            self.assertAlmostEqual(a.end, b.start, places=6)

    def test_highlight_colour_appears_only_after_word_is_spoken(self):
        from PIL import Image
        from ai_video_editor.engine import subtitles as es
        from ai_video_editor.core import subtitle_overlay as ov

        style = subs.preset_style("word_highlight")
        accent = tuple(int(es.ACCENT_PALETTE[style.highlight][0][i:i + 2], 16) for i in (1, 3, 5))
        states = ov.build_states(subs.clip_words(SEGMENTS, 0.0, 3.0), 0.0, 3.0, style, self.work)
        lit = [s for s in states if s.image is not None]

        def accent_pixels(path):
            img = Image.open(path).convert("RGBA")
            data = img.getdata()
            return sum(1 for r, g, b, a in data if a > 200 and abs(r - accent[0]) < 12
                       and abs(g - accent[1]) < 12 and abs(b - accent[2]) < 12)

        counts = [accent_pixels(s.image) for s in lit]
        self.assertEqual(counts[0] > 0, True)            # первое слово уже подсвечено
        self.assertGreater(counts[-1], counts[0])          # подсветка растёт по мере речи

    def test_concat_list_points_at_every_state(self):
        from ai_video_editor.core import subtitle_overlay as ov

        states = ov.build_states(subs.clip_words(SEGMENTS, 0.0, 3.0), 0.0, 3.0,
                                 subs.preset_style("classic"), self.work)
        listing = ov.write_concat_list(states, self.work, 3.0)
        text = listing.read_text(encoding="utf-8")
        self.assertEqual(text.count("duration "), len(states))
        self.assertIn("file 'blank.png'", text)

    def test_no_speech_gives_no_states(self):
        from ai_video_editor.core import subtitle_overlay as ov

        self.assertEqual(ov.build_states([], 0.0, 3.0, subs.preset_style("classic"), self.work), [])


@requires_ffmpeg
class OverlayBurnInTests(FixtureCase):
    """Те же проверки кадров, что и для ASS, но с принудительным путём без libass."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_pillow_overlay_puts_text_into_the_frames(self):
        from unittest import mock
        from ai_video_editor.core import ffmpeg_select
        from ai_video_editor.engine import render as engine_render

        req = ClipRequest(0.0, 3.0, "тест", 5.0, "привет всем сегодня",
                          words=tuple(subs.clip_words(SEGMENTS, 0.0, 3.0)))
        style = subs.preset_style("big_dynamic")
        with mock.patch.object(ffmpeg_select, "supports_ass", return_value=False):
            styled = render_separate_clips(self.fixtures.video_av, [req], self.out / "ov",
                                           subtitles=style)[0]
        meta = json.loads((self.out / "ov" / "clip_01.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["subtitle_backend"], "overlay")

        empty_ass = self.out / "empty.ass"
        empty_ass.write_text(subs.build_clip_ass(list(req.words), 0.0, 3.0, style)
                             .split("\nDialogue:")[0] + "\n", encoding="utf-8")
        reference = self.out / "reference.mp4"
        engine_render.render_clip(self.fixtures.video_av, 0.0, 3.0, reference, ass_path=empty_ass,
                                  aspect="9:16", mode="blur", crf=21, preset="veryfast")
        size = _size(styled)
        for at in (0.8, 1.3):
            rows = _changed_rows(_frame(reference, at, size), _frame(styled, at, size), size)
            self.assertTrue(rows, f"в {at} с текст не попал в кадр")
            self.assertGreater(min(rows), size[1] * 0.5, f"в {at} с текст должен быть внизу")
        rows = _changed_rows(_frame(reference, 0.2, size), _frame(styled, 0.2, size), size)
        self.assertEqual(rows, [], "до первого слова кадры совпадают")

    def test_overlay_clip_keeps_duration_and_audio(self):
        from unittest import mock
        from ai_video_editor.core import ffmpeg_select
        from ai_video_editor.core.media import probe
        from ai_video_editor.app_platform.binaries import find_tool

        req = ClipRequest(0.0, 2.0, "тест", words=tuple(subs.clip_words(SEGMENTS, 0.0, 3.0)))
        with mock.patch.object(ffmpeg_select, "supports_ass", return_value=False):
            out = render_separate_clips(self.fixtures.video_av, [req], self.out,
                                        subtitles=subs.preset_style("classic"))[0]
        info = probe(out, find_tool("ffprobe"))
        self.assertAlmostEqual(info.duration, 2.0, delta=0.2)
        self.assertTrue(info.has_audio)

    def test_overlay_cancel_leaves_no_partial(self):
        from unittest import mock
        from ai_video_editor.core import ffmpeg_select

        req = ClipRequest(0.0, 2.0, "тест", words=tuple(subs.clip_words(SEGMENTS, 0.0, 3.0)))
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(ffmpeg_select, "supports_ass", return_value=False):
            with self.assertRaises(Cancelled):
                render_separate_clips(self.fixtures.video_av, [req], self.out,
                                      subtitles=subs.preset_style("classic"), cancel=cancel)
        self.assertFalse(list(self.out.glob("*.partial.mp4")))

if __name__ == "__main__":
    unittest.main()
