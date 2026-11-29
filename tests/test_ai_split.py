"""AI Split Screen: подбор окон дополнительного видео, пары с основным фрагментом, сборка ролика."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from ai_video_editor.core import ai_split
from ai_video_editor.core.analysis import Candidate
from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.media import probe
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _cand(start, end, score, title="фрагмент"):
    return Candidate(start=start, end=end, score=score, title=title, hook="", text="")


def _profile(seconds, active=None, level=20.0):
    values = np.zeros(seconds)
    for a, b in (active or []):
        values[a:b] = level
    return values


class WindowTests(unittest.TestCase):
    def test_prefers_active_part_over_static(self):
        profile = _profile(60, active=[(30, 50)])
        window = ai_split.best_windows(profile, 10, duration=60, limit=1)[0]
        self.assertGreaterEqual(window.start, 30)
        self.assertLessEqual(window.end, 50)

    def test_static_penalty_lowers_mostly_still_window(self):
        # Два участка одинаковой средней активности: один ровный, другой — половина статичный
        profile = np.zeros(40)
        profile[0:10] = 10.0  # ровный
        profile[20:30] = 20.0
        profile[30:40] = 0.0  # половина статичная
        profile[20:25] = 0.0
        windows = ai_split.best_windows(profile, 10, duration=40, limit=2)
        self.assertEqual(windows[0].start, 0.0)

    def test_windows_do_not_overlap_each_other(self):
        profile = _profile(100, active=[(0, 100)])
        windows = ai_split.best_windows(profile, 10, duration=100, limit=4)
        for a in windows:
            for b in windows:
                if a is not b:
                    self.assertTrue(a.end <= b.start or a.start >= b.end)

    def test_too_long_or_too_short_window_gives_nothing(self):
        self.assertEqual(ai_split.best_windows(_profile(5), 10, duration=5), [])
        self.assertEqual(ai_split.best_windows(_profile(60), 2, duration=60), [])


class PairTests(unittest.TestCase):
    def test_each_main_fragment_gets_its_own_secondary_window(self):
        profile = _profile(120, active=[(0, 120)])
        cands = [_cand(10, 40, 0.9), _cand(50, 80, 0.8), _cand(90, 120, 0.7)]
        pairs = ai_split.plan_pairs(cands, profile, secondary_duration=120, count=3)
        self.assertEqual(len(pairs), 3)
        windows = [(p.secondary.start, p.secondary.end) for p in pairs]
        for i, (a, b) in enumerate(windows):
            for j, (c, d) in enumerate(windows):
                if i != j:
                    self.assertTrue(b <= c or a >= d)
        self.assertTrue(all(not p.loop and not p.reused for p in pairs))

    def test_secondary_timecodes_are_independent_of_main(self):
        # Основной фрагмент 40–70 с, дополнительное видео активно только 0–30 с: окно берётся оттуда
        profile = _profile(100, active=[(0, 30)])
        pairs = ai_split.plan_pairs([_cand(40, 70, 1.0)], profile, secondary_duration=100, count=1)
        self.assertEqual(pairs[0].secondary.start, 0.0)
        self.assertEqual(pairs[0].duration, 30.0)

    def test_short_secondary_is_looped(self):
        profile = _profile(12, active=[(0, 12)])
        pairs = ai_split.plan_pairs([_cand(0, 30, 1.0)], profile, secondary_duration=12, count=1)
        self.assertTrue(pairs[0].loop)
        self.assertEqual(pairs[0].secondary.length, 12.0)

    def test_reuse_when_windows_run_out_is_reported(self):
        profile = _profile(20, active=[(0, 20)])
        cands = [_cand(0, 10, 1.0), _cand(20, 30, 0.9), _cand(40, 50, 0.8)]
        pairs = ai_split.plan_pairs(cands, profile, secondary_duration=20, count=3)
        self.assertEqual([p.reused for p in pairs], [False, False, True])

    def test_same_file_keeps_secondary_away_from_main_range(self):
        profile = _profile(60, active=[(0, 60)])
        pairs = ai_split.plan_pairs([_cand(0, 30, 1.0)], profile, secondary_duration=60, count=1,
                                    same_file=True, main_range=(0.0, 30.0))
        self.assertGreaterEqual(pairs[0].secondary.start, 30.0)

    def test_count_limits_results_and_orders_by_score(self):
        profile = _profile(200, active=[(0, 200)])
        cands = [_cand(0, 20, 0.1), _cand(30, 50, 0.9), _cand(60, 80, 0.5)]
        pairs = ai_split.plan_pairs(cands, profile, secondary_duration=200, count=2)
        self.assertEqual([p.main.score for p in pairs], [0.9, 0.5])

    def test_bad_inputs_are_refused(self):
        with self.assertRaises(ai_split.AiSplitError):
            ai_split.plan_pairs([_cand(0, 20, 1.0)], _profile(5), secondary_duration=2, count=1)
        with self.assertRaises(ai_split.AiSplitError):
            ai_split.plan_pairs([_cand(0, 20, 1.0)], _profile(50), secondary_duration=50, count=0)

    def test_ratio_choices(self):
        self.assertEqual(ai_split.ratio_for("50/50"), 0.5)
        self.assertEqual(ai_split.ratio_for("45/55"), 0.45)
        self.assertEqual(ai_split.ratio_for("40/60"), 0.40)
        with self.assertRaises(ai_split.AiSplitError):
            ai_split.ratio_for("30/70")

    def test_secondary_is_muted_and_main_has_sound(self):
        pair = ai_split.plan_pairs([_cand(0, 10, 1.0)], _profile(30, active=[(0, 30)]),
                                   secondary_duration=30, count=1)[0]
        top, bottom = ai_split.compose_pair_inputs(pair, Path("/m.mp4"), Path("/s.mp4"),
                                                   main_has_audio=True, secondary_has_audio=True)
        self.assertFalse(top.muted)
        self.assertTrue(bottom.muted)

    def test_description_is_russian(self):
        pair = ai_split.plan_pairs([_cand(0, 10, 1.0, title="Главное")], _profile(30, active=[(0, 30)]),
                                   secondary_duration=30, count=1)[0]
        text = ai_split.describe_pair(pair)
        self.assertIn("Главное", text)
        self.assertIn("дополнительное", text)


@requires_ffmpeg
class RealMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        # Дополнительное видео: 6 с статичного серого, затем 6 с движения
        cls.secondary = cls.root / "secondary.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=gray:s=320x240:r=25:d=6",
                        "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=6",
                        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                        "-c:v", SOFTWARE_H264.name, "-pix_fmt", "yuv420p", str(cls.secondary)],
                       check=True, timeout=120)
        # Основное видео: 8 с с тоном 440 Гц
        cls.main = cls.root / "main.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=8",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=8",
                        "-c:v", SOFTWARE_H264.name, "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-shortest", str(cls.main)], check=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_motion_profile_separates_static_from_moving_part(self):
        profile = ai_split.motion_profile(self.secondary, FFMPEG, duration=12.0)
        self.assertEqual(len(profile), 12)
        static = profile[:5].mean()
        moving = profile[7:12].mean()
        self.assertLess(static, ai_split.STATIC_LEVEL)
        self.assertGreater(moving, 5 * max(static, 0.1))

    def test_plan_from_real_profile_picks_moving_window(self):
        profile = ai_split.motion_profile(self.secondary, FFMPEG, duration=12.0)
        pairs = ai_split.plan_pairs([_cand(1.0, 4.0, 1.0)], profile, secondary_duration=12.0, count=1)
        self.assertGreaterEqual(pairs[0].secondary.start, 5.0)

    def test_render_pair_makes_vertical_video_with_main_sound_only(self):
        from ai_video_editor.core.overlay import OverlayTemplate  # noqa: F401 - импорт проверяет модуль
        profile = ai_split.motion_profile(self.secondary, FFMPEG, duration=12.0)
        pair = ai_split.plan_pairs([_cand(1.0, 5.0, 1.0)], profile, secondary_duration=12.0, count=1)[0]
        out = self.root / "vertical.mp4"
        settings = ai_split.settings_for_vertical(short_side=720, fps=30)
        ai_split.render_pair(pair, self.main, self.secondary, out, ratio=0.5, settings=settings,
                             encoder=SOFTWARE_H264, ffmpeg=FFMPEG, main_has_audio=True,
                             secondary_has_audio=False)
        info = probe(out, FFPROBE)
        self.assertLess(info.width, info.height)  # вертикальный
        self.assertAlmostEqual(info.duration, 4.0, delta=0.3)
        self.assertTrue(info.has_audio)  # звук основного источника
        self.assertFalse(any(p.name.endswith(".work") for p in self.root.iterdir()))

    def test_render_pair_with_subtitles_burns_words_of_main_fragment(self):
        from ai_video_editor.core.subtitles import SubtitleStyle
        profile = ai_split.motion_profile(self.secondary, FFMPEG, duration=12.0)
        pair = ai_split.plan_pairs([_cand(1.0, 5.0, 1.0)], profile, secondary_duration=12.0, count=1)[0]
        words = [{"word": "привет", "start": 1.2, "end": 1.9}, {"word": "мир", "start": 2.0, "end": 2.8}]
        out = self.root / "subbed.mp4"
        try:
            ai_split.render_pair(pair, self.main, self.secondary, out, ratio=0.5,
                                 settings=ai_split.settings_for_vertical(short_side=720, fps=30),
                                 encoder=SOFTWARE_H264, ffmpeg=FFMPEG, main_has_audio=True,
                                 secondary_has_audio=False, subtitles=SubtitleStyle(), words=words)
        except RuntimeError as exc:  # сборка ffmpeg без libass: честно пропускаем, а не выдаём за проверку
            self.skipTest(f"субтитры недоступны в этой сборке ffmpeg: {exc}")
        info = probe(out, FFPROBE)
        self.assertLess(info.width, info.height)
        self.assertAlmostEqual(info.duration, 4.0, delta=0.3)

    def test_short_secondary_is_looped_to_full_length(self):
        short = self.root / "short.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=320x240:r=25:d=2", "-c:v", SOFTWARE_H264.name, "-pix_fmt", "yuv420p",
                        str(short)], check=True, timeout=120)
        pair = ai_split.Pair(main=_cand(1.0, 6.0, 1.0),
                             secondary=ai_split.Window(0.0, 2.0, 1.0), loop=True, reused=False)
        out = self.root / "looped.mp4"
        render = ai_split.render_pair(pair, self.main, short, out, ratio=0.45,
                                      settings=ai_split.settings_for_vertical(short_side=720, fps=30),
                                      encoder=SOFTWARE_H264, ffmpeg=FFMPEG, main_has_audio=True,
                                      secondary_has_audio=False)
        self.assertAlmostEqual(probe(render, FFPROBE).duration, 5.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()


class ReplaceAndWordsTests(unittest.TestCase):
    def test_replace_takes_next_unused_candidate_and_keeps_others(self):
        profile = _profile(120, active=[(0, 120)])
        cands = [_cand(0, 20, 0.9), _cand(30, 50, 0.8), _cand(60, 80, 0.7)]
        pairs = ai_split.plan_pairs(cands[:2], profile, secondary_duration=120, count=2)
        before_other = pairs[1]
        new = ai_split.replace_pair(pairs, 0, cands, profile, secondary_duration=120)
        self.assertEqual(new[0].main.start, 60.0)  # следующий свободный по оценке
        self.assertEqual(new[1], before_other)

    def test_replace_without_free_candidates_is_refused(self):
        profile = _profile(60, active=[(0, 60)])
        cands = [_cand(0, 20, 0.9)]
        pairs = ai_split.plan_pairs(cands, profile, secondary_duration=60, count=1)
        with self.assertRaises(ai_split.AiSplitError):
            ai_split.replace_pair(pairs, 0, cands, profile, secondary_duration=60)

    def test_words_in_range_keeps_only_words_of_the_fragment(self):
        segments = [{"words": [{"word": "а", "start": 1.0, "end": 1.2},
                               {"word": "б", "start": 4.0, "end": 4.3},
                               {"word": "в", "start": 9.0, "end": 9.5}]}]
        words = ai_split.words_in_range(segments, 0.5, 5.0)
        self.assertEqual([w["word"] for w in words], ["а", "б"])

    def test_words_in_range_skips_broken_items(self):
        self.assertEqual(ai_split.words_in_range([{"words": [{"word": "x"}]}], 0, 10), [])
