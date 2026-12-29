# Third-Party Notices

Treemoir itself is licensed under the MIT License (see [LICENSE](LICENSE)). The project uses or bundles the following third-party components. **No third-party binaries, model weights or language data are committed to this repository**; `scripts/prepare_runtime.sh` fetches the items marked “fetched locally” so you can build and run the app. When you distribute a built app or DMG, you must include the corresponding license texts for every component you ship.

This list reflects the versions pinned by `requirements.txt`, the built app's runtime, and the source tree. Verify versions at release time.

## Runtime (shipped inside the built app bundle)

### Python runtime

| Component | Version | License | Source |
|---|---|---|---|
| CPython | 3.13.15 | PSF-2.0 | https://www.python.org/ |

### Python packages (pinned in `requirements.txt`)

| Package | Version | License | Homepage |
|---|---|---|---|
| anyio | 4.16.0 | MIT | https://github.com/agronholm/anyio |
| certifi | 2026.11.20 | MPL-2.0 | https://github.com/certifi/python-certifi |
| charset-normalizer | 3.5.3 | MIT | https://github.com/jawah/charset_normalizer |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click |
| et_xmlfile | 2.0.0 | MIT | https://foss.heptapod.net/openpyxl/et_xmlfile |
| faiss-cpu | 1.15.1 | MIT | https://github.com/facebookresearch/faiss |
| fastembed | 0.9.1 | Apache-2.0 | https://github.com/qdrant/fastembed |
| filelock | 4.4.1 | MIT | https://github.com/tox-dev/filelock |
| fsspec | 2026.9.0 | BSD-3-Clause | https://github.com/fsspec/filesystem_spec |
| h11 | 0.16.0 | MIT | https://github.com/python-hyper/h11 |
| httpcore | 1.0.9 | BSD-3-Clause | https://github.com/encode/httpcore |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx |
| huggingface_hub | 1.33.0 | Apache-2.0 | https://github.com/huggingface/huggingface_hub |
| idna | 3.21 | BSD-3-Clause | https://github.com/kjd/idna |
| jieba | 0.42.1 | MIT | https://github.com/fxsjy/jieba |
| loguru | 0.7.3 | MIT | https://github.com/Delgan/loguru |
| lxml | 6.2.1 | BSD-3-Clause | https://github.com/lxml/lxml |
| mmh3 | 5.3.2 | MIT | https://github.com/explosion/mmh3 |
| numpy | 2.5.5 | BSD-3-Clause | https://numpy.org/ |
| onnxruntime | 1.32.0 | MIT | https://onnxruntime.ai/ |
| openpyxl | 3.1.5 | MIT | https://openpyxl.readthedocs.io/ |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | https://github.com/pypa/packaging |
| pillow | 13.0.0 | MIT-CMU (HPND) | https://python-pillow.org/ |
| py_rust_stemmers | 0.1.8 | MIT | https://github.com/qdrant/py-rust-stemmers |
| pypdf | 7.3.1 | BSD-3-Clause | https://github.com/py-pdf/pypdf |
| python-docx | 1.2.0 | MIT | https://github.com/python-openxml/python-docx |
| PyYAML | 6.0.4 | MIT | https://pyyaml.org/ |
| requests | 2.34.2 | Apache-2.0 | https://github.com/psf/requests |
| tokenizers | 0.23.3 | Apache-2.0 | https://github.com/huggingface/tokenizers |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | https://github.com/tqdm/tqdm |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| urllib3 | 2.8.0 | MIT | https://github.com/urllib3/urllib3 |

Development-only packages (not shipped): `pytest 9.2.0` (MIT), `pluggy` (MIT), `iniconfig` (MIT).

> **Excluded due to license:** PyMuPDF / `fitz` is dual-licensed under AGPL-3.0 or a commercial license. It is **not** in `requirements.txt` and `scripts/build_native.sh` strips it from the built bundle; PDF text extraction uses `pypdf` (BSD-3-Clause). Do not re-enable PyMuPDF in distributed builds unless you comply with its license.

### Node.js runtime and refresh helper

| Component | Version | License | Source |
|---|---|---|---|
| Node.js | 24.11.0 | MIT (plus bundled third-party licenses in the Node distribution) | https://nodejs.org/ |

The `engine/refresh` SQLCipher reader is original MIT-licensed code and uses only Node's built-in `node:crypto` and `node:sqlite` modules.

## Models and language data (fetched locally; not committed)

| Component | Version | License | Source |
|---|---|---|---|
| BAAI/bge-small-zh-v1.5 (embedding model; int8 ONNX conversion) | model revision as pinned in docs/BUILDING.md | MIT | https://huggingface.co/BAAI/bge-small-zh-v1.5 |
| tessdata_fast (`chi_sim`, `eng`, `osd`, `snum`) | upstream `main` snapshot | Apache-2.0 | https://github.com/tesseract-ocr/tessdata_fast |
| Tesseract OCR (optional system fallback) | 5.x (system-installed, not bundled) | Apache-2.0 | https://github.com/tesseract-ocr/tesseract |

`engine/models` and `engine/tessdata` contain only README instructions in this repository. If you redistribute the built app or DMG, copy the upstream LICENSE files for the model and tessdata into the distribution package.

## Native app

`native/` is original Swift code (MIT). It uses only Apple system frameworks (SwiftUI, AppKit, Foundation, Vision, ServiceManagement); there are no third-party Swift package dependencies (`native/Package.swift` has an empty `dependencies` list). Project brand PNG/ICNS/SVG assets are original assets under `native/Resources/`.

## Rust keyword-search helper

`engine/fastsearch` (`wxidx-search`) has **no third-party crate dependencies** (`Cargo.lock` contains only the workspace package). It links only the Rust standard library.

## Apple frameworks

The native app and `engine/ocr/vision_ocr.swift` link against Apple system frameworks. These are provided by macOS and are not redistributed by this project.

## License compatibility notes

- Project code is MIT. MIT, BSD-2/3-Clause, Apache-2.0, ISC, PSF-2.0 and MPL-2.0 dependencies can be distributed together with their notices under MIT; MPL-2.0 obligations apply at the file level to `certifi` and apply only to files of the MPL-covered component.
- No GPL/AGPL code is included in the shipped runtime; PyMuPDF is intentionally excluded (see above).
- If you add a new dependency, update this file, `requirements.txt`, and include its license text in the built distribution.
