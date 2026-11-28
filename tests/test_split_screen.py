import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.media import probe
from ai_video_editor.core.split_screen import (
    SplitError,
    SplitSource,
    build_args,
    default_layout,
    render_split,
    validate,
)
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


class SplitValidationTests(unittest.TestCase):
    def _pair(self, **kw):
        return [SplitSource("/a.mp4", 0, 5, True), SplitSource("/b.mp4", 1, 4, False, **kw)]

    def test_needs_exactly_two_sources(self):
        with self.assertRaises(SplitError):
            validate([SplitSource("/a.mp4", 0, 5)], "top_bottom", 0)

    def test_rejects_unknown_layout_focus_and_short_cells(self):
        with self.assertRaises(SplitError):
            validate(self._pair(), "diagonal", 0)
        with self.assertRaises(SplitError):
            validate(self._pair(focus="middle"), "top_bottom", 0)
        with self.assertRaises(SplitError):
            validate([SplitSource("/a.mp4", 0, 0.2), SplitSource("/b.mp4", 0, 5)], "top_bottom", 0)
        with self.assertRaises(SplitError):
            validate(self._pair(), "top_bottom", 5)

    def test_default_layout_follows_aspect(self):
        self.assertEqual(default_layout("9:16"), "top_bottom")
        self.assertEqual(default_layout("16:9"), "left_right")

    def test_graph_uses_stack_and_duration_of_shortest(self):
        args, duration = build_args(self._pair(), "top_bottom", ExportSettings(), SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("vstack=inputs=2", graph)
        self.assertAlmostEqual(duration, 3.0)  # 5 с и 3 с — берём короткий
        self.assertIn("scale=1080:960", graph)  # ячейка 1080x960 для 9:16 на 1080

    def test_left_right_cells_are_side_by_side(self):
        args, _ = build_args(self._pair(focus="right"), "left_right", ExportSettings(aspect="16:9"),
                             SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("hstack=inputs=2", graph)
        self.assertIn("in_w-out_w", graph)

    def test_silent_chosen_source_gets_generated_audio(self):
        args, _ = build_args(self._pair(), "top_bottom", ExportSettings(), SOFTWARE_H264, Path("/o.mp4"), audio_index=1)
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("anullsrc", graph)


@requires_ffmpeg
class SplitRenderTests(FixtureCase):
    def test_vertical_split_has_frame_size_duration_and_audio(self):
        out = Path(self._tmp) / "split.mp4"
        sources = [
            SplitSource(str(self.fixtures.video_av), 0.0, 3.0, True),
            SplitSource(str(self.fixtures.video_silent), 0.0, 2.0, False),
        ]
        render_split(sources, "top_bottom", ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertEqual((info.width, info.height), (720, 1280))
        self.assertAlmostEqual(info.duration, 2.0, delta=0.2)
        self.assertTrue(info.has_audio)
        self.assertFalse(list(Path(self._tmp).glob("*.partial.mp4")))

    def test_horizontal_split_frame_size(self):
        out = Path(self._tmp) / "split16.mp4"
        sources = [
            SplitSource(str(self.fixtures.video_av), 0.0, 2.0, True, focus="left"),
            SplitSource(str(self.fixtures.video_silent), 0.0, 2.0, False, focus="right"),
        ]
        render_split(sources, "left_right", ExportSettings(aspect="16:9", short_side=720), SOFTWARE_H264, out, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertEqual((info.width, info.height), (1280, 720))


if __name__ == "__main__":
    unittest.main()
