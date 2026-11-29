"""Звук рекламных видеослоёв: смешивание с основным звуком, громкость, время появления.

Проверка на настоящем ffmpeg: в декодированном звуке ищется мощность нужных частот (алгоритм Гёрцеля).
"""
import math
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.overlay import Layer, OverlayError, OverlayTemplate, apply_to_file, build_plan
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")
RATE = 16000


def _goertzel_power(samples: list[float], freq: float, rate: int = RATE) -> float:
    k = 2.0 * math.cos(2.0 * math.pi * freq / rate)
    s_prev = s_prev2 = 0.0
    for x in samples:
        s = x + k * s_prev - s_prev2
        s_prev2, s_prev = s_prev, s
    return s_prev2 ** 2 + s_prev ** 2 - k * s_prev * s_prev2


def _level(samples: list[float], freq: float) -> float:
    """Нормированная мощность тона: для синуса амплитуды A даёт примерно A². Не зависит от длины."""
    n = len(samples)
    return 4.0 * _goertzel_power(samples, freq) / (n * n) if n else 0.0


def _pcm_mono(path: Path) -> list[float]:
    raw = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1",
                          "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True, timeout=120, check=True).stdout
    count = len(raw) // 2
    return [v / 32768.0 for v in struct.unpack(f"<{count}h", raw[:count * 2])]


