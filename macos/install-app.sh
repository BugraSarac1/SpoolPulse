#!/usr/bin/env bash
# Arka plan servisi (LaunchAgent) + "SpoolPulse.app" kurulumu.
# Not: servis etiketi (com.bambu-tracker.server) eski addan kalmıştır; mevcut kurulumlar bozulmasın diye korunur.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
# ~/bambu-tracker aynı klasörü gösteriyorsa kısa yolu kullan
if [ -e "$HOME/bambu-tracker" ] && [ "$(cd "$HOME/bambu-tracker" && pwd -P)" = "$(cd "$PROJECT" && pwd -P)" ]; then
  PROJECT="$HOME/bambu-tracker"
fi
LABEL="com.bambu-tracker.server"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

[ -x "$PROJECT/.venv/bin/uvicorn" ] || { echo "✗ $PROJECT/.venv bulunamadı. Önce ./start.sh ile sanal ortamı kurun."; exit 1; }

echo "→ LaunchAgent yazılıyor: $PLIST"
mkdir -p "$PROJECT/logs" "$HOME/Library/LaunchAgents"
sed "s#@PROJECT@#$PROJECT#g" "$HERE/com.bambu-tracker.server.plist.in" > "$PLIST"
plutil -lint "$PLIST" >/dev/null

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
sleep 1
launchctl bootstrap "$DOMAIN" "$PLIST"

echo -n "→ Sunucu bekleniyor"
for _ in $(seq 1 60); do
  if curl -sf -o /dev/null http://127.0.0.1:8000/api/health; then echo " ✓"; break; fi
  echo -n "."; sleep 0.5
done
curl -sf -o /dev/null http://127.0.0.1:8000/api/health || {
  echo; echo "✗ Sunucu yanıt vermedi. Log: $PROJECT/logs/server.err.log"; tail -5 "$PROJECT/logs/server.err.log" || true; }

"$HERE/build-app.sh"
