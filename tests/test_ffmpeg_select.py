"""Выбор ffmpeg с libass и понятная ошибка, если его нет."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("VIRALCUT_DATA", str(Path(tempfile.mkdtemp(prefix="aive-engine-sel-")) / "data"))

from ai_video_editor.core import ffmpeg_select as sel  # noqa: E402
from ai_video_editor.core.clips import ClipRequest, render_separate_clips  # noqa: E402
from ai_video_editor.core.subtitles import preset_style  # noqa: E402
from tests.support import FixtureCase, requires_ffmpeg  # noqa: E402

WITH_ASS = frozenset({"ass", "overlay", "scale"})
WITHOUT_ASS = frozenset({"overlay", "scale", "drawtext"})


def fake_probe(table):
    return lambda path: table[path]


class ChooseTests(unittest.TestCase):
    def test_first_build_with_ass_wins(self):
        probe = fake_probe({"/bundled/ffmpeg": WITH_ASS, "/brew/ffmpeg": WITH_ASS})
        choice = sel.choose(["/bundled/ffmpeg", "/brew/ffmpeg"], probe=probe)
        self.assertEqual((choice.path, choice.has_ass), ("/bundled/ffmpeg", True))

    def test_skips_builds_without_libass(self):
        probe = fake_probe({"/brew/ffmpeg": WITHOUT_ASS, "/imageio/ffmpeg": WITH_ASS})
        choice = sel.choose(["/brew/ffmpeg", "/imageio/ffmpeg"], probe=probe)
        self.assertEqual((choice.path, choice.has_ass), ("/imageio/ffmpeg", True))

    def test_no_build_with_ass_falls_back_and_says_so(self):
        probe = fake_probe({"/brew/ffmpeg": WITHOUT_ASS})
        choice = sel.choose(["/brew/ffmpeg"], probe=probe)
        self.assertEqual((choice.path, choice.has_ass), ("/brew/ffmpeg", False))

    def test_no_candidates(self):
        self.assertIsNone(sel.choose([], probe=fake_probe({})))

    def test_require_ass_explains_missing_libass(self):
        with mock.patch.object(sel, "supports_ass", return_value=False):
            with self.assertRaises(sel.SubtitlesUnavailable) as ctx:
                sel.require_ass("/brew/ffmpeg")
        self.assertIn("libass", str(ctx.exception))
        self.assertIn("/brew/ffmpeg", str(ctx.exception))
        self.assertIn("Найденные копии", str(ctx.exception))

    def test_filter_list_parser(self):
        text = (" ... ass               V->V       Render ASS subtitles\n"
                " T.C drawtext          V->V       Draw text\n"
                "Filters:\n")
        with mock.patch.object(sel, "run_capture", return_value=text), \
             mock.patch.object(sel.os, "stat", return_value=os.stat(__file__)):
            names = sel.filters_of("/fake/ffmpeg")
        self.assertIn("ass", names)
        self.assertIn("drawtext", names)


@requires_ffmpeg
class RealBuildTests(FixtureCase):
    def test_choice_agrees_with_capability_probe(self):
        # Зависит от машины: где libass есть, выбор его берёт; где нет, выбор честно говорит об этом.
        choice = sel.choose()
        self.assertIsNotNone(choice)
        self.assertEqual(choice.has_ass, sel.supports_ass(choice.path))


class ClipGuardTests(FixtureCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "clips"

    def tearDown(self):
        self._tmp.cleanup()

    def test_without_ass_subtitles_use_pillow_overlay(self):
        import json

        req = ClipRequest(0.0, 1.5, "тест", words=({"word": "привет", "start": 0.2, "end": 0.8},))
        with mock.patch.object(sel, "supports_ass", return_value=False):
            files = render_separate_clips(self.fixtures.video_av, [req], self.out,
                                          subtitles=preset_style("classic"))
        self.assertTrue(files[0].is_file())
        meta = json.loads((self.out / "clip_01.json").read_text(encoding="utf-8"))
        self.assertEqual((meta["subtitles"], meta["subtitle_backend"]), ("on", "overlay"))
        self.assertFalse((self.out / "clip_01.ass").exists())

    def test_clips_without_subtitles_still_work_without_ass(self):
        req = ClipRequest(0.0, 1.5, "тест")
        with mock.patch.object(sel, "supports_ass", return_value=False):
            files = render_separate_clips(self.fixtures.video_av, [req], self.out, subtitles=None)
        self.assertTrue(files[0].is_file())


if __name__ == "__main__":
    unittest.main()


class SystemCopiesTests(unittest.TestCase):
    def test_every_path_copy_is_listed_once(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for folder in (first, second):
                (Path(folder) / "ffmpeg").write_text("x", encoding="utf-8")
            path = os.pathsep.join([first, second, first])
            # Системные папки Homebrew не должны влиять на проверку PATH.
            with mock.patch.dict(os.environ, {"PATH": path}), \
                 mock.patch("ai_video_editor.app_platform.binaries._MACOS_EXTRA_DIRS", ()):
                found = sel.system_candidates("ffmpeg")
        self.assertEqual(found, [str(Path(first) / "ffmpeg"), str(Path(second) / "ffmpeg")])
