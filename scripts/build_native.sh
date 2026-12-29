#!/bin/bash
# Build Treemoir.app (native SwiftUI Mac app + bundled WCA engine runtime).
# Output: dist/Treemoir.app (never touches /Applications or legacy dist apps).
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
DIST="$ROOT/dist"
APP="$DIST/Treemoir.app"
CONTENTS="$APP/Contents"
RES="$CONTENTS/Resources"
SIGN_IDENTITY="${SIGN_IDENTITY:--}"
BRAND="$ROOT/native/Resources"

MAIN_WT="$(git -C "$ROOT" worktree list --porcelain 2>/dev/null | sed -n '1s/^worktree //p' || true)"

echo "[native] build Treemoir Swift package"
swift build -c release --package-path "$ROOT/native"
BIN="$ROOT/native/.build/release/Treemoir"
if [ ! -x "$BIN" ]; then
  echo "swift build did not produce $BIN" >&2
  exit 1
fi

echo "[native] ensure runtime/ (gitignored, never committed)"
if [ ! -d "$ROOT/runtime/python" ]; then
  RUNTIME_SRC="${RUNTIME_SRC:-}"
  if [ -z "$RUNTIME_SRC" ] && [ -n "$MAIN_WT" ] && [ -d "$MAIN_WT/runtime" ]; then
    RUNTIME_SRC="$MAIN_WT/runtime"
  fi
  if [ -z "$RUNTIME_SRC" ] || [ ! -d "$RUNTIME_SRC/python" ]; then
    echo "runtime/ is missing; set RUNTIME_SRC=/path/to/runtime (contains python/node/site-packages)" >&2
    exit 1
  fi
  echo "[native] cloning runtime from $RUNTIME_SRC (APFS copy-on-write)"
  cp -cR "$RUNTIME_SRC" "$ROOT/runtime"
fi

echo "[native] ensure bundled helpers (engine/bin)"
mkdir -p "$ROOT/engine/bin"
if [ ! -x "$ROOT/engine/bin/wxidx-ocr" ]; then
  if [ -f "$ROOT/engine/ocr/vision_ocr.swift" ]; then
    swiftc -O -framework Vision -framework AppKit -framework Foundation \
      -o "$ROOT/engine/bin/wxidx-ocr" "$ROOT/engine/ocr/vision_ocr.swift"
    chmod 755 "$ROOT/engine/bin/wxidx-ocr"
  elif [ -n "$MAIN_WT" ] && [ -x "$MAIN_WT/engine/bin/wxidx-ocr" ]; then
    cp "$MAIN_WT/engine/bin/wxidx-ocr" "$ROOT/engine/bin/wxidx-ocr"
  fi
fi
if [ ! -x "$ROOT/engine/bin/wxidx-search" ]; then
  if command -v cargo >/dev/null 2>&1; then
    (cd "$ROOT/engine/fastsearch" && cargo build --release --quiet)
    cp "$ROOT/engine/fastsearch/target/release/wxidx-search" "$ROOT/engine/bin/wxidx-search"
    chmod 755 "$ROOT/engine/bin/wxidx-search"
  elif [ -n "$MAIN_WT" ] && [ -x "$MAIN_WT/engine/bin/wxidx-search" ]; then
    cp "$MAIN_WT/engine/bin/wxidx-search" "$ROOT/engine/bin/wxidx-search"
    chmod 755 "$ROOT/engine/bin/wxidx-search"
  fi
fi
if [ ! -x "$ROOT/engine/bin/wxidx-search" ] || [ ! -x "$ROOT/engine/bin/wxidx-ocr" ]; then
  echo "engine/bin helpers missing (need wxidx-search + wxidx-ocr)" >&2
  exit 1
fi

echo "[native] assemble bundle at $APP"
rm -rf "$APP"
mkdir -p "$CONTENTS/MacOS" "$RES/runtime" "$RES/engine" "$RES/bin"
cp "$BIN" "$CONTENTS/MacOS/Treemoir"
cp "$ROOT/native/Info.plist" "$CONTENTS/Info.plist"
chmod 755 "$CONTENTS/MacOS/Treemoir"
EXPECTED_BUNDLE_ID="com.treemoir.app"
ACTUAL_BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$CONTENTS/Info.plist" 2>/dev/null || true)"
if [ "$ACTUAL_BUNDLE_ID" != "$EXPECTED_BUNDLE_ID" ]; then
  echo "unexpected bundle id: $ACTUAL_BUNDLE_ID (expected $EXPECTED_BUNDLE_ID)" >&2
  exit 1
fi

# Project brand assets (checked into native/Resources; no private design docs needed).
for f in AppIcon.icns AppIcon-1024.png MenuBarIcon.png MenuBarIcon@2x.png \
         logo-primary-128.png logo-horizontal-128.png \
         illust-empty-noresult.png illust-firstrun.png illust-allclear.png favicon.svg; do
  if [ -f "$BRAND/$f" ]; then cp "$BRAND/$f" "$RES/$f"; fi
done

copy_tree() {
  local src="$1" dst="$2"
  rm -rf "$dst"
  cp -cR "$src" "$dst"
}

copy_tree "$ROOT/runtime/python" "$RES/runtime/python"
copy_tree "$ROOT/runtime/node" "$RES/runtime/node"
copy_tree "$ROOT/runtime/site-packages" "$RES/runtime/site-packages"
# Remove build-machine personal paths embedded in CPython's sysconfig metadata.
SYS_CONFIG="$RES/runtime/python/lib/python3.13/_sysconfigdata__darwin_darwin.py"
if [ -f "$SYS_CONFIG" ]; then
  sed -i '' -E 's|/Users/[^/"]+/.local/share/uv/python/[^/"]+|/opt/treemoir/runtime|g' "$SYS_CONFIG" 2>/dev/null || true
