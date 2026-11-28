"""Точка входа: python -m ai_video_editor."""
import sys

from ai_video_editor.bootstrap import configure_environment

configure_environment()  # до импорта ui и engine

from ai_video_editor.ui.app import run  # noqa: E402


if __name__ == "__main__":
    sys.exit(run())
