"""config.toml loading (stdlib tomllib) + env overrides.

Precedence: CLI flag > env var (WCA_*) > config.toml > built-in default.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .paths import Paths, default_paths

DEFAULT_CONFIG_NAME = "config.toml"


@dataclass
class ModelConfig:
    embed_model: str = "BAAI/bge-small-zh-v1.5"
    embed_dim: int = 512
    batch_size: int = 32
    hf_endpoint: str = "https://hf-mirror.com"
    device: str = "cpu"
    # t4 tuning (see docs/EMBED.md): 0 = let onnxruntime pick, use_int8 points at
    # the pre-quantized copy under data/models/bge-small-zh-v1.5-int8/
    threads: int = 0
    use_int8: bool = True
    providers: str = ""


@dataclass
class SearchConfig:
    keyword_weight: float = 0.5
    semantic_weight: float = 0.5
    top_k: int = 20
    rrf_k: int = 60


@dataclass
class TextConfig:
    max_chars: int = 200_000
    ocr_enabled: bool = False
    ocr_langs: str = "chi_sim+eng"
    tesseract: str = "tesseract"
    tessdata_dir: str = ""


@dataclass
class SyncConfig:
    """Ingest tuning for `wca sync` (see src/wca/sync.py)."""

    batch_size: int = 2000
    fts: bool = True
    progress_secs: float = 5.0


@dataclass
class Config:
    paths: Paths
    model: ModelConfig = field(default_factory=ModelConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    text: TextConfig = field(default_factory=TextConfig)
    sync: SyncConfig = field(default_factory=SyncConfig)
    raw: dict[str, Any] = field(default_factory=dict)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def find_config_file(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    cand = explicit or os.environ.get("WCA_CONFIG")
    if cand:
        p = Path(cand).expanduser()
        return p if p.exists() else None
    for p in (Path.cwd() / DEFAULT_CONFIG_NAME, _project_root() / DEFAULT_CONFIG_NAME):
        if p.exists():
            return p
    return None


def load_config(explicit: str | os.PathLike[str] | None = None) -> Config:
    path = find_config_file(explicit)
    raw: dict[str, Any] = {}
    if path is not None:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)

    p = raw.get("paths", {})
    # relative work_dir is resolved against the config file (or the project root), never the shell cwd
    base = path.parent if path is not None else _project_root()
    env_wd = os.environ.get("WCA_WORK_DIR")
    if env_wd:
        work_dir = Path(env_wd).expanduser()
    else:
        work_dir = Path(p.get("work_dir") or "data").expanduser()
        if not work_dir.is_absolute():
            work_dir = (base / work_dir).resolve()
    paths = default_paths(work_dir)
    overrides: dict[str, Path] = {}
    for key in ("wechat_root", "plain_db", "mcp_index", "mcp_keys"):
        if key in p:
            overrides[key] = Path(p[key]).expanduser()
    if overrides:
        paths = replace(paths, **overrides)

    m = raw.get("model", {})
    model = ModelConfig(
        embed_model=os.environ.get("WCA_EMBED_MODEL", m.get("embed_model", ModelConfig.embed_model)),
        embed_dim=int(m.get("embed_dim", ModelConfig.embed_dim)),
        batch_size=int(m.get("batch_size", ModelConfig.batch_size)),
        hf_endpoint=os.environ.get("HF_ENDPOINT", m.get("hf_endpoint", ModelConfig.hf_endpoint)),
        device=m.get("device", ModelConfig.device),
        threads=int(os.environ.get("WCA_EMBED_THREADS", m.get("threads", 0))),
        use_int8=_as_bool(m.get("use_int8", True)),
        providers=str(m.get("providers", "")),
    )
    s = raw.get("search", {})
    search = SearchConfig(
        keyword_weight=float(s.get("keyword_weight", SearchConfig.keyword_weight)),
        semantic_weight=float(s.get("semantic_weight", SearchConfig.semantic_weight)),
        top_k=int(s.get("top_k", SearchConfig.top_k)),
        rrf_k=int(s.get("rrf_k", SearchConfig.rrf_k)),
    )
    t = raw.get("text", {})
    text = TextConfig(
        max_chars=int(t.get("max_chars", TextConfig.max_chars)),
        ocr_enabled=bool(t.get("ocr_enabled", TextConfig.ocr_enabled)),
        ocr_langs=t.get("ocr_langs", TextConfig.ocr_langs),
        tesseract=t.get("tesseract", TextConfig.tesseract),
        tessdata_dir=str(t.get("tessdata_dir", TextConfig.tessdata_dir) or ""),
    )
    y = raw.get("sync", {})
    sync = SyncConfig(
        batch_size=int(y.get("batch_size", SyncConfig.batch_size)),
        fts=bool(y.get("fts", SyncConfig.fts)),
        progress_secs=float(y.get("progress_secs", SyncConfig.progress_secs)),
    )
    return Config(paths=paths, model=model, search=search, text=text, sync=sync, raw=raw)
