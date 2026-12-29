#!/usr/bin/env python3
"""Sidecar supervisor launched by the Treemoir app.

Owns the local Web UI server, the WCA realtime watcher and the bounded
incremental embedding worker. Writes runtime state (port/token/status) to
the app data directory for the menu-bar shell and logs all child output.
"""
from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# common.py sets PYTHONPATH; import it after sys.path includes this directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RES_ROOT, app_home, child_env, ensure_config  # noqa: E402
from wca.wechat_version import detect_wechat_version  # noqa: E402


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def tail_text(path: Path, limit: int = 1200) -> str:
    try:
        data = path.read_bytes()
        if len(data) > limit:
            data = data[-limit:]
        return data.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def write_runtime(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".runtime.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


class Supervisor:
    def __init__(self) -> None:
        self.home = app_home()
        self.log_dir = self.home / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.chmod(0o700)
        self.runtime_path = self.home / "runtime.json"
        self.token = secrets.token_urlsafe(32)
        self.port = pick_free_port()
        self.started_at = now_iso()
        self.shutting_down = False
        self._shutdown_done = False
        self.parent_pid = int(os.environ.get("WECHAT_INDEX_PARENT_PID") or "0")
        self.no_watch = os.environ.get("WECHAT_INDEX_NO_WATCH") == "1"
        # Incremental embedding is safe to keep on: append-only vectors are served as
        # snapshot/HNSW base + exact tail; the ~850 MB FAISS/HNSW snapshots are only
        # rebuilt on threshold or compaction, not after every 300-row run.
        self.auto_embed = os.environ.get("WECHAT_INDEX_AUTO_EMBED", "1") != "0"
        self.no_push = os.environ.get("WECHAT_INDEX_NO_PUSH") == "1"
        # Background V2 image decode + thumbnail + OCR backfill (runs as a child of
        # this app so it inherits Treemoir.app's TCC permission; no extra prompts).
        self.no_media = os.environ.get("WECHAT_INDEX_NO_MEDIA") == "1"
        self.setup = ensure_config(self.home)
        # V4: clean installs have no assets.db yet; create an empty schema-only
        # database so the welcome wizard and status APIs can start. Existing
        # databases are never touched.
        empty_db = self.home / "data" / "assets.db"
        if not empty_db.exists():
            try:
                from wca.db import init_db
                init_db(empty_db, RES_ROOT / "engine" / "schema.sql")
                self.log(f"initialised empty index: {empty_db}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"empty index init failed: {exc!r}")
        self.wechat_version: dict[str, Any] = dict(self.setup.get("wechatVersion") or {})
        self.wechat_startup = (self.wechat_version.get("version"), self.wechat_version.get("build"))
        self.wechat_last_check = time.time()
        try:
            self.wechat_check_interval = max(1.0, float(os.environ.get("WECHAT_INDEX_VERSION_CHECK_INTERVAL", "30")))
        except ValueError:
            self.wechat_check_interval = 30.0
        self.env = child_env(self.home, Path(self.setup["configPath"]))
        self.env["WCA_AUTH_TOKEN"] = self.token
        self.env["WCA_REFRESH_CMD"] = str(RES_ROOT / "engine/refresh/wechat-refresh")
        self.env["WATCHDOG_DISABLED"] = "1"
        self.env["WCA_WATCH_QUIET"] = "1"
        self.web_proc: subprocess.Popen[bytes] | None = None
        self.watch_proc: subprocess.Popen[bytes] | None = None
        self.embed_proc: subprocess.Popen[bytes] | None = None
        self.push_proc: subprocess.Popen[bytes] | None = None
        self.media_proc: subprocess.Popen[bytes] | None = None
        self.search_proc: subprocess.Popen[bytes] | None = None
        self.web_log_fh: Any = None
        self.watch_log_fh: Any = None
        self.embed_log_fh: Any = None
        self.push_log_fh: Any = None
        self.media_log_fh: Any = None
        self.search_log_fh: Any = None
        self.search_restart_at = 0.0
        self.search_restarts = 0
        self.search_error: str | None = None
        self.searchvec_proc: subprocess.Popen[bytes] | None = None
        self.searchvec_log_fh: Any = None
        self.searchvec_restart_at = 0.0
        self.searchvec_restarts = 0
        self.searchvec_error: str | None = None
        self.searchvec_external = False
        self.media_restarts = 0
        self.media_last_done: str | None = None
        self.media_last_done_ts = 0.0
        self.media_next_at = 0.0
        self.media_error: str | None = None
        # Media progress is served from the last persisted snapshot; a background
        # thread refreshes it off the state-write hot path (startup must never run
        # attachment full-table counts synchronously).
        self._media_progress: dict[str, Any] | None = self._load_media_progress()
        self._media_progress_at = 0.0
        self._media_progress_stop = threading.Event()
        self._media_progress_thread: threading.Thread | None = None
        self.push_restart_at = 0.0
        self.push_restarts = 0
        self.push_error: str | None = None
        self.web_restart_at = 0.0
        self.watch_restart_at = 0.0
        self.watch_restarts = 0
        self.embed_next_at = time.time() + 25.0
        self._pending_refresh_at = 0.0
        self.embed_pending = self._pending_count()
        self.embed_last_run: str | None = None
        self.embed_error: str | None = None
        self.web_error: str | None = None
        self.watch_error: str | None = None
        self.ready = False
        self.state: dict[str, Any] = {}
        self._last_state_write = 0.0

    # ------------------------------------------------------------- utilities
    def log(self, message: str) -> None:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)

    def _wechat_supported(self) -> bool:
        return bool(self.wechat_version.get("supported"))

    def refresh_wechat_version(self, force: bool = False) -> None:
        """Re-read WeChat's Info.plist; surface upgrades/unsupported versions."""
        now = time.time()
        if not force and now - self.wechat_last_check < self.wechat_check_interval:
            return
        self.wechat_last_check = now
        configured = self.setup.get("wechatApp") if isinstance(self.setup.get("wechatApp"), str) else None
        try:
            info = detect_wechat_version(configured_app_path=configured or None)
        except Exception as exc:  # noqa: BLE001 - detection must never crash the supervisor
            info = {
                "ok": False,
                "detected": False,
                "appPath": configured or "",
                "version": None,
                "build": None,
                "status": "detect_failed",
                "supported": False,
                "code": "WECHAT_VERSION_CHECK_FAILED",
                "message": f"微信版本检查失败：{exc}",
                "guidance": "无法验证微信版本，已暂停自动密钥捕获与数据库刷新。请重启应用或手动导入密钥。",
                "checkedAt": now_iso(),
            }
        prev = self.wechat_version
        if (info.get("version") != prev.get("version")
                or info.get("build") != prev.get("build")
                or info.get("status") != prev.get("status")):
            self.log(
                "wechat version: %s (build %s) [%s]%s"
                % (
                    info.get("version"),
                    info.get("build"),
                    info.get("status"),
                    (" — " + str(info.get("guidance"))) if not info.get("supported") else "",
                )
            )
        startup_version, startup_build = self.wechat_startup
        if startup_version is not None and (
            info.get("version") != startup_version or info.get("build") != startup_build
        ):
            info["changedFrom"] = {"version": startup_version, "build": startup_build}
            info["changeWarning"] = (
                f"检测到微信版本已变更：{startup_version}（{startup_build}）→ "
                f"{info.get('version')}（{info.get('build')}）"
                + ("，已暂停自动密钥捕获与刷新。" if not info.get("supported") else "，请留意兼容性。")
            )
        self.wechat_version = info
        self.setup["wechatVersion"] = info

    def _append_log(self, name: str):
        p = self.log_dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        fh = p.open("ab")
        try:
            if p.stat().st_size > 4 * 1024 * 1024:
                fh.close()
                p.rename(p.with_name(p.name + ".1"))
                fh = p.open("ab")
        except OSError:
            pass
        return fh

    def _db_path(self) -> Path:
        return self.home / "data/assets.db"

    def _pending_count(self) -> int | None:
        db = self._db_path()
        if not db.is_file():
            return None
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            try:
                row = conn.execute("SELECT count(*) FROM embed_pending").fetchone()
                return int(row[0]) if row else 0
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def _media_progress_file(self) -> Path:
        return self.home / "data" / "media_progress.json"

    def _load_media_progress(self) -> dict[str, Any] | None:
        """Load the last persisted media snapshot (O(1), never scans SQLite)."""
        try:
            data = json.loads(self._media_progress_file().read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("phase"):
                return data
        except (OSError, ValueError):
            pass
        return None

    def _media_progress_counts(self, max_age: float = 0.0, *, force: bool = False) -> dict[str, Any] | None:
        """Progress counters for V2 decode / OCR (menu bar + /api/media-progress).

        One aggregate scan over attachments replaces six separate COUNT(*) queries
        (measured ~5 s combined on the 164k-image real DB).  Callers on the UI/state
        path use the cached snapshot; only the background refresher invokes this.
        """
        now = time.time()
        if not force and max_age and self._media_progress is not None and now - self._media_progress_at < max_age:
            return self._media_progress
        db = self._db_path()
        if not db.is_file():
            return self._media_progress
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
            conn.execute("PRAGMA busy_timeout=1000")
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(attachments)")}
                if "decoded_path" not in cols:
                    return self._media_progress
                row = conn.execute(
                    "SELECT"
                    " coalesce(sum(CASE WHEN kind='image' AND decrypt_state='v2_locked' THEN 1 ELSE 0 END),0),"
                    " coalesce(sum(CASE WHEN kind='image' AND decrypt_state='v2_locked' AND decoded_path IS NOT NULL THEN 1 ELSE 0 END),0),"
                    " coalesce(sum(CASE WHEN kind='image' AND decrypt_state='v2_locked' AND decoded_path IS NULL"
                    "   AND json_extract(coalesce(meta_json,'{}'),'$.decode_error') IS NOT NULL THEN 1 ELSE 0 END),0),"
                    " coalesce(sum(CASE WHEN kind='image' AND (decrypt_state='plain' OR"
                    "   (decrypt_state='v2_locked' AND decoded_path IS NOT NULL)) AND thumb_path IS NOT NULL THEN 1 ELSE 0 END),0),"
                    " coalesce(sum(CASE WHEN kind='image' AND ocr_status='done' THEN 1 ELSE 0 END),0),"
                    " coalesce(sum(CASE WHEN kind='image' AND ocr_status='failed' THEN 1 ELSE 0 END),0),"
                    " coalesce(sum(CASE WHEN kind='image' AND ocr_status='none' AND thumb_path IS NOT NULL AND"
                    "   (decrypt_state='plain' OR (decrypt_state='v2_locked' AND decoded_path IS NOT NULL))"
                    "   THEN 1 ELSE 0 END),0)"
                    " FROM attachments"
                ).fetchone()
                v2_total, v2_decoded, v2_failed, ocr_total, ocr_done, ocr_failed, ocr_pending = (
                    int(x or 0) for x in row)
            finally:
                conn.close()
            v2_pending = max(0, v2_total - v2_decoded - v2_failed)
            if v2_pending > 0:
                phase = "decode"
            elif ocr_pending > 0:
                phase = "ocr"
            else:
                phase = "done"
            self._media_progress = {
                "phase": phase,
                "v2_total": v2_total, "v2_decoded": v2_decoded,
                "v2_failed": v2_failed, "v2_pending": v2_pending,
                "ocr_total": ocr_total, "ocr_done": ocr_done,
                "ocr_failed": ocr_failed, "ocr_pending": ocr_pending,
                "updatedAt": now_iso(),
            }
            self._media_progress_at = now
            try:
                p = self._media_progress_file()
                p.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".media_progress.", dir=str(p.parent))
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self._media_progress, fh, ensure_ascii=False)
                os.chmod(tmp, 0o600)
                os.replace(tmp, p)
            except OSError:
                pass
            return self._media_progress
        except sqlite3.Error:
            return self._media_progress

    def _start_media_progress_refresher(self) -> None:
        if self._media_progress_thread is not None and self._media_progress_thread.is_alive():
            return

        def loop() -> None:
            next_at = time.time() + 0.5
            while not self._media_progress_stop.wait(0.5):
                if self.shutting_down:
                    return
                now = time.time()
                if now < next_at:
                    continue
                running = self.media_proc is not None and self.media_proc.poll() is None
                cached = self._media_progress
                # Idle steady state: the media backfill already reported done and
                # no worker is running -> do not scan the 164k-image table at all.
                if not running and cached is not None and cached.get("phase") == "done":
                    next_at = now + 3600.0
                    continue
                try:
                    self._media_progress_counts(0.0, force=True)
                except Exception:  # noqa: BLE001 - stats must never kill the thread
                    pass
                running = self.media_proc is not None and self.media_proc.poll() is None
                phase = (self._media_progress or {}).get("phase")
                next_at = now + (15.0 if running else (60.0 if phase != "done" else 3600.0))

        self._media_progress_thread = threading.Thread(
            target=loop, name="wca-media-progress", daemon=True)
        self._media_progress_thread.start()

    def _write_state(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_state_write < 1.0:
            return
        self._last_state_write = now
        web_status = "starting"
        if self.ready:
            web_status = "running"
        if self.web_error:
            web_status = "error"
        watch_status = "disabled"
        if not self.no_watch and self._can_watch():
            if self.watch_proc is not None:
                watch_status = "running"
            elif self.watch_restart_at:
                watch_status = "restarting"
            elif self.watch_error:
                watch_status = "error"
            else:
                watch_status = "starting"
        elif not self.no_watch and not self._can_watch():
            watch_status = "version_blocked" if not self._wechat_supported() else "permission_required"
        embed_status = "disabled"
        if self.auto_embed and self.watch_proc is not None:
            if self.embed_proc is not None:
                embed_status = "running"
            else:
                embed_status = "idle"
        elif self.auto_embed and not self.no_watch:
            embed_status = "waiting"
        push_status = "disabled"
        if not self.no_push:
            if self.push_proc is not None and self.push_proc.poll() is None:
                push_status = "running"
            elif self.push_restart_at:
                push_status = "restarting"
            elif self.push_error:
                push_status = "error"
            else:
                push_status = "starting"
        media_status = "disabled"
        if not self.no_media:
            if self.media_proc is not None and self.media_proc.poll() is None:
                media_status = "running"
            elif self.media_error:
                media_status = "error"
            elif self.media_last_done:
                media_status = "idle"
            elif self._can_watch():
                media_status = "starting"
            else:
                media_status = "version_blocked" if not self._wechat_supported() else "permission_required"
        push_info: dict[str, Any] = {}
        try:
            raw = (self.home / "push/status.json").read_text(encoding="utf-8")
            v = json.loads(raw)
            if isinstance(v, dict):
                push_info = v
        except (OSError, ValueError):
            pass
        search_status = "disabled"
        if self.search_proc is not None and self.search_proc.poll() is None:
            search_status = "running"
        elif self.search_restart_at:
            search_status = "restarting"
        elif self.search_error:
            search_status = "error"
        elif self._search_binary() is not None:
            search_status = "starting"
        searchvec_status = "starting"
        if self.searchvec_proc is not None and self.searchvec_proc.poll() is None:
            searchvec_status = "running"
        elif self.searchvec_external:
            searchvec_status = "running"
        elif self.searchvec_restart_at:
            searchvec_status = "restarting"
        elif self.searchvec_error:
            searchvec_status = "error"
        payload = {
            "v": 1,
            "pid": os.getpid(),
            "parentPid": self.parent_pid or None,
            "startedAt": self.started_at,
            "updatedAt": now_iso(),
            "ready": self.ready,
            "port": self.port,
            "token": self.token if self.ready else None,
            "web": {
                "status": web_status,
                "pid": self.web_proc.pid if self.web_proc and self.web_proc.poll() is None else None,
                "error": (tail_text(self.log_dir / "web.log", 500) if self.web_error else None),
            },
            "watch": {
                "status": watch_status,
                "pid": self.watch_proc.pid if self.watch_proc and self.watch_proc.poll() is None else None,
                "restarts": self.watch_restarts,
                "error": self.watch_error,
            },
            "embed": {
                "status": embed_status,
                "pid": self.embed_proc.pid if self.embed_proc and self.embed_proc.poll() is None else None,
                "pending": self.embed_pending,
                "lastRunAt": self.embed_last_run,
                "error": self.embed_error,
            },
            "push": {
                "status": push_status,
                "pid": self.push_proc.pid if self.push_proc and self.push_proc.poll() is None else None,
                "restarts": self.push_restarts,
                "error": self.push_error or (push_info.get("lastError") if isinstance(push_info, dict) else None),
                "info": push_info,
            },
            "media": {
                "status": media_status,
                "pid": self.media_proc.pid if self.media_proc and self.media_proc.poll() is None else None,
                "restarts": self.media_restarts,
                "lastDoneAt": self.media_last_done,
                "error": self.media_error or (tail_text(self.log_dir / "media.log", 400) if self.media_error else None),
                "progress": self._media_progress if not self.no_media else None,
            },
            "search": {
                "status": search_status,
                "pid": self.search_proc.pid if self.search_proc and self.search_proc.poll() is None else None,
                "restarts": self.search_restarts,
                "error": self.search_error,
            },
            "vectorSearch": {
                "status": searchvec_status,
                "pid": self.searchvec_proc.pid if self.searchvec_proc and self.searchvec_proc.poll() is None else None,
                "external": self.searchvec_external,
                "restarts": self.searchvec_restarts,
                "error": self.searchvec_error,
            },
            "setup": self.setup,
            "wechatVersion": self.wechat_version,
            "shuttingDown": self.shutting_down,
            "index": self._index_summary() if self.ready else None,
        }
        self.state = payload
        try:
            write_runtime(self.runtime_path, payload)
        except OSError as exc:
            self.log(f"runtime write failed: {exc}")

    def _index_summary(self) -> dict[str, Any] | None:
        """Cheap status for the menu: watch_state.json + coverage copy (no SQL scans)."""
        summary: dict[str, Any] = {}
        try:
            ws = json.loads((self.home / "data/watch_state.json").read_text(encoding="utf-8"))
            summary["lastCycleAt"] = ws.get("last_cycle_at")
            summary["watchErrors"] = ws.get("consecutive_errors")
            summary["lastError"] = ws.get("last_error")
        except (OSError, ValueError):
            pass
        try:
            cov = json.loads(
                (self.home / "data/vectors/BAAI__bge-small-zh-v1.5/coverage.json").read_text(encoding="utf-8")
            )
            summary["coveragePct"] = cov.get("coverage_pct")
            summary["coveredMessages"] = cov.get("covered_messages")
            summary["chunks"] = cov.get("chunks")
            summary["updatedAt"] = cov.get("updated_at")
            summary["coverageAsOf"] = cov.get("coverage_as_of")
            summary["messagesTotal"] = cov.get("messages_total")
            summary["pending"] = self.embed_pending
        except (OSError, ValueError):
            pass
        return summary or None

    def _can_watch(self) -> bool:
        if self.no_watch:
            return False
        if not self._wechat_supported():
            return False
        if not self.setup.get("configExists"):
            return False
        if not self.setup.get("accountId") and not self.setup.get("accounts"):
            # Clean Mac: no WeChat account detected yet; wait for the wizard recheck.
            return False
        if self.setup.get("tccDenied") or self.setup.get("error") in ("DATA_ACCESS_DENIED", "NO_DATA_ROOT"):
            return False
        return True

    # -------------------------------------------------------------- children
    def start_web(self) -> None:
        if self.web_log_fh is None:
            self.web_log_fh = self._append_log("web.log")
        cmd = [sys.executable, "-u", "-m", "wca", "serve", "--port", str(self.port)]
        self.log("starting web: %s" % " ".join(cmd))
        self.web_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.web_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.web_error = None
        self.web_restart_at = 0.0

    def wait_web_ready(self, timeout: float = 150.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self.shutting_down:
            if self.web_proc is None:
                return False
            rc = self.web_proc.poll()
            if rc is not None:
                self.web_error = f"Web 服务启动失败（退出码 {rc}）：{tail_text(self.log_dir / 'web.log', 500)}"
                self.log(self.web_error)
                self.web_proc = None
                return False
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    self.ready = True
                    self.web_error = None
                    self.log(f"web ready on 127.0.0.1:{self.port}")
                    self._write_state(force=True)
                    return True
            except OSError:
                time.sleep(0.25)
        self.web_error = "Web 服务启动超时"
        self.log(self.web_error)
        return False

    def start_watch(self) -> None:
        if not self._can_watch():
            return
        if self.watch_log_fh is None:
            self.watch_log_fh = self._append_log("watch.stderr.log")
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "wca",
            "watch",
            "--interval",
            "2",
            "--debounce",
            "3",
            "--files-every",
            "300",
            "--since-days",
            "45",
            "--quiet",
        ]
        self.log("starting watcher")
        self.watch_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.watch_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.watch_error = None

    def start_embed(self) -> None:
        if self.embed_log_fh is None:
            self.embed_log_fh = self._append_log("embed.log")
        cmd = [
            "/usr/bin/nice",
            "-n",
            "10",
            sys.executable,
            "-u",
            "-m",
            "wca",
            "embed",
            "--months",
            "12",
            "--threads",
            "2",
            "--max-seconds",
            "90",
            "--limit",
            "300",
            "--quiet",
        ]
        self.log("starting bounded incremental embed")
        self.embed_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.embed_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.embed_error = None
        self.embed_last_run = now_iso()

    def _search_binary(self) -> Path | None:
        for cand in (RES_ROOT / "bin" / "wxidx-search",
                     RES_ROOT / "engine" / "bin" / "wxidx-search",
                     Path(__file__).resolve().parents[1] / "bin" / "wxidx-search"):
            try:
                if cand.is_file() and os.access(cand, os.X_OK):
                    return cand
            except OSError:
                continue
        return None

    def _fast_dir(self) -> Path:
        return self.home / "data" / "fastsearch"

    def start_search(self) -> None:
        binary = self._search_binary()
        if not binary:
            return
        fdir = self._fast_dir()
        fdir.mkdir(parents=True, exist_ok=True)
        if self.search_log_fh is None:
            self.search_log_fh = self._append_log("searchd.log")
        sock = fdir / "search.sock"
        cmd = [str(binary), "serve", "--db", str(self._db_path()), "--dir", str(fdir), "--socket", str(sock)]
        self.log("starting search daemon: %s" % binary)
        self.search_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.search_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.search_error = None
        self.search_restart_at = 0.0
        try:
            (fdir / "daemon.pid").write_text(str(self.search_proc.pid), encoding="utf-8")
        except OSError:
            pass

    # --------------------------------------------------- shared vector search
    def _searchvec_socket(self) -> Path:
        return self.home / "data" / "search" / "v.sock"

    def _searchvec_alive(self) -> bool:
        try:
            from wca.search_client import service_alive
            return bool(service_alive(self._searchvec_socket(), timeout=0.3))
        except Exception:
            return False

    def start_search_service(self) -> None:
        """Start the single resident vector/keyword search service (or reuse one)."""
        sock = self._searchvec_socket()
        if self._searchvec_alive():
            if not self.searchvec_external:
                self.log("reusing existing shared search service on %s" % sock)
            self.searchvec_external = True
            self.searchvec_error = None
            self.searchvec_restart_at = 0.0
            return
        self.searchvec_external = False
        if self.searchvec_log_fh is None:
            self.searchvec_log_fh = self._append_log("search_service.log")
        sock.parent.mkdir(parents=True, exist_ok=True)
        try:
            sock.parent.chmod(0o700)
        except OSError:
            pass
        env = dict(self.env)
        env["WCA_SEARCH_SERVICE"] = "1"
        cmd = [
            sys.executable, "-u", "-m", "wca.search_service", "serve",
            "--socket", str(sock),
            "--db", str(self._db_path()),
            "--work-dir", str(self.home / "data"),
        ]
        self.log("starting shared vector search service")
        self.searchvec_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=self.searchvec_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.searchvec_error = None
        self.searchvec_restart_at = 0.0

    def wait_search_service_ready(self, timeout: float = 8.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and not self.shutting_down:
            if self.searchvec_external:
                return True
            proc = self.searchvec_proc
            if proc is not None and proc.poll() is not None:
                return False
            if self._searchvec_alive():
                return True
            time.sleep(0.05)
        return self._searchvec_alive()

    def start_media(self) -> None:
        if self.no_media or not self._can_watch():
            return
        if self.media_log_fh is None:
            self.media_log_fh = self._append_log("media.log")
        cmd = [
            "/usr/bin/nice",
            "-n",
            "5",
            sys.executable,
            "-u",
            "-m",
            "wca",
            "files",
            "decode",
            "--workers",
            "2",
            "--ocr",
            "--progress-secs",
            "60",
        ]
        self.log("starting media decode/ocr worker")
        self.media_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.media_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.media_error = None

    def start_push(self) -> None:
        if self.no_push:
            return
        if self.push_log_fh is None:
            self.push_log_fh = self._append_log("push.log")
        cmd = [sys.executable, "-u", "-m", "wca.push.worker"]
        self.log("starting push worker")
        self.push_proc = subprocess.Popen(
            cmd,
            cwd=str(self.home),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self.push_log_fh,
            stderr=subprocess.STDOUT,
        )
        self.push_error = None
        self.push_restart_at = 0.0

    def _handle_control_flags(self) -> None:
        """Handle tiny control flags written by the local Web UI (recheck / sync now)."""
        recheck = self.home / ".recheck"
        if recheck.exists():
            try:
                recheck.unlink()
            except OSError:
                pass
            try:
                self.setup = ensure_config(self.home)
                self.wechat_version = dict(self.setup.get("wechatVersion") or {})
                self.wechat_startup = (self.wechat_version.get("version"), self.wechat_version.get("build"))
                self.env = child_env(self.home, Path(self.setup["configPath"]))
                self.env["WCA_AUTH_TOKEN"] = self.token
                self.env["WCA_REFRESH_CMD"] = str(RES_ROOT / "engine/refresh/wechat-refresh")
                self.env["WATCHDOG_DISABLED"] = "1"
                self.env["WCA_WATCH_QUIET"] = "1"
                self.log("manual recheck: setup_error=%s tccDenied=%s" % (
                    self.setup.get("error"), self.setup.get("tccDenied")))
            except Exception as exc:  # noqa: BLE001
                self.log(f"manual recheck failed: {exc!r}")
            self._write_state(force=True)
        wake = self.home / ".sync-now"
        if wake.exists():
            try:
                wake.unlink()
            except OSError:
                pass
            self.embed_next_at = time.time()
            self._pending_refresh_at = 0.0
            if not self.no_watch and self._can_watch() and self.watch_proc is None and not self.watch_restart_at:
                try:
                    self.start_watch()
                except Exception as exc:  # noqa: BLE001
                    self.log(f"manual sync start failed: {exc!r}")
            self.log("manual sync requested")
            self._write_state(force=True)

    def monitor(self) -> None:
        self._handle_control_flags()
        self.refresh_wechat_version()
        now = time.time()
        if self.watch_proc is not None and not self._wechat_supported():
            self.log("stopping watcher: WeChat version is no longer verified")
            self._terminate(self.watch_proc, "watch")
            self.watch_proc = None
            self.watch_error = None
            self.watch_restart_at = 0.0
        # Web server supervision
        if self.web_proc is not None:
            rc = self.web_proc.poll()
            if rc is not None:
                self.log(f"web exited rc={rc}")
                self.web_proc = None
                self.ready = False
                self.web_error = f"Web 服务退出（{rc}）：{tail_text(self.log_dir / 'web.log', 500)}"
                self.web_restart_at = now + 3.0
        elif not self.shutting_down and self.web_restart_at and now >= self.web_restart_at:
            self.start_web()
            self.wait_web_ready(timeout=90)

        # Watcher supervision
        if self.watch_proc is not None:
            rc = self.watch_proc.poll()
            if rc is not None:
                self.log(f"watcher exited rc={rc}")
                self.watch_proc = None
                self.watch_restarts += 1
                self.watch_error = (
                    f"同步进程退出（{rc}）：{tail_text(self.log_dir / 'watch.stderr.log', 400)}"
                )
                self.watch_restart_at = now + min(30.0, 3.0 * self.watch_restarts)
        elif not self.no_watch and self._can_watch() and self.watch_restart_at and now >= self.watch_restart_at:
            self.start_watch()
        elif not self.no_watch and self._can_watch() and self.watch_proc is None and not self.watch_restart_at:
            self.start_watch()

        # Bounded incremental embedding of pending/new messages only
        if self.auto_embed and self.watch_proc is not None and not self.shutting_down:
            if self.embed_proc is not None:
                rc = self.embed_proc.poll()
                if rc is not None:
                    self.log(f"embed worker exited rc={rc}")
                    self.embed_proc = None
                    self.embed_pending = self._pending_count()
                    if rc not in (0,):
                        self.embed_error = f"增量向量任务退出（{rc}）：{tail_text(self.log_dir / 'embed.log', 400)}"
                    else:
                        self.embed_error = None
                    self.embed_next_at = now + 8.0
            elif now >= self.embed_next_at:
                self.embed_pending = self._pending_count()
                if self.embed_pending and self.embed_pending > 0:
                    self.start_embed()
                else:
                    self.embed_next_at = now + 60.0
                    self.embed_error = None

        # Pending queue is a live DB count, independent of auto_embed; refresh it
        # every 15 s so the menu does not show the startup value forever.
        if not self.shutting_down and now >= self._pending_refresh_at:
            self.embed_pending = self._pending_count()
            self._pending_refresh_at = now + 15.0

        # Background V2 decode + thumbnail + OCR backfill (resumable)
        if not self.no_media and self._can_watch() and not self.shutting_down:
            if self.media_proc is not None:
                rc = self.media_proc.poll()
                if rc is not None:
                    self.log(f"media worker exited rc={rc}")
                    self.media_proc = None
                    if rc == 0:
                        self.media_error = None
                        self.media_last_done = now_iso()
                        self.media_last_done_ts = now
                        self.media_next_at = now + 6 * 3600.0
                    else:
                        self.media_restarts += 1
                        self.media_error = (
                            f"媒体解码任务退出（{rc}）：{tail_text(self.log_dir / 'media.log', 400)}"
                        )
                        self.media_next_at = now + min(120.0, 5.0 * max(1, self.media_restarts))
            elif now >= self.media_next_at and (not self.media_last_done_ts or now - self.media_last_done_ts >= 6 * 3600.0):
                try:
                    self.start_media()
                except Exception as exc:  # noqa: BLE001
                    self.media_error = f"媒体解码任务启动失败：{exc}"
                    self.media_next_at = now + 10.0

        # Native keyword index daemon (wxidx-search): optional fast path
        if self._search_binary() is not None:
            if self.search_proc is not None:
                rc = self.search_proc.poll()
                if rc is not None:
                    self.log(f"search daemon exited rc={rc}")
                    self.search_proc = None
                    if rc != 0:
                        self.search_restarts += 1
                        self.search_error = f"搜索索引服务退出（{rc}）：{tail_text(self.log_dir / 'searchd.log', 400)}"
                        self.search_restart_at = now + min(120.0, 5.0 * max(1, self.search_restarts))
                    else:
                        self.search_error = None
                        self.search_restart_at = now + 3.0
            elif not self.shutting_down and self.search_restart_at and now >= self.search_restart_at:
                try:
                    self.start_search()
                except Exception as exc:  # noqa: BLE001
                    self.search_error = f"搜索索引服务启动失败：{exc}"
                    self.search_restart_at = now + 10.0
            elif not self.shutting_down and self.search_proc is None and self.search_restart_at == 0.0:
                try:
                    self.start_search()
                except Exception as exc:  # noqa: BLE001
                    self.search_error = f"搜索索引服务启动失败：{exc}"
                    self.search_restart_at = now + 10.0

        # Shared vector/keyword search service (Web + MCP clients)
        if self.searchvec_proc is not None:
            rc = self.searchvec_proc.poll()
            if rc is not None:
                self.log(f"shared search service exited rc={rc}")
                self.searchvec_proc = None
                if rc != 0:
                    self.searchvec_restarts += 1
                    self.searchvec_error = (
                        f"共享搜索服务退出（{rc}）：{tail_text(self.log_dir / 'search_service.log', 400)}"
                    )
                    self.searchvec_restart_at = now + min(30.0, 5.0 * max(1, self.searchvec_restarts))
                else:
                    self.searchvec_error = None
                    self.searchvec_restart_at = now + 2.0
        elif self.searchvec_external:
            if not self._searchvec_alive():
                self.searchvec_external = False
                self.log("shared search service socket went away; restarting")
                self.searchvec_restart_at = now
        elif not self.shutting_down and self.searchvec_restart_at and now >= self.searchvec_restart_at:
            try:
                self.start_search_service()
            except Exception as exc:  # noqa: BLE001
                self.searchvec_error = f"共享搜索服务启动失败：{exc}"
                self.searchvec_restart_at = now + 10.0

        # Push worker supervision (scheduled summaries + keyword alerts + manual requests)
        if self.push_proc is not None:
            rc = self.push_proc.poll()
            if rc is not None:
                self.log(f"push worker exited rc={rc}")
                self.push_proc = None
                self.push_restarts += 1
                self.push_error = f"推送 worker 退出（{rc}）：{tail_text(self.log_dir / 'push.log', 400)}"
                self.push_restart_at = now + min(30.0, 3.0 * self.push_restarts)
        elif not self.no_push and self.push_restart_at and now >= self.push_restart_at:
            try:
                self.start_push()
            except Exception as exc:  # noqa: BLE001
                self.push_error = f"推送 worker 启动失败：{exc}"
                self.push_restart_at = now + 5.0

    def _terminate(self, proc: subprocess.Popen[bytes] | None, name: str) -> None:
        if proc is None:
            return
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            return
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if proc.poll() is not None:
                return
            time.sleep(0.1)
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        self.log(f"killed {name} after timeout")

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self.shutting_down = True
        self._media_progress_stop.set()
        self.log("shutting down")
        self._write_state(force=True)
        self._terminate(self.embed_proc, "embed")
        self._terminate(self.searchvec_proc, "searchvec")
        self._terminate(self.search_proc, "search")
        self._terminate(self.push_proc, "push")
        self._terminate(self.media_proc, "media")
        self._terminate(self.watch_proc, "watch")
        self._terminate(self.web_proc, "web")
        try:
            (self._fast_dir() / "daemon.pid").unlink()
        except OSError:
            pass
        for fh in (self.web_log_fh, self.watch_log_fh, self.embed_log_fh, self.push_log_fh,
                   self.media_log_fh, self.search_log_fh, self.searchvec_log_fh):
            try:
                if fh is not None:
                    fh.close()
            except OSError:
                pass
        self.ready = False
        self._write_state(force=True)

    def run(self) -> int:
        def on_signal(signum: int, _frame: Any) -> None:
            self.log(f"signal {signum}")
            self.shutting_down = True

        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        self.log(
            "supervisor start pid=%d home=%s setup_error=%s"
            % (os.getpid(), self.home, self.setup.get("error"))
        )
        self._write_state(force=True)

        # Start watcher asynchronously; web startup blocks briefly in warmup.
        self.start_watch()
        try:
            self.start_search()
        except Exception as exc:  # noqa: BLE001
            self.search_error = f"搜索索引服务启动失败：{exc}"
            self.search_restart_at = time.time() + 10.0
        try:
            self.start_search_service()
            # Bind is fast (<1s); waiting here ensures the web process proxies its
            # warmup/query to the shared service instead of loading a 1 GB model.
            self.wait_search_service_ready(timeout=8.0)
        except Exception as exc:  # noqa: BLE001
            self.searchvec_error = f"共享搜索服务启动失败：{exc}"
            self.searchvec_restart_at = time.time() + 10.0
        self.start_web()
        self.wait_web_ready()
        if not self.no_media:
            try:
                self.start_media()
            except Exception as exc:  # noqa: BLE001
                self.media_error = f"媒体解码任务启动失败：{exc}"
                self.media_next_at = time.time() + 10.0
        if not self.no_push:
            try:
                self.start_push()
            except Exception as exc:  # noqa: BLE001
                self.push_error = f"推送 worker 启动失败：{exc}"
                self.push_restart_at = time.time() + 5.0
        self._write_state(force=True)
        if not self.no_media:
            self._start_media_progress_refresher()

        last_parent_check = 0.0
        while not self.shutting_down:
            now = time.time()
            if self.parent_pid and now - last_parent_check > 2.0:
                last_parent_check = now
                if not pid_alive(self.parent_pid):
                    self.log("parent process is gone")
                    break
            self.monitor()
            self._write_state()
            time.sleep(0.4)
        self.shutdown()
        return 0


def main() -> int:
    sup = Supervisor()
    try:
        return sup.run()
    except Exception as exc:
        sup.log(f"fatal: {exc!r}")
        try:
            sup.shutdown()
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
