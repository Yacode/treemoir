"""Shared local search service (single resident vector/keyword engine).

    python -m wca.search_service serve --socket <path> --db <assets.db> [--work-dir DIR]

Owns: ONNX embedding model, FAISS Flat/HNSW snapshots + semantic metadata,
jieba tokenizer and the native keyword daemon client.  Web and every MCP
process are thin clients talking to this one process over a 0600 Unix socket
(see `wca.search_client`), so the ~1 GB vector stack is resident once instead
of once per client.

Protocol: newline-delimited JSON requests/responses on the Unix socket.
  {"method":"ping"}                      -> {"ok":true,"pid":...,"ready":bool}
  {"method":"warm"}                      -> {"ok":true,"result":{"warming":bool,...}}
  {"method":"status"}                    -> {"ok":true,"result":{...}}
  {"method":"query","params":{...}}      -> {"ok":true,"result": <wca.search.query>}
Errors: {"ok":false,"error":{"type":"...","message":"..."}}

Read-only with respect to the archive (queries open assets.db mode=ro).
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import signal
import socketserver
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .search_client import service_alive

_QUERY_KEYS = {
    "q", "mode", "chat", "since", "until", "types", "page", "limit",
    "sender", "context", "has_attachments", "group_only", "exts",
    "min_size", "max_size", "weights",
}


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


class SearchService:
    def __init__(self, cfg: Any, db_path: str | Path):
        self.cfg = cfg
        self.db_path = str(db_path)
        self.started = time.time()
        self.pid = os.getpid()
        self._ready = threading.Event()
        self._fts_ready = threading.Event()
        self._warm_lock = threading.Lock()
        self._warm_started = False
        self._warm_info: dict[str, Any] | None = None
        self._warm_error: str | None = None
        self._query_lock = threading.Lock()
        self._last_query_at = time.time()
        self._idle_unloaded_at: float | None = None
        try:
            self._idle_unload = max(0.0, float(os.environ.get("WCA_SEARCH_IDLE_UNLOAD", "600") or 0))
        except ValueError:
            self._idle_unload = 600.0
        self._idle_stop = threading.Event()
        self._idle_started = False

    def start_warm(self) -> None:
        with self._warm_lock:
            if self._warm_started:
                return
            self._warm_started = True

        def run() -> None:
            t0 = time.time()
            try:
                # Keyword (fts) queries only need the tokenizer; mark that phase
                # ready before the slower ONNX/FAISS warm so an early fts request
                # does not block 2-4 s behind vector loading.
                try:
                    from .search import fts_tokens
                    fts_tokens("预热")
                except Exception:
                    pass
                self._fts_ready.set()
                from .search import warm
                info = warm(self.cfg, self.db_path)
                self._warm_info = info if isinstance(info, dict) else {"info": info}
            except Exception as exc:  # noqa: BLE001 - never kill the service
                self._warm_error = f"{type(exc).__name__}: {exc}"
            finally:
                self._ready.set()
                print(
                    f"[search_service] warm done in {time.time() - t0:.2f}s "
                    f"error={self._warm_error} info={json.dumps(self._warm_info or {}, default=str)}",
                    file=sys.stderr, flush=True,
                )

        threading.Thread(target=run, name="search-warm", daemon=True).start()
        self._start_idle_reclaimer()

    def _start_idle_reclaimer(self) -> None:
        """Release the ~1 GB vector/model allocation after a long idle period.

        FAISS's IO_FLAG_MMAP does not actually avoid copying on macOS in the
        bundled faiss build (and IO_FLAG_MMAP_IFC crashes), so the only reliable
        way to stop the resident vector stack from sitting in swap is to drop the
        cached SemanticIndex/VectorStore/EmbeddingModel objects when nobody has
        searched for WCA_SEARCH_IDLE_UNLOAD seconds (default 600).  The next
        search transparently reloads them.
        """
        if self._idle_started or self._idle_unload <= 0:
            return
        self._idle_started = True

        def loop() -> None:
            while not self._idle_stop.wait(1.0):
                if time.time() - self._last_query_at < self._idle_unload:
                    continue
                if not self._ready.is_set():
                    continue
                with self._query_lock:
                    if time.time() - self._last_query_at < self._idle_unload:
                        continue
                    if self._release_caches():
                        self._idle_unloaded_at = time.time()
                        print("[search_service] released idle vector/model caches",
                              file=sys.stderr, flush=True)

        threading.Thread(target=loop, name="search-idle-reclaim", daemon=True).start()

    @staticmethod
    def _release_caches() -> bool:
        dropped = False
        try:
            from . import embed
            for table in (embed._SEMANTIC_SHARED, embed.VectorStore._INDEX_CACHE,
                          embed.VectorStore._FULL_CACHE, embed.VectorStore._HNSW_CACHE,
                          embed._MODEL_CACHE):
                if table:
                    table.clear()
                    dropped = True
        except Exception:
            pass
        try:
            from . import search as search_mod
            if search_mod._QUERY_CACHE:
                search_mod.cache_clear()
                dropped = True
        except Exception:
            pass
        gc.collect()
        try:
            import ctypes
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            libc.malloc_zone_pressure_relief(None, 0)
        except Exception:
            pass
        return dropped

    def _status(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "ready": self._ready.is_set(),
            "warming": not self._ready.is_set(),
            "warm": self._warm_info,
            "warm_error": self._warm_error,
            "uptime_s": round(time.time() - self.started, 1),
            "idle_unload_s": self._idle_unload,
            "idle_unloaded_at": self._idle_unloaded_at,
            "db": self.db_path,
        }

    def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(req, dict):
            return {"ok": False, "error": {"type": "ValueError", "message": "request must be an object"}}
        method = req.get("method")
        params = req.get("params") or {}
        if method == "ping":
            return {"ok": True, "result": self._status(), **_status_top(self._status())}
        if method == "status":
            return {"ok": True, "result": self._status()}
        if method == "warm":
            self.start_warm()
            return {"ok": True, "result": {
                "warming": not self._ready.is_set(),
                "ready": self._ready.is_set(),
                "pid": self.pid,
            }}
        if method == "query":
            if not isinstance(params, dict):
                return {"ok": False, "error": {"type": "ValueError", "message": "params must be an object"}}
            self.start_warm()
            self._last_query_at = time.time()
            mode = str(params.get("mode") or "auto").lower()
            if mode == "fts":
                if not self._fts_ready.wait(timeout=30.0):
                    return {"ok": False, "error": {"type": "TimeoutError", "message": "search service tokenizer warmup timed out"}}
            elif not self._ready.wait(timeout=120.0):
                return {"ok": False, "error": {"type": "TimeoutError", "message": "search service warmup timed out"}}
            from .search import query as wca_query
            kwargs = {k: v for k, v in params.items() if k in _QUERY_KEYS}
            if isinstance(kwargs.get("weights"), list):
                kwargs["weights"] = tuple(kwargs["weights"])
            try:
                # Serialize Python-side query execution: ONNX/fastsearch/faiss are
                # fast enough that one at a time keeps memory flat and avoids
                # concurrent model-loading races during warm.
                with self._query_lock:
                    result = wca_query(cfg=self.cfg, db=self.db_path, **kwargs)
                    self._last_query_at = time.time()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": {
                    "type": type(exc).__name__, "message": str(exc)}}
            return {"ok": True, "result": result}
        return {"ok": False, "error": {"type": "ValueError", "message": f"unknown method: {method}"}}


def _status_top(status: dict[str, Any]) -> dict[str, Any]:
    return {"pid": status["pid"], "ready": status["ready"]}


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.connection.settimeout(300.0)
        service: SearchService = self.server.service  # type: ignore[attr-defined]
        while True:
            try:
                line = self.rfile.readline(4 * 1024 * 1024)
            except OSError:
                break
            if not line:
                break
            if not line.strip():
                continue
            try:
                req = json.loads(line.decode("utf-8"))
                resp = service.handle(req)
            except Exception as exc:  # noqa: BLE001 - keep connection alive
                resp = {"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}
            try:
                out = json.dumps(resp, ensure_ascii=False, default=_json_default) + "\n"
                self.wfile.write(out.encode("utf-8"))
                self.wfile.flush()
            except OSError:
                break


class _ThreadedUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(args: argparse.Namespace) -> int:
    os.environ["WCA_SEARCH_SERVICE"] = "1"
    sock_path = Path(args.socket).expanduser()
    if service_alive(sock_path):
        print(f"[search_service] already running at {sock_path}", file=sys.stderr, flush=True)
        return 0
    if args.work_dir:
        os.environ["WCA_WORK_DIR"] = args.work_dir
    if args.config:
        os.environ["WCA_CONFIG"] = args.config
    from .config import load_config

    cfg = load_config()
    db_path = args.db or str(cfg.paths.assets_db)
    service = SearchService(cfg, db_path)

    sock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        sock_path.parent.chmod(0o700)
    except OSError:
        pass
    if sock_path.exists() or sock_path.is_symlink():
        try:
            sock_path.unlink()
        except OSError:
            pass
    server = _ThreadedUnixServer(str(sock_path), _Handler)
    server.service = service  # type: ignore[attr-defined]
    try:
        os.chmod(sock_path, 0o600)
    except OSError:
        pass
    try:
        (sock_path.parent / "vectors.pid").write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    def _stop(signum: int, _frame: Any) -> None:
        print(f"[search_service] signal {signum}, shutting down", file=sys.stderr, flush=True)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    service.start_warm()
    print(f"[search_service] listening socket={sock_path} db={db_path} pid={os.getpid()}",
          file=sys.stderr, flush=True)
    try:
        server.serve_forever(poll_interval=0.4)
    finally:
        try:
            server.server_close()
        except Exception:
            pass
        try:
            if sock_path.exists():
                sock_path.unlink()
        except OSError:
            pass
        try:
            pid_file = sock_path.parent / "vectors.pid"
            if pid_file.exists() and pid_file.read_text().strip() == str(os.getpid()):
                pid_file.unlink()
        except OSError:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wca.search_service")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_srv = sub.add_parser("serve", help="run the shared search service")
    p_srv.add_argument("--socket", required=True)
    p_srv.add_argument("--db", default=None)
    p_srv.add_argument("--work-dir", default=None)
    p_srv.add_argument("--config", default=None)
    p_srv.set_defaults(func=serve)
    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
