"""Filesystem layout for the WeChat asset pipeline.

Everything is derived from config.toml; no paths are hard-coded in callers.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Neutral defaults only; real paths come from config.toml / env.
_HOME = Path.home()
DEFAULT_WECHAT_ROOT = _HOME / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"
DEFAULT_PLAIN_DB = _HOME / "Library/Application Support/Treemoir/plain/db_storage"
DEFAULT_MCP_INDEX = _HOME / "Library/Application Support/Treemoir/mcp_index.sqlite"
DEFAULT_MCP_KEYS = _HOME / "Library/Application Support/Treemoir/mcp_keys.json"


@dataclass(frozen=True)
class Paths:
    wechat_root: Path
    plain_db: Path
    mcp_index: Path
    mcp_keys: Path
    work_dir: Path

    @property
    def assets_db(self) -> Path:
        return self.work_dir / "assets.db"

    @property
    def files_dir(self) -> Path:
        return self.wechat_root / "msg" / "file"

    @property
    def attach_dir(self) -> Path:
        return self.wechat_root / "msg" / "attach"

    @property
    def video_dir(self) -> Path:
        return self.wechat_root / "msg" / "video"

    @property
    def message_db_dir(self) -> Path:
        return self.plain_db / "message"

    @property
    def contact_db(self) -> Path:
        return self.plain_db / "contact" / "contact.db.sqlite"

    @property
    def session_db(self) -> Path:
        return self.plain_db / "session" / "session.db.sqlite"

    def message_dbs(self) -> list[Path]:
        """message_0.db.sqlite .. message_N.db.sqlite, numeric order."""
        dbs = list(self.message_db_dir.glob("message_*.db.sqlite"))
        return sorted(dbs, key=lambda p: int(p.name.split("_")[1].split(".")[0]))

    def ensure_work_dir(self) -> Path:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        return self.work_dir


def default_paths(work_dir: str | os.PathLike[str] | None = None) -> Paths:
    wd = Path(work_dir or os.environ.get("WCA_WORK_DIR") or str(Path.cwd() / "data")).expanduser()
    return Paths(
        wechat_root=Path(os.environ.get("WCA_WECHAT_ROOT", DEFAULT_WECHAT_ROOT)),
        plain_db=Path(os.environ.get("WCA_PLAIN_DB", DEFAULT_PLAIN_DB)),
        mcp_index=Path(os.environ.get("WCA_MCP_INDEX", DEFAULT_MCP_INDEX)),
        mcp_keys=Path(os.environ.get("WCA_MCP_KEYS", DEFAULT_MCP_KEYS)),
        work_dir=wd,
    )