fi
PY_LIB="$RES/runtime/python/lib/libpython3.13.dylib"
if [ -f "$PY_LIB" ]; then
  install_name_tool -id "@rpath/libpython3.13.dylib" "$PY_LIB" 2>/dev/null || true
fi
copy_tree "$ROOT/engine/src" "$RES/engine/src"
copy_tree "$ROOT/engine/appsupport" "$RES/engine/appsupport"
copy_tree "$ROOT/engine/refresh" "$RES/engine/refresh"
copy_tree "$ROOT/engine/models" "$RES/engine/models"
copy_tree "$ROOT/engine/tessdata" "$RES/engine/tessdata"
cp "$ROOT/engine/schema.sql" "$RES/engine/schema.sql"
copy_tree "$ROOT/engine/bin" "$RES/bin"

# V6 native app talks to the headless /api only: do not ship the legacy web UI
# (relation graph / clusters / cytoscape assets) in the V6 bundle, and never ship
# the real people seed. A small empty seed keeps the people schema bootstrap safe.
rm -rf "$RES/engine/src/wca/web"
rm -f "$RES/engine/src/wca/clusters.py" "$RES/engine/src/wca/people_seed.json"
printf '{"version": 1, "persons": [], "groups": [], "relationships": []}\n' > "$RES/engine/src/wca/people_seed.json"
BAD_ASSET="$(find "$RES" \( -name 'clusters.py' -o -name 'cluster_labels.js' -o -name 'cytoscape*.js' -o -path '*/wca/web/*' \) -print -quit 2>/dev/null || true)"
if [ -n "$BAD_ASSET" ]; then
  echo "V6 bundle contains legacy web/graph/cluster asset: $BAD_ASSET" >&2
  exit 1
fi
if ! grep -q '"persons": \[\]' "$RES/engine/src/wca/people_seed.json"; then
  echo "people_seed.json must be empty in V6 bundle" >&2
  exit 1
fi

# Same slimming as build_app.sh: drop offline-unused packages and extra OCR data.
SP="$RES/runtime/site-packages"
for item in \
  pymupdf pymupdf4llm fitz pymupdf-*.dist-info pymupdf4llm-*.dist-info pymupdf_layout-*.dist-info \
  onnx onnx-*.dist-info ml_dtypes ml_dtypes-*.dist-info \
  hf_xet hf_xet-*.dist-info networkx networkx-*.dist-info \
  pygments pygments-*.dist-info \
  _pytest pytest pytest-*.dist-info pluggy pluggy-*.dist-info iniconfig iniconfig-*.dist-info \
  psutil psutil-*.dist-info tabulate tabulate-*.dist-info \
  google protobuf-*.dist-info flatbuffers flatbuffers-*.dist-info zstandard zstandard-*.dist-info; do
  rm -rf "$SP"/$item
done
rm -rf "$SP/jieba/analyse" "$SP/jieba/posseg" "$SP/jieba/lac_small" "$SP/jieba/__pycache__"
rm -f "$RES/engine/tessdata/osd.traineddata" "$RES/engine/tessdata/snum.traineddata"

if [ -d "$ROOT/engine/launchers" ]; then
  cp "$ROOT/engine/launchers/wechat-index-mcp" "$RES/bin/wechat-index-mcp"
  cp "$ROOT/engine/launchers/wechat-index-key-import" "$RES/bin/wechat-index-key-import"
fi

find "$RES" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$RES" -name '*.pyc' -delete 2>/dev/null || true
PY_BUNDLED="$RES/runtime/python/bin/python3"
if [ -x "$PY_BUNDLED" ]; then
  # Compile from inside Resources so .pyc co_filename values stay relative
  # (no build-machine absolute paths embedded in the shipped bundle).
  (cd "$RES" && PYTHONNOUSERSITE=1 "$PY_BUNDLED" -m compileall -q -j 4 -s "$RES" \
    engine/src engine/appsupport >/dev/null 2>&1) || true
fi
# Do not ship stdlib bytecode: CPython records build-machine absolute paths in
# runtime .pyc co_filename values, and the app starts fast enough from .py files.
find "$RES/runtime/python" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$RES/runtime/python" -name '*.pyc' -delete 2>/dev/null || true
chmod 755 "$RES/bin/wechat-index-mcp" "$RES/bin/wechat-index-key-import" "$RES/bin/wxidx-search" "$RES/bin/wxidx-ocr" \
  "$RES/engine/refresh/wechat-refresh" "$RES/engine/appsupport/supervisor.py" "$RES/engine/appsupport/mcp_server.py" \
  "$RES/runtime/python/bin/python3" "$RES/runtime/node/bin/node" 2>/dev/null || true
# Drop local debug symbols (they embed build-machine source paths) before signing.
strip -S -x "$CONTENTS/MacOS/Treemoir" >/dev/null 2>&1 || true
find "$APP" -exec xattr -c {} + 2>/dev/null || true

echo "[native] codesign ($SIGN_IDENTITY)"
codesign --force --deep --sign "$SIGN_IDENTITY" "$APP" >/dev/null
codesign --verify --deep --strict "$APP"

echo "[native] done: $APP"
du -sh "$APP" | awk '{print "bundle size:", $1}'
/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" "$CONTENTS/Info.plist" 2>/dev/null | sed 's/^/bundle id: /' || true
/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$CONTENTS/Info.plist" 2>/dev/null | sed 's/^/version: /' || true
