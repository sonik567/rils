"""Отдельные ролики из выбранных моментов: реальный рендер через движок ViralCut на фикстурах."""
import os
import tempfile
import threading
import unittest
from pathlib import Path

os.environ.setdefault("VIRALCUT_DATA", str(Path(tempfile.mkdtemp(prefix="aive-engine-clips-")) / "data"))

from ai_video_editor.core.clips import ClipRequest, render_separate_clips  # noqa: E402
from ai_video_editor.core.process import Cancelled, run_capture  # noqa: E402
from tests.support import FFPROBE, FixtureCase, requires_ffmpeg  # noqa: E402


def _probe(path: Path) -> tuple[float, int, int]:
    out = run_capture([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                       "stream=width,height:format=duration", "-of", "csv=p=0", str(path)])
    lines = [line for line in out.strip().splitlines() if line]
    w, h = map(int, lines[0].split(","))
    return float(lines[-1].split(",")[-1]), w, h


@requires_ffmpeg
class SeparateClipsTests(FixtureCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "clips"

    def tearDown(self):
        self._tmp.cleanup()

    def test_each_moment_becomes_its_own_file(self):
        requests = [ClipRequest(0.0, 1.5, "первый"), ClipRequest(1.0, 2.5, "второй")]
        progress: list[float] = []
        files = render_separate_clips(self.fixtures.video_av, requests, self.out,
                                      on_progress=lambda f, _t: progress.append(f))
        self.assertEqual([f.name for f in files], ["clip_01.mp4", "clip_02.mp4"])
        for f in files:
            self.assertTrue(f.is_file())
        self.assertEqual(progress[-1], 1.0)
        self.assertFalse(list(self.out.glob("*.partial.mp4")))

    def test_durations_match_requested_ranges(self):
        requests = [ClipRequest(0.0, 1.5), ClipRequest(1.0, 2.5)]
        files = render_separate_clips(self.fixtures.video_av, requests, self.out)
        for req, f in zip(requests, files):
            duration, _w, _h = _probe(f)
            self.assertAlmostEqual(duration, req.end - req.start, delta=0.2, msg=f.name)

    def test_vertical_aspect_is_applied(self):
        files = render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 1.5)], self.out, aspect="9:16")
        _d, w, h = _probe(files[0])
        self.assertGreater(h, w)
        self.assertAlmostEqual(h / w, 16 / 9, delta=0.02)

    def test_metadata_keeps_source_timecodes(self):
        import json

        render_separate_clips(self.fixtures.video_av, [ClipRequest(0.5, 2.0, "тест", 7.5, "текст")], self.out)
        meta = json.loads((self.out / "clip_01.json").read_text(encoding="utf-8"))
        self.assertEqual((meta["start"], meta["end"], meta["title"]), (0.5, 2.0, "тест"))
        self.assertEqual(meta["file"], "clip_01.mp4")

    def test_cancel_before_start_creates_nothing(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 1.5)], self.out, cancel=cancel)
        self.assertFalse(list(self.out.glob("*.mp4")) if self.out.exists() else [])

    def test_cancel_during_second_clip_keeps_finished_files(self):
        cancel = threading.Event()
        requests = [ClipRequest(0.0, 1.5, "первый"), ClipRequest(1.0, 2.5, "второй")]

        def on_progress(fraction: float, text: str) -> None:
            # Отмена приходит во время второго ролика, когда ffmpeg уже работает.
            if text.startswith("Ролик 2") and fraction > 0:
                cancel.set()

        with self.assertRaises(Cancelled):
            render_separate_clips(self.fixtures.video_av, requests, self.out,
                                  on_progress=on_progress, cancel=cancel)
        self.assertTrue((self.out / "clip_01.mp4").is_file(), "готовый ролик не должен пропасть")
        self.assertFalse((self.out / "clip_02.mp4").exists())
        self.assertFalse(list(self.out.glob("*.partial.mp4")))

    def test_invalid_input_rejected(self):
        with self.assertRaises(ValueError):
            render_separate_clips(self.fixtures.video_av, [], self.out)
        with self.assertRaises(ValueError):
            render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 0.5)], self.out)
        with self.assertRaises(ValueError):
            render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 1.5)], self.out, aspect="21:9")
        with self.assertRaises(ValueError):
            render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 1.5)], self.out, mode="magic")


if __name__ == "__main__":
    unittest.main()
