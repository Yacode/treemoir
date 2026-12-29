# Tesseract language data (not committed)

OCR uses the macOS Vision framework helper (`engine/ocr/vision_ocr.swift`, compiled to `wxidx-ocr`) by default. Tesseract is kept as an optional fallback; this directory is where the legacy build expects language data:

```
engine/tessdata/
  chi_sim.traineddata
  eng.traineddata
  osd.traineddata
  snum.traineddata
```

The files are from **[tesseract-ocr/tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast)** (Apache-2.0 License) and are **not** committed to keep the repository small. Fetch them with `scripts/prepare_runtime.sh` or:

```bash
for lang in chi_sim eng osd snum; do
  curl -fL -o "engine/tessdata/${lang}.traineddata" \
    "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/${lang}.traineddata"
done
```

Tesseract itself (Apache-2.0) is an optional system dependency (`brew install tesseract`); it is not bundled in the repository. When you distribute a built app, include the tessdata Apache-2.0 license text.
