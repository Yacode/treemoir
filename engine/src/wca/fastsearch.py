"""Client for the resident native keyword index daemon (`wxidx-search`).

The daemon owns an immutable index snapshot plus a tiny in-memory delta for
messages ingested after the snapshot.  It is intentionally optional: if the
binary/index/socket is unavailable every caller falls back to the historical
SQLite FTS path without changing result shapes.
"""
from __future__ import annotations

import fcntl
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Sequence

_cache: dict[str, Any] = {"checked": 0.0, "ready": False, "dir": None, "sock": None, "bin": None}

SOCK_NAME = "search.sock"
INDEX_NAME = "index.bin"


def _bin_candidates(cfg: Any) -> list[Path]:
    out: list[Path] = []
    env = os.environ.get("WECHAT_INDEX_FASTSEARCH_BIN")
    if env:
        out.append(Path(env).expanduser())
    here = Path(__file__).resolve()
    # repo: engine/src/wca/fastsearch.py; bundle: Resources/engine/src/wca/fastsearch.py
    for parent in here.parents:
        p = parent / "bin" / "wxidx-search"
        if p not in out:
            out.append(p)
        p2 = parent / "engine" / "bin" / "wxidx-search"
        if p2 not in out:
            out.append(p2)
    out.append(Path("/Applications/Treemoir.app/Contents/Resources/bin/wxidx-search"))
    return out


def _find_bin(cfg: Any) -> Path | None:
    for p in _bin_candidates(cfg):
        try:
            if p.is_file() and os.access(p, os.X_OK):
                return p
        except OSError:
            continue
    return None


def _fast_dir(cfg: Any) -> Path:
    env = os.environ.get("WCA_FASTSEARCH_DIR")
    if env:
        return Path(env).expanduser()
    work = Path(getattr(getattr(cfg, "paths", None), "work_dir", None) or (Path.home() / "Library/Application Support/Treemoir/data"))
    return work / "fastsearch"


def _same_db(cfg: Any, db_path: Any) -> bool:
    try:
        want = Path(getattr(cfg.paths, "assets_db")).resolve()
        got = Path(db_path).resolve() if db_path else want
        return want == got
    except Exception:
        return False


