import tempfile
import threading
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings, Segment, build_args, estimate_size_bytes, export, frame_size
from ai_video_editor.core.process import Cancelled, run_capture
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")
SOFTWARE_H265 = next(e for e in ENCODERS if e.name == "libx265")


class FrameSizeTests(unittest.TestCase):
    def test_sizes_for_each_aspect(self):
        self.assertEqual(frame_size("9:16", 1080), (1080, 1920))
        self.assertEqual(frame_size("16:9", 1080), (1920, 1080))
        self.assertEqual(frame_size("1:1", 720), (720, 720))
        self.assertEqual(frame_size("4:5", 1080), (1080, 1350))
        self.assertEqual(frame_size("9:16", 2160), (2160, 3840))

    def test_dimensions_are_even(self):
        for aspect in ("9:16", "16:9", "1:1", "4:5"):
            for side in (720, 1080, 1440, 2160):
                w, h = frame_size(aspect, side)
                self.assertEqual((w % 2, h % 2), (0, 0), (aspect, side))

    def test_invalid_settings_rejected(self):
        with self.assertRaises(ValueError):
            ExportSettings(fps=24)
        with self.assertRaises(ValueError):
            ExportSettings(codec="av1")
        with self.assertRaises(ValueError):
            ExportSettings(aspect="21:9")

    def test_estimate_grows_with_duration_and_quality(self):
        small = estimate_size_bytes(10, ExportSettings(short_side=720, fps=30))
        big = estimate_size_bytes(10, ExportSettings(short_side=2160, fps=60))
        self.assertGreater(big, small)
        self.assertEqual(estimate_size_bytes(20, ExportSettings()), 2 * estimate_size_bytes(10, ExportSettings()))


class BuildArgsTests(unittest.TestCase):
    def test_silent_clip_gets_generated_audio(self):
        segs = [Segment("/x/a.mp4", "video", 0, 1, has_audio=False)]
        args = build_args(segs, ExportSettings(), SOFTWARE_H264, Path("/out.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("anullsrc", graph)
        self.assertIn("concat=n=1", graph)

    def test_h265_gets_hvc1_tag(self):
        segs = [Segment("/x/a.mp4", "video", 0, 1, has_audio=True)]
        args = build_args(segs, ExportSettings(codec="h265"), SOFTWARE_H265, Path("/out.mp4"))
        self.assertIn("hvc1", args)

    def test_empty_timeline_rejected(self):
        with self.assertRaises(ValueError):
            build_args([], ExportSettings(), SOFTWARE_H264, Path("/out.mp4"))

    def test_zero_length_segment_rejected(self):
        with self.assertRaises(ValueError):
            build_args([Segment("/x.mp4", "video", 2, 2)], ExportSettings(), SOFTWARE_H264, Path("/o.mp4"))


@requires_ffmpeg
class ExportRunTests(FixtureCase):
    def _probe_stream(self, path: Path, stream: str, entries: str) -> str:
        return run_capture(
            [FFPROBE, "-v", "error", "-select_streams", stream, "-show_entries", entries,
             "-of", "default=nw=1:nk=1", str(path)]
        ).strip()  # fmt: skip

    def test_mixed_timeline_exports_expected_duration_and_size(self):
        segments = [
            Segment(str(self.fixtures.video_av), "video", 0.5, 2.5, has_audio=True),  # 2 с
            Segment(str(self.fixtures.image), "image", 0, 1.5),  # 1.5 с
            Segment(str(self.fixtures.video_silent), "video", 0, 1, has_audio=False),  # 1 с
        ]
        settings = ExportSettings(aspect="9:16", short_side=720, fps=30, codec="h264")
        progress: list[float] = []
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "result.mp4"
            export(segments, settings, SOFTWARE_H264, out, FFMPEG, on_progress=progress.append)

            self.assertTrue(out.is_file())
            self.assertFalse(list(Path(tmp).glob("*.partial*")), "временный файл должен быть убран")
            duration = float(self._probe_stream(out, "v:0", "format=duration"))
            self.assertAlmostEqual(duration, 4.5, delta=0.15)
            self.assertEqual(self._probe_stream(out, "v:0", "stream=width,height").split("\n"), ["720", "1280"])
            self.assertEqual(self._probe_stream(out, "v:0", "stream=r_frame_rate"), "30/1")
            self.assertTrue(self._probe_stream(out, "a:0", "stream=codec_name"))

        self.assertTrue(progress, "прогресс должен передаваться")
        self.assertEqual(progress[-1], 1.0)
        self.assertEqual(progress, sorted(progress))

    def test_h265_export(self):
        segments = [Segment(str(self.fixtures.video_silent), "video", 0, 1)]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "hevc.mp4"
            export(segments, ExportSettings(codec="h265", short_side=720), SOFTWARE_H265, out, FFMPEG)
            self.assertEqual(self._probe_stream(out, "v:0", "stream=codec_name"), "hevc")

    def test_cancel_removes_partial_file(self):
        segments = [Segment(str(self.fixtures.video_av), "video", 0, 3, has_audio=True)]
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "cancelled.mp4"
            with self.assertRaises(Cancelled):
                export(segments, ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG, cancel=cancel)
            self.assertFalse(out.exists())
            self.assertFalse(list(Path(tmp).iterdir()))


if __name__ == "__main__":
    unittest.main()
