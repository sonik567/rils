#!/usr/bin/env bash
# Установка и запуск AI Video Editor на Mac с Apple Silicon (M1/M2/M3...).
#
#   bash scripts/macos_m1_setup_and_run.sh            установить, проверить, запустить
#   bash scripts/macos_m1_setup_and_run.sh --test     только установить и прогнать тесты
#   bash scripts/macos_m1_setup_and_run.sh --setup    только установить зависимости
#
# Скрипт ничего не делает с системой за пределами Homebrew и папки .venv-arm64 проекта.
set -euo pipefail

MODE="${1:-run}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$ROOT/.venv-arm64"

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m ok\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

# 1. Система ---------------------------------------------------------------
say "Проверка системы"
[[ "$(uname -s)" == "Darwin" ]] || die "Этот скрипт только для macOS."

ARCH="$(uname -m)"
[[ "$ARCH" == "arm64" ]] || die "Процессор $ARCH. Нужен Apple Silicon (arm64). Для Intel Mac используйте отдельную инструкцию."
ok "Процессор: arm64"

# sysctl.proc_translated = 1 означает, что терминал работает через Rosetta.
if [[ "$(sysctl -n sysctl.proc_translated 2>/dev/null || echo 0)" == "1" ]]; then
  die "Терминал запущен через Rosetta. Закройте его, затем: Terminal → Get Info → снимите «Open using Rosetta», и запустите скрипт снова."
fi
ok "Нативный режим (без Rosetta)"

MACOS_MAJOR="$(sw_vers -productVersion | cut -d. -f1)"
(( MACOS_MAJOR >= 13 )) || die "Нужна macOS 13 Ventura или новее. Сейчас: $(sw_vers -productVersion)."
ok "macOS $(sw_vers -productVersion)"

# 2. Homebrew --------------------------------------------------------------
say "Homebrew"
if ! command -v brew >/dev/null 2>&1; then
  die "Homebrew не найден. Установите с https://brew.sh и запустите скрипт снова."
fi
BREW_PREFIX="$(brew --prefix)"
[[ "$BREW_PREFIX" == "/opt/homebrew" ]] || warn "Homebrew в $BREW_PREFIX, обычно для M1 это /opt/homebrew. Продолжаю."
ok "Homebrew: $BREW_PREFIX"

# 3. FFmpeg и Python 3.11 ---------------------------------------------------
say "FFmpeg"
if ! brew list --versions ffmpeg >/dev/null 2>&1; then
  brew install ffmpeg
fi
FFMPEG="$BREW_PREFIX/bin/ffmpeg"
FFPROBE="$BREW_PREFIX/bin/ffprobe"
[[ -x "$FFMPEG" && -x "$FFPROBE" ]] || die "ffmpeg/ffprobe не найдены в $BREW_PREFIX/bin"
ok "ffmpeg: $("$FFMPEG" -version | head -1 | awk '{print $3}')"
if "$FFMPEG" -hide_banner -encoders 2>/dev/null | grep -q h264_videotoolbox; then
  ok "VideoToolbox доступен в ffmpeg (h264_videotoolbox)"
else
  warn "В ffmpeg нет h264_videotoolbox. Экспорт пойдёт через x264 (CPU). Попробуйте: brew reinstall ffmpeg"
fi

say "Python 3.11 (arm64)"
if ! brew list --versions python@3.11 >/dev/null 2>&1; then
  brew install python@3.11
fi
PY="$(brew --prefix python@3.11)/bin/python3.11"
[[ -x "$PY" ]] || die "Не найден $PY"
"$PY" - <<'PYCHECK' || die "Python 3.11 не arm64 или не той версии."
import platform, sys
assert platform.machine() == "arm64", f"machine={platform.machine()}"
assert sys.version_info[:2] == (3, 11), sys.version
PYCHECK
ok "Python: $("$PY" --version) ($("$PY" -c 'import platform;print(platform.machine())'))"

# 4. Виртуальное окружение и зависимости -----------------------------------
say "Виртуальное окружение"
if [[ -d "$VENV" ]]; then
  VENV_ARCH="$("$VENV/bin/python" -c 'import platform;print(platform.machine())' 2>/dev/null || echo none)"
  if [[ "$VENV_ARCH" != "arm64" ]]; then
    warn "Существующее окружение не arm64 ($VENV_ARCH). Пересоздаю."
    rm -rf "$VENV"
  fi
fi
[[ -d "$VENV" ]] || "$PY" -m venv "$VENV"
# shellcheck disable=SC1091
source "$VENV/bin/activate"
ok "Окружение: $VENV"

say "Установка зависимостей (PySide6 включает QtMultimedia)"
python -m pip install --upgrade pip
python -m pip install -r "$ROOT/requirements.txt"
python -c "import PySide6, platform; from PySide6 import QtMultimedia; print('PySide6', PySide6.__version__, platform.machine())" \
  || die "PySide6 не установился корректно."
ok "PySide6 установлен"

if [[ "$MODE" == "--setup" ]]; then
  say "Готово: зависимости установлены. Запуск: bash scripts/macos_m1_setup_and_run.sh"
  exit 0
fi

# 5. Тесты ------------------------------------------------------------------
say "Тесты"
(cd "$ROOT" && PYTHONFAULTHANDLER=1 PYTHONPATH=src QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t . -v) \
  || die "Тесты не прошли. Пришлите вывод выше."
ok "Тесты пройдены"

if [[ "$MODE" == "--test" ]]; then
  say "Готово: тесты пройдены."
  exit 0
fi

# 6. Запуск -----------------------------------------------------------------
say "Запуск приложения"
cd "$ROOT"
PYTHONPATH=src exec python -m ai_video_editor
