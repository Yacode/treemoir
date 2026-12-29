#!/bin/bash
# Install the built dist/Treemoir.app into /Applications.
# Upgrades keep one backup per version under ../treemoir-backups
# (set TREEMOIR_BACKUP_DIR to override; PRUNE_BACKUPS=1 + BACKUP_KEEP=2 to
# prune older backups). User data in ~/Library/Application Support/Treemoir
# (or legacy Treemoir) and the Keychain is never touched.
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
APP="$ROOT/dist/Treemoir.app"
TARGET="/Applications/Treemoir.app"
if [ ! -d "$APP" ]; then
  echo "missing $APP; run scripts/build_native.sh first" >&2
  exit 1
fi
if [ ! -x "$APP/Contents/MacOS/Treemoir" ]; then
  echo "invalid app bundle (missing executable): $APP" >&2
  exit 1
fi
codesign --verify --deep --strict "$APP"

NEW_VERSION=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")
NEW_BUILD=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$APP/Contents/Info.plist")
BACKUP_DIR="${TREEMOIR_BACKUP_DIR:-$(dirname "$ROOT")/treemoir-backups}"
mkdir -p "$BACKUP_DIR"

if [ -d "$TARGET" ]; then
  OLD_VERSION=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$TARGET/Contents/Info.plist" 2>/dev/null || echo "unknown")
  OLD_BUILD=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$TARGET/Contents/Info.plist" 2>/dev/null || echo "unknown")
  BACKUP="$BACKUP_DIR/Treemoir-${OLD_VERSION}.app"
  if [ ! -d "$BACKUP" ]; then
    echo "backing up installed Treemoir ${OLD_VERSION} (build ${OLD_BUILD}) -> $BACKUP"
    ditto "$TARGET" "$BACKUP"
  else
    echo "backup already exists: $BACKUP (kept)"
  fi
fi

APP_PID=$(pgrep -f '^/Applications/Treemoir\.app/Contents/MacOS/Treemoir$' | head -1 || true)
if [ -n "${APP_PID:-}" ]; then
  echo "quitting running /Applications/Treemoir.app (pid $APP_PID)"
  osascript -e 'tell application id "com.treemoir.app" to quit' >/dev/null 2>&1 || kill -TERM "$APP_PID" 2>/dev/null || true
  for _ in $(seq 1 50); do kill -0 "$APP_PID" 2>/dev/null || break; sleep 0.2; done
  if kill -0 "$APP_PID" 2>/dev/null; then
    echo "warning: app still running (pid $APP_PID); forcing stop" >&2
    kill -KILL "$APP_PID" 2>/dev/null || true
  fi
fi
rm -rf "$TARGET"
cp -cR "$APP" "$TARGET"
codesign --verify --deep --strict "$TARGET"
INSTALLED_VERSION=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$TARGET/Contents/Info.plist")
INSTALLED_BUILD=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$TARGET/Contents/Info.plist")
if [ "$INSTALLED_VERSION" != "$NEW_VERSION" ] || [ "$INSTALLED_BUILD" != "$NEW_BUILD" ]; then
  echo "installed version mismatch: got ${INSTALLED_VERSION} (${INSTALLED_BUILD}), want ${NEW_VERSION} (${NEW_BUILD})" >&2
  exit 1
fi
echo "installed /Applications/Treemoir.app ${INSTALLED_VERSION} (build ${INSTALLED_BUILD})"
if [ "${PRUNE_BACKUPS:-0}" = "1" ]; then
  KEEP="${BACKUP_KEEP:-2}"
  ls -1dt "$BACKUP_DIR"/Treemoir-*.app 2>/dev/null | awk -v keep="$KEEP" 'NR>keep' | while read -r old; do
    echo "pruning old backup: $old"
    rm -rf "$old"
  done
fi
echo "open it from /Applications or: open '/Applications/Treemoir.app'"
