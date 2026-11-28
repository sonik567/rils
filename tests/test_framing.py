import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings, Segment, build_args, export
from ai_video_editor.core.media import probe
from ai_video_editor.core.timeline import Timeline, TimelineError, TimelineItem
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


class FramingModelTests(unittest.TestCase):
    def test_unknown_framing_is_refused(self):
        t = Timeline()
        with self.assertRaises(TimelineError):
            t.add(TimelineItem("/a.mp4", "video", 0, 5, framing="zoom"))

    def test_focus_is_passed_to_segments_and_face_uses_crop_path(self):
        t = Timeline([TimelineItem("/a.mp4", "video", 0, 5, framing="left"),
                      TimelineItem("/a.mp4", "video", 0, 5, framing="face")])
        crop = {"x": [0], "y": [0], "times": [0], "crop_w": 100, "crop_h": 100, "source": [640, 360]}
        segs = t.to_segments({1: crop})
        self.assertEqual(segs[0].focus, "left")
        self.assertIsNone(segs[0].crop_path)
        self.assertEqual(segs[1].focus, "center")
        self.assertEqual(segs[1].crop_path, crop)

    def test_default_graph_is_unchanged_for_center(self):
        seg = Segment("/a.mp4", "video", 0, 2, has_audio=True)
        args = build_args([seg], ExportSettings(short_side=720), SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("crop=720:1280,", graph)  # без явных координат, как раньше

    def test_focus_adds_explicit_crop_position(self):
        seg = Segment("/a.mp4", "video", 0, 2, has_audio=True, focus="right")
        args = build_args([seg], ExportSettings(short_side=720), SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("in_w-out_w", graph)


@requires_ffmpeg
class FramingRenderTests(FixtureCase):
    def test_left_focus_export_has_target_size(self):
        out = Path(self._tmp) / "left.mp4"
        seg = Segment(str(self.fixtures.video_av), "video", 0.0, 2.0, has_audio=True, focus="left")
        export([seg], ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertEqual((info.width, info.height), (720, 1280))

    def test_crop_path_export_uses_dynamic_window(self):
        out = Path(self._tmp) / "face.mp4"
        # Окно 202x360 из кадра 640x360 плавно уходит влево-вправо.
        crop = {"x": [0.0, 438.0], "y": [0.0, 0.0], "times": [0.0, 2.0], "crop_w": 202, "crop_h": 360,
                "source": [640, 360]}
        seg = Segment(str(self.fixtures.video_av), "video", 0.0, 2.0, has_audio=True, crop_path=crop)
        export([seg], ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertEqual((info.width, info.height), (720, 1280))
        self.assertAlmostEqual(info.duration, 2.0, delta=0.2)


if __name__ == "__main__":
    unittest.main()
