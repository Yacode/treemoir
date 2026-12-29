#!/bin/bash
# Prepare local runtime assets that are not committed to this repository:
#   runtime/site-packages   pinned Python deps (requirements.txt)
#   runtime/node            Node.js 24 (for the SQLCipher refresh helper)
#   engine/tessdata         Tesseract fast language data (Apache-2.0)
#   engine/models/bge-small-zh-v1.5-int8  int8 ONNX embedding model
#
# It does NOT create runtime/python: provide a relocatable CPython 3.13 there
# (e.g. python-build-standalone) before running scripts/build_native.sh, or set
# PYTHON_BIN to your Python 3.13 for local tests.
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  if [ -x "$ROOT/runtime/python/bin/python3" ]; then
    PYTHON_BIN="$ROOT/runtime/python/bin/python3"
  elif command -v python3.13 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3.13)"
  else
    PYTHON_BIN="$(command -v python3 || true)"
  fi
fi
if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
  echo "python3 not found; install Python 3.13 or set PYTHON_BIN" >&2
  exit 1
fi

echo "[prepare] python: $PYTHON_BIN"
mkdir -p runtime/site-packages runtime/node engine/models/bge-small-zh-v1.5-int8 engine/tessdata
"$PYTHON_BIN" -m pip install --target "$ROOT/runtime/site-packages" -r requirements.txt
# Needed only for the one-time int8 quantization step below; build_native.sh strips it.
"$PYTHON_BIN" -m pip install --target "$ROOT/runtime/site-packages" onnx

# Node.js 24 runtime (MIT). Defaults to the Apple Silicon build.
NODE_VERSION="${NODE_VERSION:-24.11.0}"
NODE_ARCH="${NODE_ARCH:-$(uname -m)}"
case "$NODE_ARCH" in
  arm64) NODE_DIST_ARCH="arm64" ;;
  x86_64) NODE_DIST_ARCH="x64" ;;
  *) NODE_DIST_ARCH="$NODE_ARCH" ;;
esac
NODE_TARBALL="node-v${NODE_VERSION}-darwin-${NODE_DIST_ARCH}.tar.gz"
if [ ! -x "$ROOT/runtime/node/bin/node" ]; then
  echo "[prepare] downloading Node.js ${NODE_VERSION} (${NODE_DIST_ARCH})"
  curl -fL --retry 3 -o "$ROOT/runtime/node.tar.gz" "https://nodejs.org/dist/v${NODE_VERSION}/${NODE_TARBALL}"
  tar -xzf "$ROOT/runtime/node.tar.gz" -C "$ROOT/runtime"
  rm -rf "$ROOT/runtime/node"
  mv "$ROOT/runtime/node-v${NODE_VERSION}-darwin-${NODE_DIST_ARCH}" "$ROOT/runtime/node"
  rm -f "$ROOT/runtime/node.tar.gz"
fi
echo "[prepare] node: $("$ROOT/runtime/node/bin/node" --version)"

# Tesseract fast language data (Apache-2.0)
for lang in chi_sim eng osd snum; do
  out="$ROOT/engine/tessdata/${lang}.traineddata"
  if [ ! -s "$out" ]; then
    echo "[prepare] downloading tessdata_fast/${lang}.traineddata"
    curl -fL --retry 3 -o "$out" \
      "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/${lang}.traineddata"
  fi
done

# Embedding model: BAAI/bge-small-zh-v1.5 (MIT), converted to int8 ONNX.
MODEL_DIR="$ROOT/engine/models/bge-small-zh-v1.5-int8"
if [ ! -f "$MODEL_DIR/model_optimized.onnx" ]; then
  echo "[prepare] downloading BAAI/bge-small-zh-v1.5 files"
  HF_BASE="${HF_ENDPOINT:-https://huggingface.co}/BAAI/bge-small-zh-v1.5/resolve/main"
  for f in config.json tokenizer.json tokenizer_config.json special_tokens_map.json vocab.txt onnx/model.onnx; do
    base="$(basename "$f")"
    [ -s "$MODEL_DIR/$base" ] || curl -fL --retry 3 -o "$MODEL_DIR/$base" "$HF_BASE/$f"
  done
  echo "[prepare] quantizing ONNX model to int8"
  PYTHONPATH="$ROOT/runtime/site-packages" "$PYTHON_BIN" - "$MODEL_DIR" <<'PY'
import sys
from pathlib import Path
from onnxruntime.quantization import QuantType, quantize_dynamic

model_dir = Path(sys.argv[1])
src = model_dir / "model.onnx"
dst = model_dir / "model_optimized.onnx"
quantize_dynamic(str(src), str(dst), weight_type=QuantType.QInt8)
src.unlink(missing_ok=True)
print("wrote", dst, dst.stat().st_size, "bytes")
PY
fi

cat <<EOF
[prepare] done.
Next:
  1. Provide a relocatable CPython 3.13 at runtime/python/ (bin/python3 + lib/python3.13)
     if you want to build the app bundle; local tests can use your system Python 3.13.
  2. Run tests:
     PYTHONPATH=engine/src:engine/appsupport:runtime/site-packages $PYTHON_BIN -m unittest discover -s tests -p 'test_*.py'
  3. Build the native app bundle:
     swift build --package-path native -c release
     ./scripts/build_native.sh
EOF