def _make(path: Path, *, seconds: float, freq: float | None, color: str) -> Path:
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=25:d={seconds}"]
    if freq is None:
        args += ["-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=mono", "-t", f"{seconds}"]
    else:
        args += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate={RATE}:duration={seconds}"]
    args += ["-c:v", SOFTWARE_H264.name, "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    subprocess.run(args, check=True, timeout=120)
    return path


class AudioLayerModelTests(unittest.TestCase):
    def test_audio_and_volume_round_trip(self):
        layer = Layer(kind="video", source="/tmp/a.mp4", audio=True, volume=0.5)
        restored = Layer.from_dict(layer.to_dict())
        self.assertTrue(restored.audio)
        self.assertEqual(restored.volume, 0.5)

    def test_old_layer_without_audio_fields_loads_with_defaults(self):
        old = {"kind": "image", "source": "/tmp/a.png", "x": 0.5, "y": 0.5, "scale": 0.3, "opacity": 1.0,
               "rotation": 0.0, "start": 0.0, "end": None, "color": "#FFFFFF", "background": "",
               "font_size": 0.05, "name": ""}
        loaded = Layer.from_dict(old)
        self.assertFalse(loaded.audio)
        self.assertEqual(loaded.volume, 1.0)

    def test_audio_only_for_video_layers(self):
        with self.assertRaises(OverlayError):
            Layer(kind="image", source="/tmp/a.png", audio=True).validate()

    def test_volume_range(self):
        with self.assertRaises(OverlayError):
            Layer(kind="video", source="/tmp/a.mp4", audio=True, volume=2.5).validate()
        with self.assertRaises(OverlayError):
            Layer(kind="video", source="/tmp/a.mp4", audio=True, volume=-0.1).validate()


class AudioPlanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.src = Path(self._tmp.name) / "ad.mp4"
        self.src.write_bytes(b"not really")  # build_plan проверяет только наличие файла и звук по probe

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_audio_layers_means_no_audio_output(self):
        plan = build_plan([Layer(kind="text", text="привет")], 320, 240, 1, "base", "vfinal",
                          Path(self._tmp.name), duration=5.0, audio_in="aout")
        self.assertIsNone(plan.audio_out)
        self.assertFalse(any("amix" in f for f in plan.filters))

    def test_audio_layer_is_mixed_without_reducing_main(self):
        from unittest import mock
        layer = Layer(kind="video", source=str(self.src), audio=True, volume=0.8, start=1.5)
        with mock.patch("ai_video_editor.core.overlay._probe_has_audio", return_value=True):
            plan = build_plan([layer], 320, 240, 1, "base", "vfinal", Path(self._tmp.name), duration=6.0,
                              audio_in="aout", audio_out_label="aout")
        self.assertEqual(plan.audio_out, "aout")
        joined = ";".join(plan.filters)
        self.assertIn("adelay=1500:all=1", joined)
        self.assertIn("volume=0.800", joined)
        self.assertIn("amix=inputs=2:duration=first", joined)
        self.assertIn("normalize=0", joined)

    def test_audio_without_main_audio_is_trimmed_to_duration(self):
        from unittest import mock
        layer = Layer(kind="video", source=str(self.src), audio=True)
        with mock.patch("ai_video_editor.core.overlay._probe_has_audio", return_value=True):
            plan = build_plan([layer], 320, 240, 1, "base", "vfinal", Path(self._tmp.name), duration=4.0)
        self.assertEqual(plan.audio_out, "adout")
        self.assertFalse(any("amix" in f for f in plan.filters))  # один источник — без смешивания
        self.assertTrue(any("atrim=0:4.000" in f for f in plan.filters))

    def test_layer_starting_after_main_has_no_audio(self):
        from unittest import mock
        layer = Layer(kind="video", source=str(self.src), audio=True, start=10.0)
        with mock.patch("ai_video_editor.core.overlay._probe_has_audio", return_value=True):
            plan = build_plan([layer], 320, 240, 1, "base", "vfinal", Path(self._tmp.name), duration=4.0)
        self.assertIsNone(plan.audio_out)

    def test_preview_without_audio_skips_ad_sound(self):
        from unittest import mock
        layer = Layer(kind="video", source=str(self.src), audio=True)
        with mock.patch("ai_video_editor.core.overlay._probe_has_audio", return_value=True):
            plan = build_plan([layer], 320, 240, 1, "base", "vfinal", Path(self._tmp.name), duration=4.0,
                              with_audio=False)
        self.assertIsNone(plan.audio_out)

    def test_video_without_audio_stream_is_refused_with_clear_message(self):
        from unittest import mock
        layer = Layer(kind="video", source=str(self.src), audio=True)
        with mock.patch("ai_video_editor.core.overlay._probe_has_audio", return_value=False):
            with self.assertRaises(OverlayError) as ctx:
                build_plan([layer], 320, 240, 1, "base", "vfinal", Path(self._tmp.name), duration=4.0)
        self.assertIn("нет звука", str(ctx.exception))


@requires_ffmpeg
class AudioRenderTests(unittest.TestCase):
    """Настоящий ffmpeg: главный звук 440 Гц, рекламный звук 1000 Гц с 2-й секунды."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.main = _make(root / "main.mp4", seconds=4.0, freq=440.0, color="blue")
        cls.ad = _make(root / "ad.mp4", seconds=4.0, freq=1000.0, color="red")
        cls.silent_ad = _make(root / "silent_ad.mp4", seconds=4.0, freq=None, color="green")
        cls.root = root

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _render(self, layers, name, main=None):
        out = self.root / f"{name}.mp4"
        apply_to_file(main or self.main, OverlayTemplate(name="реклама", layers=tuple(layers)), out,
                      FFMPEG, SOFTWARE_H264, FFPROBE, self.root / "text")
        return out

    def _halves(self, path: Path):
        samples = _pcm_mono(path)
        half = len(samples) // 2
        first, second = samples[:half], samples[half:]
        return {
            "main_first": _level(first, 440.0),
            "ad_first": _level(first, 1000.0),
            "ad_second": _level(second, 1000.0),
            "main_second": _level(second, 440.0),
        }

    def test_ad_sound_appears_from_its_start_and_main_stays(self):
        source_powers = self._halves(self.main)
        out = self._render([Layer(kind="video", source=str(self.ad), audio=True, start=2.0)], "with_ad")
        powers = self._halves(out)
        self.assertGreater(powers["ad_second"], 20 * max(powers["ad_first"], 1e-9))
        self.assertGreater(powers["ad_second"], 1e-3)  # тон 0.125 даёт уровень около 0.016
        # Основной звук не уменьшился: мощность 440 Гц близка к исходной.
        for part in ("main_first", "main_second"):
            ratio = powers[part] / source_powers[part]
            self.assertGreater(ratio, 0.5, part)
            self.assertLess(ratio, 2.0, part)

    def test_layer_without_audio_flag_adds_no_sound(self):
        out = self._render([Layer(kind="video", source=str(self.ad), audio=False, start=0.0)], "no_audio_flag")
        powers = self._halves(out)
        self.assertLess(powers["ad_second"], 1e-6)

    def test_volume_scales_ad_sound(self):
        loud = self._render([Layer(kind="video", source=str(self.ad), audio=True, start=0.0, volume=1.0)], "vol_1")
        quiet = self._render([Layer(kind="video", source=str(self.ad), audio=True, start=0.0, volume=0.25)], "vol_q")
        ratio = self._halves(quiet)["ad_first"] / self._halves(loud)["ad_first"]
        self.assertGreater(ratio, 0.03)
        self.assertLess(ratio, 0.2)  # громкость 0.25 по амплитуде даёт около 1/16 мощности

    def test_silent_ad_with_audio_on_still_renders(self):
        out = self._render([Layer(kind="video", source=str(self.silent_ad), audio=True, start=1.0)], "silent_ad")
        self.assertTrue(out.exists())
        self.assertGreater(self._halves(out)["main_first"], 1e-3)


if __name__ == "__main__":
    unittest.main()
