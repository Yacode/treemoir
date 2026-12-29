# Building Treemoir from Source

Treemoir 3.3.4 is a native SwiftUI + AppKit macOS app (carrying forward 3.3.2 privacy/sampling/P0 fixes) (`native/`) plus a local Python engine (`engine/`). Outbound privacy/redaction lives in `engine/src/wca/egress.py` (remote LLM prompts + Bark) and `engine/src/wca/people_privacy.py` (limits/host classification); P0 story budget/parsing is in `engine/src/wca/people_ai.py` / `push/engine.py`. Vendor runtimes, model weights and OCR language data are **not** committed to keep the repository small and license-clean. `scripts/prepare_runtime.sh` and this guide show how to provide them locally.

## Prerequisites

- macOS **14.7+** on Apple Silicon
- Xcode Command Line Tools (`xcode-select --install`) — Swift 5.9 / `swiftc`
- Rust toolchain (`cargo`, stable) — for `engine/fastsearch` (`wxidx-search`)
- Node.js **24** (22+ works for tests that use `node:sqlite`)
- Python **3.13**

## 1. Prepare local runtime assets

```bash
./scripts/prepare_runtime.sh
```

| Path | Purpose | How it is obtained |
|---|---|---|
| `runtime/python/` | Relocatable CPython 3.13 runtime copied into the app bundle | **You must provide** a relocatable CPython 3.13 under `runtime/python/` (for example from [python-build-standalone](https://github.com/astral-sh/python-build-standalone)). The script uses `PYTHON_BIN` (default `python3.13`) only to install packages. |
| `runtime/site-packages/` | Pinned Python dependencies (`requirements.txt`) | `pip install --target runtime/site-packages -r requirements.txt` |
| `runtime/node/` | Node.js 24 runtime used by the refresh helper | downloaded from nodejs.org by `prepare_runtime.sh` (darwin-arm64 by default; override with `NODE_ARCH`) |
| `engine/models/bge-small-zh-v1.5-int8/` | Quantized int8 ONNX embedding model + tokenizer/config | downloaded from [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) and int8-quantized with `onnxruntime.quantization` (see `engine/models/README.md`) |
| `engine/tessdata/` | Tesseract language data (`chi_sim`, `eng`, `osd`, `snum`) | downloaded from [tesseract-ocr/tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast) (Apache-2.0) |
| `engine/bin/` | Built helper binaries (`wxidx-search`, `wxidx-ocr`) | produced by `scripts/build_native.sh` |

Project brand assets are committed under `native/Resources/` (app icon, menu-bar icon, logos, illustrations, favicon); the build needs no private design files.

> **Python runtime note:** `scripts/build_native.sh` copies `runtime/python` into the app bundle as a self-contained runtime. Pointing at a system Python symlink is not sufficient for a distributable app. Download a relocatable CPython 3.13 build and extract it to `runtime/python/` (it should contain `bin/python3` and `lib/python3.13/`). For local tests, system Python 3.13 is fine.

## 2. Build the native app

```bash
# Swift Package build only
swift build --package-path native -c release
# binary: native/.build/release/Treemoir

# Full app bundle build (compiles helpers, bundles runtime/engine/Resources)
./scripts/build_native.sh
# output: dist/Treemoir.app
```

What `scripts/build_native.sh` does:

1. `swift build -c release --package-path native` → `native/.build/release/Treemoir`.
2. Ensures `runtime/` exists (clones from `RUNTIME_SRC` / main worktree if missing; otherwise run `prepare_runtime.sh` first).
3. Builds `engine/bin/wxidx-ocr` (Swift Vision) and `engine/bin/wxidx-search` (Cargo) if missing.
4. Assembles `dist/Treemoir.app` with `native/Info.plist`, `native/Resources/*`, the engine source (`engine/src`, `engine/appsupport`, `engine/refresh`, `schema.sql`), launchers, runtime Python/Node/site-packages, model and tessdata; removes dev packages (PyMuPDF, onnx, pytest, etc.) and ships an empty `people_seed.json`.
5. Ad-hoc codesigns the bundle (`SIGN_IDENTITY=-` by default; set `SIGN_IDENTITY` for a Developer ID identity). The build is **not notarized**.

The native app speaks only to the headless local `/api` server; the legacy 2.x HTML/CSS/JS Web UI, relationship-network graph, circle/cluster views and Cytoscape assets are not part of the public tree and are not shipped.

## 3. Install / package

```bash
./scripts/install_app.sh            # optional: copies dist/Treemoir.app to /Applications/Treemoir.app (with backup)
./scripts/package_dmg_native.sh     # builds dist/Treemoir-3.3.4.dmg + .sha256
```

`package_dmg_native.sh` creates a UDZO DMG containing `Treemoir.app`, an `Applications -> /Applications` symlink, `安装与使用说明.txt`, `USER_GUIDE.md`, `RELEASE_NOTES.md`, `CHANGELOG.md`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, verifies the app signature/mounted Info.plist (`com.treemoir.app`, version and build), checks SHA256 with `shasum -a 256 -c`, and never touches other DMGs or `/Applications`. Before uploading a release artifact, scan the built bundle for personal data, local paths and secrets (use `docs/opensource/scan_sensitive.py` plus GitHub secret scanning); never upload development `dist/` builds.

## 4. Tests and static checks

```bash
# Python unit tests (synthetic fixtures only; no real WeChat data needed)
PYTHONPATH=engine/src:engine/appsupport:runtime/site-packages \
  runtime/python/bin/python3 -m unittest discover -s tests -p 'test_*.py' -v

# Node helper test (Node 22+ for node:sqlite)
node tests/test_refresh_helpers.mjs

# Static syntax checks
python3 -m compileall -q engine scripts tests
for f in scripts/*.sh; do bash -n "$f"; done
node --check engine/refresh/refresh.mjs
node --check engine/refresh/sqlcipher.mjs

# Rust helper
(cd engine/fastsearch && cargo check)
```

CI (`.github/workflows/ci.yml`) runs Python tests, Node syntax checks, `cargo check` and `swift build --package-path native`.

## 5. First run from source

After `scripts/build_native.sh` and `scripts/install_app.sh`, open `/Applications/Treemoir.app`. On first launch the native welcome wizard checks:

1. WeChat installation/version and data access permission (System Settings → Privacy & Security → Full Disk Access).
2. The WeChat master key in Keychain (`com.treemoir.keys`); import your own 64-bit key with the bundled protected CLI (input hidden, never printed):
   ```bash
   "/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-key-import" --account wxid_xxx_104c
   ```
3. Runtime components (search helper, OCR helper, local model, refresh helper) and index status.

If your WeChat version is outside the verified range, automatic refresh pauses until supported; existing indexes remain searchable. Existing 2.x users: the app can read the legacy `~/Library/Application Support/WeChatIndex/` directory and legacy Keychain items (passed at runtime, never hard-coded); new installs use `~/Library/Application Support/Treemoir/`.

## Troubleshooting

- **`runtime/python` missing** — `build_native.sh` fails copying it; install a relocatable CPython 3.13 as described above, or pass `PYTHON_BIN` for tests only.
- **`wxidx-search` missing** — install a Rust toolchain or pre-build `engine/fastsearch`; the engine falls back to SQLite FTS without it (slower).
- **Node helper fails** — check `node --version` is 22+ and `runtime/node/bin/node` works (`node:sqlite` is required).
- **Model missing / semantic search unavailable** — follow `engine/models/README.md`; the engine can fall back to fastembed's default fp32 model if `use_int8=false`, but app builds expect the int8 directory.
- **OCR** — macOS Vision helper (`wxidx-ocr`) is built automatically on macOS; Tesseract is only a fallback if Vision is unavailable.
- **Swift build fails** — check `xcode-select -p`, Swift 5.9+, and macOS 14.7+ deployment target in `native/Package.swift` / `native/Info.plist`.
