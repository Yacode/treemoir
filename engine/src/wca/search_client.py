"""Lightweight client for the shared local vector/keyword search service.

The service (`wca.search_service`) is a single Python process that owns the ONNX
embedding model, the FAISS/HNSW snapshots and the semantic metadata sidecar.
Web and every MCP stdio client talk to it over a 0600 Unix socket instead of
loading a ~1 GB vector stack per process.

Design constraints:
  * Optional: when the service cannot be reached (or WCA_SHARED_SEARCH=0) every
    call falls back to the historical in-process `wca.search.query`, so search
    keeps working even if the daemon is missing.
  * On-demand: MCP may run while the menu-bar app is not running; `ensure_service`
    spawns the shared daemon detached (under a spawn lock) and later callers
    reuse it.
  * Local-only + read-only: Unix socket in a 0700 dir, mode 0600, no TCP.
"""
from __future__ import annotations

import fcntl
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SOCK_REL = Path("search") / "v.sock"
_MAX_RESPONSE = 64 * 1024 * 1024


def shared_enabled() -> bool:
    return str(os.environ.get("WCA_SHARED_SEARCH", "1")).strip().lower() not in (
        "0", "false", "no", "off")


def _home_dir() -> Path:
    raw = os.environ.get("TREEMOIR_HOME") or os.environ.get("WECHAT_INDEX_HOME")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Library/Application Support/Treemoir"


def socket_path(cfg: Any = None) -> Path:
    env = os.environ.get("WCA_SEARCH_SOCKET")
    if env:
        return Path(env).expanduser()
    work = None
    if cfg is not None:
        paths = getattr(cfg, "paths", None)
        work = getattr(paths, "work_dir", None) if paths is not None else None
    if work:
        return Path(work).expanduser() / SOCK_REL
    return _home_dir() / "data" / SOCK_REL


def _json_default(value: Any) -> Any:
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return item()
        except Exception:
            pass
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    return str(value)


