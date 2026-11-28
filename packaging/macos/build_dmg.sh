#!/usr/bin/env bash
# Сборка .app и .dmg для macOS (Apple Silicon, macOS 13+).
# Запускается на Mac с arm64. Подпись и нотаризация выполняются только при наличии переменных.
set -euo pipefail

cd "$(dirname "$0")/../.."
VERSION="${VERSION:-0.1.0}"
export TARGET_ARCH="${TARGET_ARCH:-arm64}"

python3 -m pip install -r requirements-build.txt
python3 -m PyInstaller packaging/ai_video_editor.spec --noconfirm --clean

APP="dist/AI Video Editor.app"
test -d "$APP" || { echo "Сборка .app не создана"; exit 1; }

# Подпись (опционально). Без Developer ID приложение будет блокироваться Gatekeeper.
if [[ -n "${MAC_CODESIGN_IDENTITY:-}" ]]; then
  codesign --deep --force --options runtime --timestamp --sign "$MAC_CODESIGN_IDENTITY" "$APP"
fi

STAGING="dist/dmg-staging"
rm -rf "$STAGING" && mkdir -p "$STAGING"
cp -R "$APP" "$STAGING/"
ln -s /Applications "$STAGING/Applications"

DMG="dist/AIVideoEditor-${VERSION}-macos-arm64.dmg"
rm -f "$DMG"
hdiutil create -volname "AI Video Editor" -srcfolder "$STAGING" -ov -format UDZO "$DMG"

# Нотаризация (опционально). Нужен профиль notarytool, созданный заранее.
if [[ -n "${NOTARY_PROFILE:-}" ]]; then
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
fi

echo "Готово: $DMG"
