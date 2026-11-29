import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.media import probe
from ai_video_editor.core.overlay import (
    Layer,
    OverlayError,
    OverlayTemplate,
    apply_to_file,
    build_plan,
    make_finisher,
    render_template_preview,
    render_text_png,
)
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _png(path: Path, color, size=(40, 40), alpha=255):
    Image.new("RGBA", size, (*color, alpha)).save(path, "PNG")
    return path


def _pixel_at(video: Path, t: float, x: int, y: int) -> tuple[int, int, int]:
    info = probe(video, FFPROBE)
    raw = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video),
                          "-vframes", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, timeout=60, check=True).stdout
    offset = (y * info.width + x) * 3
    return tuple(raw[offset:offset + 3])


class LayerValidationTests(unittest.TestCase):
    def test_unknown_kind_and_missing_source(self):
        with self.assertRaises(OverlayError):
            Layer(kind="gif").validate()
        with self.assertRaises(OverlayError):
            Layer(kind="png").validate()

    def test_text_needs_text_and_sane_size(self):
        with self.assertRaises(OverlayError):
            Layer(kind="text", text="   ").validate()
        with self.assertRaises(OverlayError):
            Layer(kind="text", text="ok", font_size=0.9).validate()
        Layer(kind="text", text="Реклама", font_size=0.05).validate()

    def test_wrong_extension_for_kind(self):
        with self.assertRaises(OverlayError):
            Layer(kind="video", source="/a.png").validate()
        with self.assertRaises(OverlayError):
            Layer(kind="png", source="/a.exe").validate()

    def test_ranges_and_timing(self):
        base = dict(kind="png", source="/a.png")
        for bad in (dict(opacity=1.5), dict(rotation=200), dict(scale=3.0), dict(start=-1),
                    dict(start=2, end=2), dict(x=3.0)):
            with self.assertRaises(OverlayError, msg=str(bad)):
                Layer(**base, **bad).validate()

    def test_colors_must_be_hex(self):
        with self.assertRaises(OverlayError):
            Layer(kind="text", text="a", color="red").validate()
        Layer(kind="text", text="a", color="#00FF10", background="#101010").validate()

    def test_template_roundtrip_ignores_unknown_fields(self):
        data = {"name": "Бренд", "layers": [{"kind": "text", "text": "Скидка", "x": 0.5, "y": 0.9,
                                              "future_field": 1}]}
        tpl = OverlayTemplate.from_dict(data)
        self.assertEqual(tpl.layers[0].text, "Скидка")
        again = OverlayTemplate.from_dict(tpl.to_dict())
        self.assertEqual(again, tpl)

    def test_template_layer_limit(self):
        layers = tuple(Layer(kind="text", text=str(i)) for i in range(13))
        with self.assertRaises(OverlayError):
            OverlayTemplate(name="много", layers=layers).validate()


class PlanTests(unittest.TestCase):
    def test_plan_has_timed_overlay_per_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = _png(Path(tmp) / "logo.png", (255, 0, 0))
            tpl = OverlayTemplate("t", (Layer(kind="logo", source=str(png), start=1, end=2),
                                        Layer(kind="text", text="Привет", y=0.9, start=0)))
            plan = build_plan(tpl, 720, 1280, 1, "base", "vfinal", Path(tmp), duration=4.0)
            self.assertEqual(plan.input_count, 2)
            self.assertIn("enable='between(t,1.000,2.000)'", plan.filters[1])
            self.assertIn("enable='gte(t,0.000)'", plan.filters[3])
            self.assertTrue(plan.filters[-1].endswith("[vfinal]"))
            self.assertEqual(plan.inputs[plan.inputs.index("-i") + 1], str(png))

    def test_missing_source_is_refused(self):
        tpl = OverlayTemplate("t", (Layer(kind="png", source="/нет/такого.png"),))
        with self.assertRaises(OverlayError):
            build_plan(tpl, 720, 1280, 1, "base", "vfinal", Path(tempfile.gettempdir()), duration=4.0)


class TextRenderTests(unittest.TestCase):
    def test_text_png_has_transparency_and_grows_with_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            short = render_text_png(Layer(kind="text", text="Ок"), 1280, Path(tmp) / "a.png")
            long = render_text_png(Layer(kind="text", text="Очень длинная реклама"), 1280, Path(tmp) / "b.png")
            a, b = Image.open(short), Image.open(long)
            self.assertEqual(a.mode, "RGBA")
            self.assertLess(a.width, b.width)
            low, high = a.getchannel("A").getextrema()
            self.assertEqual((low, high), (0, 255))


