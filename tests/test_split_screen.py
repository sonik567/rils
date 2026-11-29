import struct
import subprocess
import tempfile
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
    output_duration,
    render_preview,
    render_split,
    shift_pan,
    validate,
)
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _solid(path: Path, color: str, seconds: float) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"color=c={color}:size=320x240:rate=25:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True, timeout=60)


def _rgb_at(video: Path, x: int, y: int, width: int, height: int) -> tuple[int, int, int]:
    raw = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", "0.5", "-i", str(video),
                          "-vframes", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, timeout=60, check=True).stdout
    offset = (y * width + x) * 3
    return tuple(raw[offset:offset + 3])


def _png_size(path: Path) -> tuple[int, int]:
    with open(path, "rb") as handle:
        header = handle.read(24)
    return struct.unpack(">II", header[16:24])


class PanTests(unittest.TestCase):
    def test_shift_pan_is_clamped(self):
        self.assertAlmostEqual(shift_pan(0.5, 0.2), 0.7)
        self.assertEqual(shift_pan(0.9, 0.5), 1.0)
        self.assertEqual(shift_pan(0.1, -0.5), 0.0)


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

    def test_rejects_bad_zoom_pan_volume_and_ratio(self):
        with self.assertRaises(SplitError):
            validate(self._pair(zoom=0.5), "top_bottom", 0)
        with self.assertRaises(SplitError):
            validate(self._pair(zoom=4.0), "top_bottom", 0)
        with self.assertRaises(SplitError):
            validate(self._pair(pan_x=1.5), "top_bottom", 0)
        with self.assertRaises(SplitError):
            validate(self._pair(volume=2.5), "top_bottom", 0)
        with self.assertRaises(SplitError):
            validate(self._pair(), "top_bottom", 0, ratio=0.95)
        with self.assertRaises(SplitError):
            validate(self._pair(), "top_bottom", 0, duration_mode="custom", custom_duration=0.1)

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
        args, _ = build_args(self._pair(), "top_bottom", ExportSettings(), SOFTWARE_H264, Path("/o.mp4"),
                             audio_index=1)
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("anullsrc", graph)

    def test_zoom_and_pan_are_in_graph(self):
        args, _ = build_args(self._pair(zoom=2.0, pan_x=0.2, pan_y=0.8), "top_bottom", ExportSettings(),
                             SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("scale=2160:1920", graph)  # ячейка 1080x960, увеличена вдвое
        self.assertIn("(in_w-out_w)*0.2000", graph)
        self.assertIn("(in_h-out_h)*0.8000", graph)

    def test_volume_and_mute_are_in_audio_chain(self):
        loud = [SplitSource("/a.mp4", 0, 5, True, volume=1.5), SplitSource("/b.mp4", 0, 4, False)]
        args, _ = build_args(loud, "top_bottom", ExportSettings(), SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("volume=1.500", graph)
        muted = [SplitSource("/a.mp4", 0, 5, True, muted=True), SplitSource("/b.mp4", 0, 4, False)]
        args, _ = build_args(muted, "top_bottom", ExportSettings(), SOFTWARE_H264, Path("/o.mp4"))
        graph = args[args.index("-filter_complex") + 1]
        self.assertNotIn("volume=", graph)
        self.assertIn("anullsrc", graph)

    def test_ratio_changes_cell_heights(self):
        args, _ = build_args(self._pair(), "top_bottom", ExportSettings(), SOFTWARE_H264, Path("/o.mp4"),
                             ratio=0.7)
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("scale=1080:1344", graph)  # 70 % от 1920 = 1344

    def test_output_duration_modes(self):
        srcs = [SplitSource("/a.mp4", 0, 5), SplitSource("/b.mp4", 0, 2)]
        self.assertAlmostEqual(output_duration(srcs, "shortest"), 2.0)
        self.assertAlmostEqual(output_duration(srcs, "longest"), 5.0)
        self.assertAlmostEqual(output_duration(srcs, "custom", 3.5), 3.5)


@requires_ffmpeg
class SplitGeometryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.red = self.root / "red.mp4"
        self.blue = self.root / "blue.mp4"
        _solid(self.red, "red", 3)
        _solid(self.blue, "blue", 1)

    def tearDown(self):
        self._tmp.cleanup()

    def _sources(self, **kw):
        return [SplitSource(str(self.red), 0.0, 3.0, False, **kw), SplitSource(str(self.blue), 0.0, 1.0, False)]

    def test_ratio_70_30_sets_cell_heights(self):
        out = self.root / "r.mp4"
        render_split(self._sources(), "top_bottom", ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG,
                     ratio=0.7)
        top = _rgb_at(out, 100, 600, 720, 1280)  # верхние 70 % кадра — красный фрагмент
        lower = _rgb_at(out, 100, 1100, 720, 1280)  # ниже границы — синий
        self.assertGreater(top[0], 150)
        self.assertGreater(lower[2], 150)

    def test_shorter_clip_loops_to_longest(self):
        out = self.root / "loop.mp4"
        render_split(self._sources(), "top_bottom", ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG,
                     duration_mode="longest")
        self.assertAlmostEqual(probe(out, FFPROBE).duration, 3.0, delta=0.3)

    def test_custom_duration_is_respected(self):
        out = self.root / "custom.mp4"
        render_split(self._sources(), "top_bottom", ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG,
                     duration_mode="custom", custom_duration=2.0)
        self.assertAlmostEqual(probe(out, FFPROBE).duration, 2.0, delta=0.3)

    def test_muted_source_gives_silent_track(self):
        out = self.root / "mute.mp4"
        srcs = [SplitSource(str(self.red), 0.0, 3.0, True, muted=True), SplitSource(str(self.blue), 0.0, 1.0, False)]
        render_split(srcs, "top_bottom", ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG)
        self.assertTrue(probe(out, FFPROBE).has_audio)  # дорожка есть, но пустая (anullsrc)

    def test_preview_frame_matches_export_size_and_layout(self):
        png = render_preview(self._sources(), "top_bottom", ExportSettings(short_side=720), self.root / "p.png",
                             FFMPEG, at=0.5, ratio=0.6)
        self.assertEqual(_png_size(png), (720, 1280))

    def test_preview_frame_is_refused_for_bad_input(self):
        with self.assertRaises(SplitError):
            render_preview([SplitSource(str(self.root / "missing.mp4"), 0, 2),
                            SplitSource(str(self.blue), 0, 1)],
                           "top_bottom", ExportSettings(short_side=720), self.root / "bad.png", FFMPEG)

    def test_invalid_output_is_not_left_behind(self):
        out = self.root / "fail.mp4"
        bad = [SplitSource(str(self.root / "missing.mp4"), 0, 2), SplitSource(str(self.blue), 0, 1)]
        with self.assertRaises(Exception):
            render_split(bad, "top_bottom", ExportSettings(short_side=720), SOFTWARE_H264, out, FFMPEG)
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob("*.partial.mp4")))


class SplitSourceFixtureTests(FixtureCase):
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
        render_split(sources, "left_right", ExportSettings(aspect="16:9", short_side=720), SOFTWARE_H264, out,
                     FFMPEG)
        info = probe(out, FFPROBE)
        self.assertEqual((info.width, info.height), (1280, 720))


if __name__ == "__main__":
    unittest.main()
