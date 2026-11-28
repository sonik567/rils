"""Общее состояние приложения, которое передаётся страницам."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ai_video_editor.core.encoders import Encoder, EncoderCheck, NoEncoderError, choose_encoder
from ai_video_editor.core.resources import ResourceGovernor
from ai_video_editor.storage.db import Database


@dataclass
class AppContext:
    db: Database
    ffmpeg: str | None
    ffprobe: str | None
    thumbs_dir: Path
    encoder_cache: Path
    # None, пока идёт проверка энкодеров при запуске.
    encoder_checks: list[EncoderCheck] | None = None
    governor: ResourceGovernor = field(default_factory=ResourceGovernor)

    @property
    def tools_ready(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    def encoder_for(self, codec: str) -> Encoder | None:
        if not self.encoder_checks:
            return None
        overrides = self.db.get_setting("encoder_overrides", {}) or {}
        try:
            return choose_encoder(self.encoder_checks, codec, overrides.get(codec))
        except NoEncoderError:
            return None
