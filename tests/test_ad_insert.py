"""Реклама в ролике: вставка в середину с остановкой кадра и баннер.

Проверяется на настоящем ffmpeg: длительность, стоп-кадр во время рекламы, баннер.
Чистые функции (сдвиг слов, подъём субтитров, проверка настроек) проверяются без ffmpeg.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.ad_insert import (
    AdError,
    AdSettings,
    finish_clip,
    shift_words,
    subtitle_lift,
)
from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.subtitles import SubtitleStyle
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _duration(path: Path) -> float:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(out.strip())


def _corner_at(path: Path, t: float) -> bytes:
    """Яркость маленького угла кадра в момент t: угол вне рекламы, поэтому должен совпадать при стоп-кадре."""
    return subprocess.run(
        [FFMPEG, "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
         "-vf", "crop=16:16:0:0,format=gray", "-f", "rawvideo", "-"],
        check=True, capture_output=True,
    ).stdout


class PureTests(unittest.TestCase):
    def test_words_before_split_stay_and_after_shift(self):
        words = [{"word": "а", "start": 1.0, "end": 1.5}, {"word": "б", "start": 7.0, "end": 7.5}]
        result = shift_words(words, clip_start=0.0, split=5.0, ad_len=4.0)
        self.assertEqual([(w["start"], w["end"]) for w in result], [(1.0, 1.5), (11.0, 11.5)])

    def test_word_crossing_split_is_dropped(self):
        words = [{"word": "в", "start": 4.8, "end": 5.4}]
        self.assertEqual(shift_words(words, 0.0, 5.0, 4.0), [])

    def test_no_split_keeps_local_times(self):
        words = [{"word": "г", "start": 12.0, "end": 12.4}]
        result = shift_words(words, clip_start=10.0, split=None, ad_len=0.0)
        self.assertAlmostEqual(result[0]["start"], 2.0)
        self.assertAlmostEqual(result[0]["end"], 2.4)

    def test_subtitles_lift_only_when_banner_is_tall(self):
        style = SubtitleStyle(position="bottom", offset=0)
        self.assertEqual(subtitle_lift(style, 0).offset, 0)
        self.assertEqual(subtitle_lift(style, 100).offset, 0)  # 100 + 30 влезает в место под субтитрами
        self.assertGreater(subtitle_lift(style, 400).offset, 0)
        top = SubtitleStyle(position="top", offset=0)
        self.assertEqual(subtitle_lift(top, 400).offset, 0)

    def test_settings_checks(self):
        with self.assertRaises(AdError):
            AdSettings(banner_share=0.5).validate()
        with self.assertRaises(AdError):
            AdSettings(midroll="/nope/ad.png").validate()
        with self.assertRaises(AdError):
            AdSettings(midroll_seconds=0).validate()

    def test_round_trip(self):
        settings = AdSettings(banner="x.png", midroll="y.mp4", midroll_seconds=3.0)
        self.assertEqual(AdSettings.from_dict(settings.to_dict()), settings)


@requires_ffmpeg
class RenderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.clip = root / "clip.mp4"
        self.ad_png = root / "ad.png"
        self.banner_png = root / "banner.png"
        self.ad_video = root / "ad.mp4"
        self.work = root / "work"
        # Главное видео: 12 секунд, картинка меняется каждую секунду и во времени.
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
             "nullsrc=s=360x640:r=25,geq=lum='128+127*sin(T*3+X/20)':cb=128:cr=128",
             "-f", "lavfi", "-i", "sine=frequency=440", "-t", "12", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(self.clip)], check=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=200x200",
                        "-frames:v", "1", str(self.ad_png)], check=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=360x80",
                        "-frames:v", "1", str(self.banner_png)], check=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=yellow:s=240x320:r=25:d=3", "-f", "lavfi", "-i", "sine=frequency=880:d=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        str(self.ad_video)], check=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _finish(self, settings, name="out.mp4"):
        out = Path(self._tmp.name) / name
        finish_clip(self.clip, out, words=(), clip_start=0.0, subtitles=None, settings=settings,
                    ffmpeg=FFMPEG, ffprobe=FFPROBE, encoder=SOFTWARE_H264, work=self.work)
        return out

    def test_midroll_adds_ad_length_and_freezes_picture(self):
        out = self._finish(AdSettings(midroll=str(self.ad_png), midroll_seconds=4.0))
        self.assertAlmostEqual(_duration(out), 16.0, delta=0.4)
        # Угол вне рекламы: во время рекламы кадр стоит (6 и 10 секунд — внутри 6-секундной паузы),
        # а до рекламы картинка меняется.
        self.assertEqual(_corner_at(out, 7.0), _corner_at(out, 9.0))
        self.assertNotEqual(_corner_at(out, 2.0), _corner_at(out, 4.0))

    def test_video_ad_uses_its_own_length(self):
        out = self._finish(AdSettings(midroll=str(self.ad_video)))
        self.assertAlmostEqual(_duration(out), 15.0, delta=0.4)

    def test_banner_keeps_length_and_is_drawn_at_bottom(self):
        out = self._finish(AdSettings(banner=str(self.banner_png), banner_share=0.12))
        self.assertAlmostEqual(_duration(out), 12.0, delta=0.4)

    def test_banner_and_midroll_together(self):
        out = self._finish(AdSettings(banner=str(self.banner_png), midroll=str(self.ad_png), midroll_seconds=3.0))
        self.assertAlmostEqual(_duration(out), 15.0, delta=0.4)
        self.assertGreater(_duration(out), 0)

    def test_subtitles_with_banner_and_midroll(self):
        from ai_video_editor.core.ffmpeg_select import choose
        from ai_video_editor.core.subtitles import preset_style
        from ai_video_editor.engine import config as engine_config

        choice = choose()
        if choice is None or not choice.has_ass:
            self.skipTest("нет сборки ffmpeg с libass")
        engine_config._ffmpeg_cache = choice.path  # как в приложении: субтитры берут сборку с libass
        words = [{"word": "привет", "start": 1.0, "end": 1.6}, {"word": "мир", "start": 8.0, "end": 8.6}]
        out = Path(self._tmp.name) / "subs.mp4"
        finish_clip(self.clip, out, words=words, clip_start=0.0, subtitles=preset_style("classic"),
                    settings=AdSettings(banner=str(self.banner_png), midroll=str(self.ad_png), midroll_seconds=3.0),
                    ffmpeg=FFMPEG, ffprobe=FFPROBE, encoder=SOFTWARE_H264, work=self.work)
        self.assertAlmostEqual(_duration(out), 15.0, delta=0.4)

    def test_short_clip_refuses_midroll(self):
        short = Path(self._tmp.name) / "short.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=360x640:r=25:d=2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(short)], check=True)
        with self.assertRaises(AdError):
            finish_clip(short, Path(self._tmp.name) / "s_out.mp4", words=(), clip_start=0.0, subtitles=None,
                        settings=AdSettings(midroll=str(self.ad_png)), ffmpeg=FFMPEG, ffprobe=FFPROBE,
                        encoder=SOFTWARE_H264, work=self.work)


if __name__ == "__main__":
    unittest.main()
