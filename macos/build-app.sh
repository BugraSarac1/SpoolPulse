#!/usr/bin/env bash
# "SpoolPulse.app" paketini derler ve /Applications içine kurar.
#   ./macos/build-app.sh              → derle + /Applications'a kur (eski "Bambu Tracker.app" / "SpoolVault.app" kaldırılır)
#   NO_INSTALL=1 ./macos/build-app.sh → yalnızca macos/build/ içine derle
#
# İkon: macos/AppIcon-1024.png (logo.png'den `python scripts/make_brand_assets.py` ile üretilir:
# Apple ızgarası — 824 px gövde, 100 px kenar boşluğu, yumuşak gölge) → sips → iconutil → AppIcon.icns
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
BUILD="$HERE/build"
NAME="SpoolPulse"
BUNDLE_ID="com.spoolpulse.app"
APP="$BUILD/$NAME.app"
DEST="/Applications/$NAME.app"
LEGACY_APP="/Applications/Bambu Tracker.app"
LEGACY_ID="com.bambu-tracker.app"
OLD_APP="/Applications/SpoolVault.app"   # önceki ad (SpoolVault)
OLD_ID="com.spoolvault.app"
ICON_SRC="$HERE/AppIcon-1024.png"
SPLASH_LOGO="$ROOT/app/static/brand/logo.png"
MIN_OS=12.0

[ -f "$ICON_SRC" ] || { echo "✗ $ICON_SRC yok. Önce: python scripts/make_brand_assets.py"; exit 1; }

rm -rf "$BUILD"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$BUILD/obj"

echo "→ İkon üretiliyor (sips + iconutil)…"
ICONSET="$BUILD/obj/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -s format png -z $s $s "$ICON_SRC" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -s format png -z $d $d "$ICON_SRC" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
cp "$SPLASH_LOGO" "$APP/Contents/Resources/logo.png"

echo "→ Swift derleniyor (arm64 + x86_64)…"
for arch in arm64 x86_64; do
  swiftc -O -swift-version 5 -target "${arch}-apple-macos${MIN_OS}" \
    -framework AppKit -framework WebKit \
    "$HERE/SpoolPulse/main.swift" -o "$BUILD/obj/$NAME-$arch"
done
lipo -create "$BUILD/obj/$NAME-arm64" "$BUILD/obj/$NAME-x86_64" -output "$APP/Contents/MacOS/$NAME"
cp "$HERE/SpoolPulse/Info.plist" "$APP/Contents/Info.plist"
printf 'APPL????' > "$APP/Contents/PkgInfo"
codesign --force --sign - --timestamp=none "$APP"
codesign --verify --strict "$APP"
echo "✓ Derlendi: $APP"

[ "${NO_INSTALL:-0}" = "1" ] && exit 0

quit_app() {  # $1 bundle id, $2 executable path
  if pgrep -f "$2" >/dev/null 2>&1; then
    osascript -e "tell application id \"$1\" to quit" >/dev/null 2>&1 || true
    for _ in $(seq 1 20); do pgrep -f "$2" >/dev/null || break; sleep 0.25; done
    pkill -f "$2" 2>/dev/null || true
  fi
}

# Açıksa kapat, eskisini değiştir
quit_app "$BUNDLE_ID" "$DEST/Contents/MacOS/$NAME"
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

# Eski adla kurulmuş uygulama ("Bambu Tracker.app") — arka plan servisi ve veriler etkilenmez
if [ -d "$LEGACY_APP" ]; then
  echo "→ Eski uygulama kaldırılıyor: $LEGACY_APP"
  quit_app "$LEGACY_ID" "$LEGACY_APP/Contents/MacOS/BambuTracker"
  "$LSREGISTER" -u "$LEGACY_APP" >/dev/null 2>&1 || true
  rm -rf "$LEGACY_APP"
fi

# Önceki adla kurulmuş uygulama ("SpoolVault.app") — arka plan servisi ve veriler etkilenmez
if [ -d "$OLD_APP" ]; then
  echo "→ Eski uygulama kaldırılıyor: $OLD_APP"
  quit_app "$OLD_ID" "$OLD_APP/Contents/MacOS/SpoolVault"
  "$LSREGISTER" -u "$OLD_APP" >/dev/null 2>&1 || true
  rm -rf "$OLD_APP"
fi

rm -rf "$DEST"
ditto "$APP" "$DEST"
"$LSREGISTER" -f "$DEST" >/dev/null 2>&1 || true
touch "$DEST"
echo "✓ Kuruldu: $DEST"