@requires_ffmpeg
class ApplyToFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # 4 с, чёрный кадр 320x320, звук 440 Гц
        self.src = self.root / "src.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=black:size=320x320:rate=25:duration=4", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(self.src)], check=True, timeout=120)

    def tearDown(self):
        self._tmp.cleanup()

    def test_png_layer_appears_only_inside_its_window(self):
        logo = _png(self.root / "red.png", (255, 0, 0), size=(60, 60))
        tpl = OverlayTemplate("ред", (Layer(kind="png", source=str(logo), x=0.5, y=0.5, scale=0.25,
                                            start=1.0, end=2.0),))
        out = apply_to_file(self.src, tpl, self.root / "out.mp4", FFMPEG, SOFTWARE_H264, FFPROBE, self.root)
        centre = (160, 160)
        before = _pixel_at(out, 0.5, *centre)
        inside = _pixel_at(out, 1.5, *centre)
        after = _pixel_at(out, 2.5, *centre)
        self.assertLess(before[0], 60)
        self.assertGreater(inside[0], 150)
        self.assertLess(after[0], 60)

    def test_opacity_blends_with_background(self):
        white = _png(self.root / "white.png", (255, 255, 255), size=(80, 80))
        tpl = OverlayTemplate("полупрозрачный", (Layer(kind="png", source=str(white), x=0.5, y=0.5, scale=0.5,
                                                       opacity=0.5),))
        out = apply_to_file(self.src, tpl, self.root / "half.mp4", FFMPEG, SOFTWARE_H264, FFPROBE, self.root)
        value = _pixel_at(out, 0.5, 160, 160)[0]
        self.assertTrue(90 <= value <= 170, value)

    def test_video_layer_ends_after_its_own_length(self):
        ad = self.root / "ad.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=red:size=160x160:rate=25:duration=1.5", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-an", str(ad)], check=True, timeout=60)
        tpl = OverlayTemplate("видео", (Layer(kind="video", source=str(ad), x=0.5, y=0.5, scale=0.5,
                                              start=1.0),))
        out = apply_to_file(self.src, tpl, self.root / "vid.mp4", FFMPEG, SOFTWARE_H264, FFPROBE, self.root)
        self.assertLess(_pixel_at(out, 0.5, 160, 160)[0], 60)
        self.assertGreater(_pixel_at(out, 1.8, 160, 160)[0], 150)
        self.assertLess(_pixel_at(out, 3.2, 160, 160)[0], 60)  # ролик закончился, кадр остаётся чёрным

    def test_original_audio_is_kept_and_source_untouched(self):
        before = self.src.read_bytes()
        logo = _png(self.root / "dot.png", (0, 255, 0), size=(20, 20))
        tpl = OverlayTemplate("звук", (Layer(kind="png", source=str(logo), start=0, end=1),))
        out = apply_to_file(self.src, tpl, self.root / "audio.mp4", FFMPEG, SOFTWARE_H264, FFPROBE, self.root)
        self.assertTrue(probe(out, FFPROBE).has_audio)
        self.assertEqual(self.src.read_bytes(), before)

    def test_text_layer_renders_into_frame(self):
        tpl = OverlayTemplate("текст", (Layer(kind="text", text="РЕКЛАМА", x=0.5, y=0.5, font_size=0.1,
                                              color="#FFFFFF"),))
        out = apply_to_file(self.src, tpl, self.root / "text.mp4", FFMPEG, SOFTWARE_H264, FFPROBE, self.root)
        lit = 0
        for x in range(0, 320, 16):
            for y in range(120, 200, 16):
                if max(_pixel_at(out, 0.5, x, y)) > 150:
                    lit += 1
        self.assertGreater(lit, 0)

    def test_empty_template_is_refused(self):
        with self.assertRaises(OverlayError):
            apply_to_file(self.src, OverlayTemplate("пусто"), self.root / "e.mp4", FFMPEG, SOFTWARE_H264, FFPROBE,
                          self.root)