def available(cfg: Any, db_path: Any = None, *, try_start: bool = False) -> bool:
    """Cheap check whether the fast keyword index can serve this DB."""
    if os.environ.get("WCA_FASTSEARCH", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    if cfg is None or not _same_db(cfg, db_path):
        return False
    fdir = _fast_dir(cfg)
    if not (fdir / INDEX_NAME).is_file():
        return False
    sock = fdir / SOCK_NAME
    if sock.exists():
        try:
            if _ping(sock):
                return True
        except OSError:
            pass
    if try_start:
        return _ensure_daemon(cfg, fdir, sock) and _ping(sock)
    return False


def _ping(sock_path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            s.connect(str(sock_path))
            s.sendall(b"PING\n")
            data = s.recv(16)
            return data.startswith(b"PONG")
    except OSError:
        return False


def _ensure_daemon(cfg: Any, fdir: Path, sock_path: Path) -> bool:
    binary = _find_bin(cfg)
    if not binary:
        return False
    db = str(getattr(cfg.paths, "assets_db"))
    if not (fdir / INDEX_NAME).is_file():
        return False
    lock_path = fdir / "spawn.lock"
    try:
        lock_fh = open(lock_path, "a+")
    except OSError:
        return False
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        if _ping(sock_path):
            return True
        # A supervisor-managed daemon may be starting/building; only spawn if
        # no live pid file exists.
        pid_path = fdir / "daemon.pid"
        try:
            pid = int(pid_path.read_text().strip())
            if pid > 0:
                os.kill(pid, 0)
                return False
        except (OSError, ValueError):
            pass
        log = fdir / "searchd.log"
        try:
            fh = open(log, "ab")
        except OSError:
            fh = subprocess.DEVNULL
        cmd = [str(binary), "serve", "--db", db, "--dir", str(fdir), "--socket", str(sock_path)]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
            if fh is not subprocess.DEVNULL:
                fh.close()
            try:
                pid_path.write_text(str(proc.pid))
            except OSError:
                pass
        except OSError:
            return False
        deadline = time.time() + 1.5
        while time.time() < deadline:
            if _ping(sock_path):
                return True
            time.sleep(0.03)
        return False
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def _hex_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).encode("utf-8").hex()


def _unhex(value: str) -> str:
    if not value:
        return ""
    try:
        return bytes.fromhex(value).decode("utf-8", "replace")
    except ValueError:
        return ""


def search(
    cfg: Any,
    db_path: Any,
    tokens: Sequence[str],
    opts: Any,
    want: int,
) -> dict[str, Any] | None:
    """Run a keyword query through the daemon.  None means caller should fall back."""
    if getattr(opts, "has_attachments", False) or getattr(opts, "exts", None) or getattr(opts, "min_size", None) or getattr(opts, "max_size", None):
        return None
    if not available(cfg, db_path, try_start=True):
        return None
    fdir = _fast_dir(cfg)
    sock_path = fdir / SOCK_NAME
    types = list(getattr(opts, "types", None) or [])
    fields = [
        "Q",
        str(int(opts.after)) if getattr(opts, "after", None) else "",
        str(int(opts.before)) if getattr(opts, "before", None) else "",
        str(int(opts.base_type)) if getattr(opts, "base_type", None) is not None else "",
        ",".join(str(t).replace(",", " ") for t in types),
        _hex_text(getattr(opts, "chat", None) or ""),
        _hex_text(getattr(opts, "sender", None) or ""),
        "1" if getattr(opts, "group_only", False) else "0",
        str(max(1, min(int(want), 1000))),
        ",".join(_hex_text(t) for t in tokens if str(t).strip()),
    ]
    line = ("\t".join(fields) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2.0)
            s.connect(str(sock_path))
            s.sendall(line)
            fh = s.makefile("rb")
            first = fh.readline()
            if not first:
                return None
            head = first.decode("utf-8", "replace").rstrip("\r\n").split("\t")
            if head[0] != "OK" or len(head) < 5:
                return None
            try:
                op = head[1]
                total = int(head[2])
                capped = head[3] == "1"
                n = int(head[4])
                stale = len(head) > 5 and head[5].strip() == "1"
            except (ValueError, IndexError):
                return None
            lines = [first.decode("utf-8", "replace").rstrip("\r\n")]
            for _ in range(n):
                raw = fh.readline()
                if not raw:
                    break
                lines.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
            fh.close()
    except OSError:
        return None
    rows: list[dict[str, Any]] = []
    for line in lines[1 : 1 + n]:
        f = line.split("\t")
        if len(f) < 12:
            continue
        chat_id = _unhex(f[0])
        chat_name = _unhex(f[1])
        try:
            shard = int(f[2])
            local_id = int(f[3])
            ts = int(f[4])
            base_type = int(f[5])
            appmsg_type = int(f[6])
            is_sender = int(f[9]) != 0
            score = float(f[11])
        except ValueError:
            continue
        sender_name = _unhex(f[7])
        sender_username = _unhex(f[8])
        content = _unhex(f[10])
        rows.append({
            "chat_id": chat_id,
            "db_shard": shard,
            "local_id": local_id,
            "create_time": ts,
            "base_type": base_type,
            "appmsg_type": None if appmsg_type < 0 else appmsg_type,
            "sender_name": sender_name,
            "sender_username": sender_username,
            "is_sender": is_sender,
            "content": content,
            "rank": -score,
            "chat_name": chat_name or chat_id,
            "who": "我" if is_sender else (sender_name or sender_username or "?"),
        })
    return {"rows": rows, "operator": op, "total": total, "capped": capped,
            "engine": "fast", "stale": stale}
