#!/usr/bin/env bash
# SpoolPulse macOS kurulumunu kaldırır: LaunchAgent + /Applications/SpoolPulse.app (ve eski "SpoolVault.app" / "Bambu Tracker.app")
# Proje klasörü, veritabanı (data/) ve loglar SİLİNMEZ.
#   ./macos/uninstall-app.sh              → servis + uygulama
#   ./macos/uninstall-app.sh --logs       → ayrıca logs/ klasörünü de sil
set -euo pipefail
LABEL="com.bambu-tracker.server"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="/Applications/SpoolPulse.app"
LEGACY_APP="/Applications/Bambu Tracker.app"
OLD_APP="/Applications/SpoolVault.app"
HERE="$(cd "$(dirname "$0")/.." && pwd)"  # proje kökü

echo "→ Uygulama kapatılıyor…"
osascript -e 'tell application id "com.spoolpulse.app" to quit' >/dev/null 2>&1 || true
osascript -e 'tell application id "com.spoolvault.app" to quit' >/dev/null 2>&1 || true
osascript -e 'tell application id "com.bambu-tracker.app" to quit' >/dev/null 2>&1 || true
sleep 1
pkill -f "$APP/Contents/MacOS/SpoolPulse" 2>/dev/null || true
pkill -f "$OLD_APP/Contents/MacOS/SpoolVault" 2>/dev/null || true
pkill -f "$LEGACY_APP/Contents/MacOS/BambuTracker" 2>/dev/null || true

echo "→ Arka plan servisi durduruluyor…"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if [ -f "$PLIST" ]; then
  rm -f "$PLIST"
  echo "  silindi: $PLIST"
fi

for a in "$APP" "$OLD_APP" "$LEGACY_APP"; do
  if [ -d "$a" ]; then
    rm -rf "$a"
    echo "  silindi: $a"
  fi
done

if [ "${1:-}" = "--logs" ] && [ -d "$HERE/logs" ]; then
  rm -rf "$HERE/logs"
  echo "  silindi: $HERE/logs"
fi

echo "✓ Kaldırıldı. Veritabanınız yerinde: $HERE/data/  —  ./start.sh ile yine Terminal'den çalıştırabilirsiniz."
echo "  Yeniden kurmak için: ./macos/install-app.sh"