@requires_ffmpeg
class SinglePassIntegrationTests(unittest.TestCase):
    """Слои попадают в тот же проход, что экспорт и Split Screen: проверяем пиксели готового файла."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.black = self.root / "black.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=black:size=180x320:rate=25:duration=4", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-an", str(self.black)], check=True, timeout=120)
        self.logo = _png(self.root / "red.png", (255, 0, 0), size=(40, 40))
        self.template = OverlayTemplate("лого", (Layer(kind="png", source=str(self.logo), x=0.5, y=0.5,
                                                       scale=0.5, start=1.0, end=2.0),))

    def tearDown(self):
        self._tmp.cleanup()

    def test_export_applies_overlay_in_the_same_pass(self):
        from ai_video_editor.core.export import ExportSettings, Segment, export

        out = self.root / "exp.mp4"
        seg = Segment(path=str(self.black), kind="video", start=0.0, end=4.0, has_audio=False)
        export([seg], ExportSettings(aspect="9:16", short_side=720), SOFTWARE_H264, out, FFMPEG,
               overlay=self.template, text_dir=self.root)
        info = probe(out, FFPROBE)
        cx, cy = info.width // 2, info.height // 2
        self.assertLess(_pixel_at(out, 0.5, cx, cy)[0], 60)
        self.assertGreater(_pixel_at(out, 1.5, cx, cy)[0], 150)
        self.assertLess(_pixel_at(out, 3.0, cx, cy)[0], 60)

    def test_export_without_overlay_is_unchanged(self):
        from ai_video_editor.core.export import ExportSettings, Segment, export

        out = self.root / "plain.mp4"
        seg = Segment(path=str(self.black), kind="video", start=0.0, end=2.0, has_audio=False)
        export([seg], ExportSettings(aspect="9:16", short_side=720), SOFTWARE_H264, out, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertLess(_pixel_at(out, 1.5, info.width // 2, info.height // 2)[0], 60)

    def test_split_screen_preview_and_render_show_overlay(self):
        from ai_video_editor.core.split_screen import SplitSource, render_preview, render_split

        srcs = [SplitSource(str(self.black), 0, 4), SplitSource(str(self.black), 0, 4)]
        out = self.root / "split.mp4"
        render_split(srcs, "top_bottom", ExportSettings_for_split(), SOFTWARE_H264, out, FFMPEG,
                     overlay=self.template, text_dir=self.root)
        info = probe(out, FFPROBE)
        self.assertLess(_pixel_at(out, 0.5, info.width // 2, info.height // 2)[0], 60)
        self.assertGreater(_pixel_at(out, 1.5, info.width // 2, info.height // 2)[0], 150)
        png = render_preview(srcs, "top_bottom", ExportSettings_for_split(), self.root / "p.png", FFMPEG,
                             at=1.5, overlay=self.template, text_dir=self.root)
        pixels = Image.open(png).convert("RGB")
        self.assertGreater(pixels.getpixel((pixels.width // 2, pixels.height // 2))[0], 150)


@requires_ffmpeg
class FinisherTests(unittest.TestCase):
    def test_finisher_replaces_the_clip_with_an_overlaid_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "clip_01.partial.mp4"
            subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                            "-i", "color=c=black:size=180x320:rate=25:duration=2", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-an", str(src)], check=True, timeout=60)
            logo = _png(root / "w.png", (255, 255, 255), size=(30, 30))
            tpl = OverlayTemplate("ф", (Layer(kind="png", source=str(logo), scale=0.5, start=0, end=1),))
            finish = make_finisher(tpl, FFMPEG, FFPROBE, SOFTWARE_H264, root)
            out = finish(src)
            self.assertEqual(out.name, "clip_01.partial.ad.mp4")
            self.assertFalse(src.exists())
            self.assertGreater(_pixel_at(out, 0.5, 90, 160)[0], 120)

    def test_no_template_means_no_finisher(self):
        self.assertIsNone(make_finisher(None, FFMPEG, FFPROBE, SOFTWARE_H264, Path(".")))
        self.assertIsNone(make_finisher(OverlayTemplate("пусто"), FFMPEG, FFPROBE, SOFTWARE_H264, Path(".")))


@requires_ffmpeg
class TemplatePreviewTests(unittest.TestCase):
    def test_preview_frame_shows_the_layer_on_grey(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tpl = OverlayTemplate("п", (Layer(kind="text", text="Реклама", font_size=0.08, y=0.5),
                                        Layer(kind="png", source=str(_png(root / "r.png", (255, 0, 0),
                                                                          size=(100, 100))),
                                              x=0.2, y=0.2, scale=0.2)))
            png = render_template_preview(tpl, root / "prev.png", FFMPEG, root, at=0.5)
            img = Image.open(png).convert("RGB")
            self.assertEqual(img.size, (540, 960))
            red_x, red_y = int(540 * 0.2), int(960 * 0.2)
            self.assertGreater(img.getpixel((red_x, red_y))[0], 200)  # красный логотип
            self.assertLess(img.getpixel((5, 900))[0], 120)  # фон серый, без слоёв


def ExportSettings_for_split():
    from ai_video_editor.core.export import ExportSettings

    return ExportSettings(aspect="9:16", short_side=720)


if __name__ == "__main__":
    unittest.main()
