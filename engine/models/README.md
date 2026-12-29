# Embedding model (not committed)

Treemoir uses **[BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)** (MIT License) for local semantic search. The built app expects a quantized int8 ONNX copy at:

```
engine/models/bge-small-zh-v1.5-int8/
  config.json
  tokenizer.json
  tokenizer_config.json
  special_tokens_map.json
  vocab.txt
  model_optimized.onnx
```

These binaries (~25 MB) are **not** committed to the repository. `scripts/prepare_runtime.sh` downloads the upstream files and runs:

```python
from onnxruntime.quantization import QuantType, quantize_dynamic
quantize_dynamic("model.onnx", "model_optimized.onnx", weight_type=QuantType.QInt8)
```

using the `BAAI/bge-small-zh-v1.5` ONNX export (`onnx/model.onnx`) and tokenizer/config from the model repository.

## License

- BAAI/bge-small-zh-v1.5: MIT License — see https://huggingface.co/BAAI/bge-small-zh-v1.5
- When you distribute a built app/DMG, include the upstream model license text in the package.

## Fallback

If the int8 directory is absent, the engine can fall back to fastembed's default model path (`use_int8 = false` in `config.toml`), but app bundle builds expect the int8 directory to exist. `scripts/build_native.sh` copies `engine/models/` into the app bundle.
