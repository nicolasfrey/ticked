#!/usr/bin/env bash
# Declare the development copy of Ticked to the desktop (user dirs only, no sudo):
# .desktop file + app icons, so GNOME shows the icon in the dock, the app grid and notifications.
#   tools/install-dev.sh          install / refresh
#   tools/install-dev.sh --remove undo
set -euo pipefail
cd "$(dirname "$0")/.."
APP_ID=io.github.nicolasfrey.Ticked
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
DESKTOP="$DATA/applications/$APP_ID.desktop"
ICONS="$DATA/icons/hicolor"
if [ "${1:-}" = "--remove" ]; then
  rm -f "$DESKTOP" "$ICONS/scalable/apps/$APP_ID.svg" "$ICONS/symbolic/apps/$APP_ID-symbolic.svg"
  rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$APP_ID.desktop"
  echo "removed"; exit 0
fi
mkdir -p "$DATA/applications" "$ICONS/scalable/apps" "$ICONS/symbolic/apps"
cp src/ticked/data/icons/hicolor/scalable/apps/$APP_ID.svg "$ICONS/scalable/apps/"
cp src/ticked/data/icons/hicolor/symbolic/apps/$APP_ID-symbolic.svg "$ICONS/symbolic/apps/"
PYTHONPATH=src .venv/bin/python -c "from ticked.ui.prefs import desktop_entry; print(desktop_entry(), end='')" > "$DESKTOP"
gtk4-update-icon-cache -q -t -f "$ICONS" 2>/dev/null || gtk-update-icon-cache -q -t -f "$ICONS" 2>/dev/null || true
update-desktop-database -q "$DATA/applications" 2>/dev/null || true
echo "installed: $DESKTOP"