def _send(path: Path, payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    data = (json.dumps(payload, ensure_ascii=False, default=_json_default) + "\n").encode("utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(float(timeout))
        sock.connect(str(path))
        sock.sendall(data)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if b"\n" in chunk:
                break
            if total > _MAX_RESPONSE:
                raise ValueError("search service response too large")
    raw = b"".join(chunks)
    line = raw.split(b"\n", 1)[0]
    if not line:
        raise ValueError("empty response from search service")
    out = json.loads(line.decode("utf-8"))
    if not isinstance(out, dict):
        raise ValueError("invalid response from search service")
    return out


def service_alive(path: Path | None = None, cfg: Any = None, timeout: float = 0.4) -> bool:
    sock_path = path or socket_path(cfg)
    try:
        resp = _send(sock_path, {"method": "ping"}, timeout=timeout)
        return bool(resp.get("ok"))
    except Exception:
        return False


def _service_env(cfg: Any) -> dict[str, str]:
    env = dict(os.environ)
    env["WCA_SEARCH_SERVICE"] = "1"
    # Make sure the child resolves the same config/home as the caller.
    home = getattr(getattr(cfg, "paths", None), "work_dir", None)
    if os.environ.get("WECHAT_INDEX_HOME"):
        env["WECHAT_INDEX_HOME"] = os.environ["WECHAT_INDEX_HOME"]
    elif home is not None and Path(home).name == "data":
        env["WECHAT_INDEX_HOME"] = str(Path(home).parent)
    if not env.get("WCA_CONFIG"):
        cand = Path(env.get("WECHAT_INDEX_HOME") or _home_dir()) / "config.toml"
        if cand.is_file():
            env["WCA_CONFIG"] = str(cand)
    # Bundle/repo code path for `-m wca.search_service`.
    src_root = str(Path(__file__).resolve().parents[1])
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if src_root not in parts:
        parts.insert(0, src_root)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env.setdefault("HF_HUB_OFFLINE", "1")
    env.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    env.setdefault("PYTHONWARNINGS", "ignore::SyntaxWarning")
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _spawn_service(cfg: Any, db_path: Any, path: Path) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    work_dir = str(getattr(getattr(cfg, "paths", None), "work_dir", "") or "")
    cmd = [
        sys.executable, "-u", "-m", "wca.search_service", "serve",
        "--socket", str(path),
        "--db", str(db_path),
    ]
    if work_dir:
        cmd += ["--work-dir", work_dir]
    log_path = path.parent / "service.log"
    try:
        log_fh = open(log_path, "ab")
    except OSError:
        log_fh = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
            env=_service_env(cfg),
        )
    except OSError:
        return False
    finally:
        if log_fh is not subprocess.DEVNULL:
            try:
                log_fh.close()
            except OSError:
                pass
    try:
        (path.parent / "vectors.pid").write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass
    return True


def ensure_service(cfg: Any = None, db_path: Any = None, *, allow_spawn: bool = True,
                   wait: float = 8.0) -> bool:
    """Return True when a shared service answers on its socket."""
    if not shared_enabled() or cfg is None:
        return False
    path = socket_path(cfg)
    if service_alive(path):
        return True
    if not allow_spawn:
        return False
    db = str(db_path or getattr(getattr(cfg, "paths", None), "assets_db", "") or "")
    if not db:
        return False
    lock_path = path.parent / "spawn.lock"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = open(lock_path, "a+")
    except OSError:
        return False
    deadline = time.time() + max(float(wait), 0.5)
    locked = False
    try:
        while time.time() < deadline:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if service_alive(path):
                    return True
                time.sleep(0.1)
        if not locked:
            return service_alive(path)
        if service_alive(path):
            return True
        if not _spawn_service(cfg, db, path):
            return False
        while time.time() < deadline:
            if service_alive(path, timeout=0.25):
                return True
            time.sleep(0.05)
        return False
    finally:
        if locked:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            lock_fh.close()
        except OSError:
            pass


def proxy_warm(cfg: Any = None, db_path: Any = None) -> dict[str, Any] | None:
    """Ask the shared service to warm (non-blocking). None -> caller warms locally."""
    if not shared_enabled() or cfg is None:
        return None
    path = socket_path(cfg)
    if not ensure_service(cfg, db_path, allow_spawn=True, wait=6.0):
        return None
    try:
        resp = _send(path, {"method": "warm"}, timeout=5.0)
        if not resp.get("ok"):
            return None
        out = dict(resp.get("result") or {})
        out["proxied"] = True
        out["service"] = str(path)
        return out
    except Exception:
        return None


def _local_query(q: str = "", **kwargs: Any) -> dict[str, Any]:
    from .search import query as local_query
    return local_query(q, **kwargs)


def query(q: str = "", *, mode: str = "auto", chat: str | None = None,
          since: int | None = None, until: int | None = None,
          types: Any = None, page: int = 1, limit: int = 20,
          sender: str | None = None, context: int = 0,
          has_attachments: bool = False, group_only: bool = False,
          exts: Any = None, min_size: int | None = None,
          max_size: int | None = None, weights: Any = None,
          cfg: Any = None, db: Any = None) -> dict[str, Any]:
    """Drop-in replacement for `wca.search.query` backed by the shared service.

    Falls back transparently to the in-process implementation whenever the
    shared service is disabled, unreachable, or serving a different database.
    """
    local_kwargs: dict[str, Any] = dict(
        mode=mode, chat=chat, since=since, until=until, types=types,
        page=page, limit=limit, sender=sender, context=context,
        has_attachments=has_attachments, group_only=group_only, exts=exts,
        min_size=min_size, max_size=max_size, weights=weights, cfg=cfg,
    )
    if shared_enabled() and cfg is not None:
        try:
            cfg_db = Path(getattr(cfg.paths, "assets_db")).resolve()
            want_db = Path(db).resolve() if db else cfg_db
        except Exception:
            cfg_db = want_db = None
        if cfg_db is not None and want_db == cfg_db:
            path = socket_path(cfg)
            params = {
                "q": q, "mode": mode, "chat": chat, "since": since, "until": until,
                "types": list(types) if types is not None else None,
                "page": page, "limit": limit, "sender": sender, "context": context,
                "has_attachments": bool(has_attachments),
                "group_only": bool(group_only),
                "exts": list(exts) if exts is not None else None,
                "min_size": min_size, "max_size": max_size,
                "weights": list(weights) if weights is not None else None,
            }
            for attempt in range(2):
                if not ensure_service(cfg, db, allow_spawn=True, wait=8.0):
                    break
                try:
                    resp = _send(path, {"method": "query", "params": params}, timeout=240.0)
                    if resp.get("ok"):
                        result = resp.get("result")
                        if isinstance(result, dict):
                            return result
                    break
                except Exception:
                    if attempt == 0:
                        time.sleep(0.2)
                        continue
                    break
    return _local_query(q, db=db, **local_kwargs)
