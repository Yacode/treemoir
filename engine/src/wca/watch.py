"""t8 realtime watcher: keep assets.db within seconds of WeChat.

WeChat 4.x keeps its live DBs encrypted (SQLCipher) and locked, so the only safe
ingest path is the wechat-mcp pipeline: it snapshots WeChat files into its own
plain/ mirror and decrypts that copy. This watcher therefore:

  1. polls message_*.db.sqlite(+wal) size/mtime (2 s) instead of fs events,
     because watchdog is not installed and a stat of 10 files is ~0.1 ms;
  2. after a 3 s quiet period, refreshes the mirror via scripts/wechat_refresh.sh,
     which calls wechat-mcp buildIndex() -- the exact code behind wechat_sync;
  3. runs the wca incremental sync (messages + FTS) and a light attachment pass
     for recent months (new msg/file rows, text extraction, thumbs optional);
  4. enqueues new messages / extracted files into embed_pending so the vector
     index (t4 `wca embed`) picks them up incrementally, without blocking;
  5. serialises itself with data/watch.lock and retries SQLITE_BUSY with backoff,
     so a manual `wca sync` or a running embed never wedges the loop.

Nothing here writes WeChat or wechat-mcp storage: the mirror refresh is a
read-only snapshot taken by wechat-mcp own code.
"""
from __future__ import annotations

import fcntl
import json
import logging
import logging.handlers
import os
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .db import connect, init_db
from .files import FilesOptions, FilesSync
from .sync import Sync, SyncOptions
from .wechat_version import detect_wechat_version

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REFRESH = PROJECT_ROOT / "scripts" / "wechat_refresh.sh"

log = logging.getLogger("wca.watch")


def now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else now()).strftime("%Y-%m-%d %H:%M:%S")


def _configured_wechat_app(cfg: Config) -> str | None:
    section = cfg.raw.get("wechat") if isinstance(cfg.raw, dict) else None
    if isinstance(section, dict):
        value = section.get("app_path")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def live_db_dir(paths) -> Path:
    """Directory WeChat itself writes message shards to (encrypted, live).

    We only stat() these files. The mirror (paths.message_db_dir) is a *copy*
    that only changes when we refresh it, so watching it would never see a new
    incoming message; the live dir is the only honest change signal.
    """
    live = paths.wechat_root / "db_storage" / "message"
    return live if live.is_dir() else paths.message_db_dir


def live_fingerprint(paths) -> dict[str, tuple[int, int, int, int]]:
    """(size, mtime_ns, wal_size, wal_mtime_ns) per live message shard.

    The live WeChat files are only ever stat()ed; they are opened read-only by
    wechat-mcp own snapshot code, never by us.
    """
    out: dict[str, tuple[int, int, int, int]] = {}
    root = live_db_dir(paths)
    if not root.is_dir():
        return out
    for p in sorted(root.glob("message_*.db")):
        try:
            st = p.stat()
        except OSError:
            continue
        wal = p.with_name(p.name + "-wal")
        try:
            wst = wal.stat()
            wsize, wmtime = int(wst.st_size), int(wst.st_mtime_ns)
        except OSError:
            wsize, wmtime = 0, 0
        out[p.name] = (int(st.st_size), int(st.st_mtime_ns), wsize, wmtime)
    return out


@dataclass
class WatchOptions:
    db: str | None = None
    interval: float = 2.0
    debounce: float = 3.0
    files_every: float = 90.0
    since_days: int = 45
    sources: tuple[str, ...] = ("files", "images", "videos", "voice")
    extract: bool = True
    extract_limit: int | None = 100
    thumbs: bool = False
    # V2 image decode + OCR for recently received images (bounded per cycle)
    decode: bool = True
    decode_limit: int = 20
    ocr: bool = True
    ocr_limit: int = 2
    refresh: bool = True
    refresh_cmd: str | None = None
    refresh_days: int = 90
    refresh_timeout: float = 300.0
    once: bool = False
    max_cycles: int | None = None
    max_seconds: float | None = None
    quiet: bool = False
    # Total sync attempts including the first: 1 try + 3 retries with 1/2/4 s
    # backoff. Each retry is logged; exhaustion marks the cycle failed.
    retries: int = 4
    progress_secs: float = 30.0


class WatchLock:
    """One watcher per assets.db. flock is advisory but survives crashes."""

    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            self.fh = None
            return False
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write(json.dumps({"pid": os.getpid(), "started_at": int(now())}))
        self.fh.flush()
        return True

    def release(self) -> None:
        if self.fh is not None:
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None


class Watch:
    def __init__(self, cfg: Config, opts: WatchOptions | None = None,
                 echo: Callable[[str], None] = print):
        self.cfg = cfg
        self.opts = opts or WatchOptions()
        self.echo = echo
        self.paths = cfg.paths
        self.work_dir = self.paths.work_dir
        self.db_path = Path(opts.db) if opts and opts.db else self.paths.assets_db
        self.state_path = self.work_dir / "watch_state.json"
        self.lock = WatchLock(self.work_dir / "watch.lock")
        self.log_dir = self.work_dir / "logs"
        self.state: dict[str, Any] = {
            "pid": os.getpid(),
            "started_at": int(now()),
            "cycles": 0,
            "errors": 0,
            "consecutive_errors": 0,
            "last_cycle_at": None,
            "last_change_at": None,
            "last_sync_seconds": None,
            "last_sync_written": None,
            "last_refresh_seconds": None,
            "last_files_seconds": None,
            "last_files_upserted": None,
            "latest_message_ts": None,
            "latest_message_at": None,
            "index_lag_seconds": None,
            "last_error": None,
            "fingerprint_shards": 0,
        }
        self._last_state_write = 0.0
        self._files_thread: threading.Thread | None = None

    # ---------------------------------------------------------------- setup
    def _setup_logging(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            self.log_dir / "watch.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        if not log.handlers:
            log.addHandler(handler)
            log.setLevel(logging.INFO)
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        if not self.opts.quiet:
            log.addHandler(stream)
        log.propagate = False

    def _say(self, msg: str) -> None:
        log.info(msg)
        if not self.opts.quiet:
            self.echo(msg)

    def _write_pid(self) -> None:
        """data/watch.pid: cheap pid/uptime source for `--status` and launchd."""
        path = self.work_dir / "watch.pid"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".pid.tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "started_at": int(now()),
                                   "db": str(self.db_path)}), encoding="utf-8")
        tmp.replace(path)

    def _remove_pid(self) -> None:
        path = self.work_dir / "watch.pid"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("pid") == os.getpid():
            try:
                path.unlink()
            except OSError:
                pass

    def _write_state(self, force: bool = False) -> None:
        if not force and now() - self._last_state_write < 5:
            return
        self._last_state_write = now()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")
        tmp.replace(self.state_path)

    # ---------------------------------------------------------------- run
    def run(self) -> dict[str, Any]:
        self._setup_logging()
        if not self.lock.acquire():
            self.state["last_error"] = "another wca watch holds " + str(self.lock.path)
            self._write_state(force=True)
            self._say("[watch] another watcher is already running; exiting")
            return {"ok": False, "reason": "locked", "state": self.state}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)
        self._write_pid()
        self._write_state(force=True)  # so --status is correct before cycle 1 ends
        self._say(f"[watch] start pid={os.getpid()} db={self.db_path}")
        started = now()
        prev_fp = live_fingerprint(self.paths)
        self.state["fingerprint_shards"] = len(prev_fp)
        pending_since: float | None = None
        pending_fp = prev_fp
        next_files = now() + (0 if self.opts.once else self.opts.files_every)
        try:
            # A cold start must catch up once, otherwise rows written while the
            # watcher was down wait for the next incoming message.
            self._cycle_messages("startup")
            while True:
                time.sleep(max(0.2, self.opts.interval))
                fp = live_fingerprint(self.paths)
                if fp != pending_fp:
                    pending_fp = fp
                    pending_since = now()
                elif pending_since is not None and now() - pending_since >= self.opts.debounce:
                    pending_since = None
                    prev_fp = pending_fp
                    self.state["last_change_at"] = int(now())
                    self._cycle_messages("change")
                if now() >= next_files and not self.opts.once:
                    next_files = now() + self.opts.files_every
                    self._spawn_files_cycle()
                self._write_state()
                if self.opts.once:
                    break
                if self.opts.max_cycles and self.state["cycles"] >= self.opts.max_cycles:
                    break
                if self.opts.max_seconds and now() - started >= self.opts.max_seconds:
                    break
        except KeyboardInterrupt:
            self._say("[watch] interrupted")
        finally:
            if not self.opts.once:
                # A final attachment pass + state flush so the last message and its
                # file land together even if the watcher stops right after.
                try:
                    self._cycle_files()
                except Exception as exc:  # noqa: BLE001
                    log.warning("final files cycle failed: %s", exc)
            self.state["stopped_at"] = int(now())
            self._write_state(force=True)
            self._remove_pid()
            self.lock.release()
        self._say(f"[watch] stop cycles={self.state['cycles']} errors={self.state['errors']}")
        return {"ok": True, "state": self.state}

    # ------------------------------------------------------------- refresh
    def _refresh_mirror(self) -> dict[str, Any]:
        if not self.opts.refresh:
            return {"skipped": True}
        # Re-read WeChat's version before every refresh so an app upgrade while
        # the watcher is running blocks decryption instead of silently trying.
        version = detect_wechat_version(configured_app_path=_configured_wechat_app(self.cfg))
        self.state["wechat_version"] = {
            k: version.get(k)
            for k in ("version", "build", "status", "supported", "code", "checkedAt", "guidance", "changeWarning")
        }
        if not version.get("supported"):
            self.state["version_blocked"] = True
            self.state["last_error"] = version.get("guidance") or version.get("message")
            self._say("[watch] refresh blocked: WeChat %s (%s) [%s]"
                      % (version.get("version"), version.get("build"), version.get("status")))
            return {
                "ok": False,
                "skipped": True,
                "versionBlocked": True,
                "error": version.get("code") or "WECHAT_VERSION_BLOCKED",
                "message": version.get("guidance") or version.get("message"),
            }
        self.state["version_blocked"] = False
        cmd = self.opts.refresh_cmd or os.environ.get("WCA_REFRESH_CMD") or str(DEFAULT_REFRESH)
        env = dict(os.environ)
        env["WECHAT_REFRESH_DAYS"] = str(self.opts.refresh_days)
        t0 = now()
        try:
            if os.path.isfile(cmd) and os.access(cmd, os.X_OK):
                proc = subprocess.run([cmd], capture_output=True, text=True,
                                      timeout=self.opts.refresh_timeout, env=env)
            else:
                proc = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                                      timeout=self.opts.refresh_timeout, env=env)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "refresh timeout", "seconds": round(now() - t0, 1)}
        seconds = round(now() - t0, 1)
        payload: dict[str, Any] = {"ok": proc.returncode == 0, "seconds": seconds}
        tail = (proc.stdout or "").strip().splitlines()
        if tail:
            try:
                parsed = json.loads(tail[-1])
                if isinstance(parsed, dict):
                    payload.update(parsed)
            except ValueError:
                payload["stdout"] = tail[-1][:300]
        if proc.returncode != 0:
            payload["error"] = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or "refresh failed"
        self.state["last_refresh_seconds"] = seconds
        return payload

    # ---------------------------------------------------------------- sync
    def _sync_with_retry(self) -> dict[str, Any]:
        last: Exception | None = None
        written = 0
        seconds = 0.0
        keys_acc: list[tuple[str, int, int]] = []
        max_ts = 0
        for attempt in range(1, self.opts.retries + 1):
            try:
                stats = Sync(self.cfg, SyncOptions(quiet=True, fts=True, checkpoint=False,
                                                  count_rows=False, collect_counts=False,
                                                  busy_timeout_ms=5000,
                                                  progress_secs=self.opts.progress_secs),
                             echo=lambda _m: None, db_path=self.db_path).run()
                # A retried attempt starts from the cursor the failed attempt left
                # behind, so its own counters miss the rows that attempt already
                # committed; sum them to report what the whole cycle ingested.
                written += int(stats.get("messages_written") or 0)
                seconds += float(stats.get("seconds") or 0)
                keys_acc.extend(stats.get("written_keys") or [])
                max_ts = max(max_ts, int(stats.get("written_max_create_time") or 0))
                stats = dict(stats, messages_written=written,
                             seconds=round(seconds + 0.0, 1),
                             written_keys=keys_acc,
                             written_max_create_time=max_ts)
                self._record_watch_state(stats)
                return stats
            except sqlite3.OperationalError as exc:
                last = exc
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt >= self.opts.retries:
                    log.error("sync failed after %s attempts (last: %s); marking this cycle failed",
                              attempt, exc)
                    break
                wait = 2 ** (attempt - 1)  # 1, 2, 4 s
                log.warning("sync locked (attempt %s/%s), retry in %ss: %s",
                            attempt, self.opts.retries, wait, exc)
                time.sleep(wait)
        raise last if last else RuntimeError("sync failed")

    def _record_watch_state(self, stats: dict[str, Any]) -> None:
        self.state["last_sync_seconds"] = stats.get("seconds")
        self.state["last_sync_written"] = stats.get("messages_written")
        self.state["last_sync_at"] = int(now())

    # ------------------------------------------------------------- cycles
    def _cycle_messages(self, reason: str) -> dict[str, Any] | None:
        t0 = now()
        self.state["cycles"] += 1
        self.state["last_cycle_at"] = int(t0)
        db = None
        try:
            refresh = self._refresh_mirror()
            stats = self._sync_with_retry()
            written_keys = list(stats.get("written_keys") or [])
            after = connect(self.db_path)
            try:
                latest = after.execute("SELECT max(create_time) FROM messages").fetchone()[0]
                # Pending is driven by the primary keys Sync actually wrote, not by
                # create_time > previous max: late/out-of-order rows are caught too.
                self._enqueue(after, "message",
                              [f"{c}:{int(s)}:{int(l)}" for c, s, l in written_keys], "watch")
                after.commit()
            finally:
                after.close()
            if latest:
                self.state["latest_message_ts"] = int(latest)
                self.state["latest_message_at"] = latest
                # "lag" is the age of the newest indexed message, so it keeps
                # growing while the account is idle. The real pipeline latency
                # is measured below from the rows this cycle actually ingested.
                self.state["index_lag_seconds"] = int(max(0, now() - int(latest)))
                self.state["newest_message_age_seconds"] = self.state["index_lag_seconds"]
            if written_keys:
                latest_new = int(stats.get("written_max_create_time") or 0)
                if not latest_new:
                    latest_new = int(now())
                latency = int(max(0, now() - latest_new))
                self.state["last_new_latency_seconds"] = latency
                self.state["last_new_at"] = int(now())
                recent = list(self.state.get("recent_latencies") or [])
                recent.append(latency)
                self.state["recent_latencies"] = recent[-50:]
                ordered = sorted(self.state["recent_latencies"])
                self.state["latency_p50_seconds"] = ordered[len(ordered) // 2]
                self.state["latency_p90_seconds"] = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
                self.state["latency_max_seconds"] = ordered[-1]
            if not refresh.get("versionBlocked"):
                self.state["consecutive_errors"] = 0
                self.state["last_error"] = None
            self.state["last_success_at"] = int(now())
            self.state["last_cycle_seconds"] = round(now() - t0, 1)
            hist = list(self.state.get("cycle_history") or [])
            hist.append({"at": int(t0), "reason": reason,
                         "refresh": refresh.get("seconds"),
                         "sync": stats.get("seconds"),
                         "new": len(written_keys),
                         "lag": self.state.get("index_lag_seconds"),
                         "cycle": self.state["last_cycle_seconds"]})
            self.state["cycle_history"] = hist[-60:]
            refresh_txt = (f"{refresh.get('seconds')}s" if refresh.get("seconds") is not None
                           else "skipped")
            self._say(f"[watch] {reason}: refresh={refresh_txt} "
                      f"sync={stats.get('seconds')}s written={stats.get('messages_written')} "
                      f"new={len(written_keys)} lag={self.state['index_lag_seconds']}s "
                      f"cycle={round(now() - t0, 1)}s")
            return {"reason": reason, "refresh": refresh, "sync": stats, "new": len(written_keys)}
        except Exception as exc:  # noqa: BLE001 - a broken cycle must not kill the loop
            self.state["errors"] += 1
            self.state["consecutive_errors"] += 1
            self.state["last_error"] = f"{type(exc).__name__}: {exc}"
            self._say(f"[watch] {reason}: cycle failed: {type(exc).__name__}: {exc}")
            if self.state["consecutive_errors"] >= 5:
                time.sleep(min(60, 5 * self.state["consecutive_errors"]))
            return None
        finally:
            if db is not None:
                db.close()
            self._write_state(force=True)

    def _spawn_files_cycle(self) -> None:
        # Attachment indexing can take ~30-60 s under a busy embed; run it off the
        # message loop so a new message never waits behind a media scan.
        if self._files_thread is not None and self._files_thread.is_alive():
            log.info("files cycle still running; skipping this tick")
            return
        self._files_thread = threading.Thread(target=self._cycle_files, name="wca-files", daemon=True)
        self._files_thread.start()

    def _cycle_files(self) -> dict[str, Any] | None:
        if not self.opts.sources:
            return None
        t0 = now()
        try:
            db = connect(self.db_path)
            before_extract = db.execute("SELECT coalesce(max(extracted_at),0) FROM file_texts").fetchone()[0]
            db.close()
            cutoff = int(time.time()) - max(1, int(self.opts.since_days)) * 86400
            opts = FilesOptions(
                sources=tuple(self.opts.sources),
                db=str(self.db_path),
                no_extract=not self.opts.extract,
                extract_limit=self.opts.extract_limit,
                thumbs=bool(self.opts.thumbs or self.opts.decode),
                thumb_limit=40 if self.opts.decode else None,
                decode_v2=bool(self.opts.decode),
                decode_limit=self.opts.decode_limit,
                decode_since=cutoff if self.opts.decode else None,
                ocr=bool(self.opts.ocr),
                ocr_limit=self.opts.ocr_limit,
                ocr_since=cutoff if self.opts.ocr else None,
                probe_video=False,
                quiet=True,
                progress_secs=0,
                since_days=self.opts.since_days,
                light=True,
            )
            stats = None
            for attempt in range(2):
                try:
                    stats = FilesSync(self.cfg, opts, echo=lambda _m: None, db_path=self.db_path).run()
                    break
                except InterruptedError:
                    if attempt == 1:
                        raise
                    time.sleep(0.15)
            assert stats is not None
            db = connect(self.db_path)
            try:
                rows = db.execute(
                    "SELECT attachment_id FROM file_texts WHERE extracted_at > ? LIMIT 2000",
                    (before_extract,)).fetchall()
                self._enqueue(db, "file", [str(r[0]) for r in rows], "watch-extract")
                db.commit()
            finally:
                db.close()
            self.state["last_files_seconds"] = round(now() - t0, 1)
            self.state["last_files_upserted"] = stats.get("upserted")
            self.state["last_error"] = None
            self._say(f"[watch] files: {round(now() - t0, 1)}s upserted={stats.get('upserted')} "
                      f"unchanged={stats.get('unchanged')} extracted={stats.get('extracted')}")
            return stats
        except Exception as exc:  # noqa: BLE001
            self.state["errors"] += 1
            self.state["last_error"] = f"files: {type(exc).__name__}: {exc}"
            self._say(f"[watch] files cycle failed: {type(exc).__name__}: {exc}")
            return None

    @staticmethod
    def _enqueue(conn: sqlite3.Connection, kind: str, owners: list[str], reason: str) -> int:
        if not owners:
            return 0
        conn.execute(
            "CREATE TABLE IF NOT EXISTS embed_pending (owner_kind TEXT NOT NULL, "
            "owner_id TEXT NOT NULL, reason TEXT, enqueued_at INTEGER NOT NULL "
            "DEFAULT (strftime('%s','now')), PRIMARY KEY (owner_kind, owner_id))")
        conn.executemany(
            "INSERT INTO embed_pending(owner_kind, owner_id, reason) VALUES(?,?,?) "
            "ON CONFLICT(owner_kind, owner_id) DO UPDATE SET reason=excluded.reason",
            [(kind, o, reason) for o in owners])
        return len(owners)


def watch_status(cfg: Config, db_path: str | Path | None = None) -> dict[str, Any]:
    """Read data/watch_state.json plus live lag straight from assets.db."""
    paths = cfg.paths
    state_path = paths.work_dir / "watch_state.json"
    out: dict[str, Any] = {"state_file": str(state_path), "running": False}
    try:
        out.update(json.loads(state_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        out["state"] = None
    lock_path = paths.work_dir / "watch.lock"
    try:
        fh = open(lock_path, "r+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            out["running"] = False
        except OSError:
            out["running"] = True
        fh.close()
    except OSError:
        pass
    # Prefer the live pid: the state file may still describe the previous
    # process until the current worker finishes its first cycle.
    try:
        live_pid = json.loads((paths.work_dir / "watch.pid").read_text(encoding="utf-8"))
        pid = int(live_pid.get("pid") or 0)
        os.kill(pid, 0)
        out["pid"] = pid
        out["started_at"] = live_pid.get("started_at") or out.get("started_at")
        out["running"] = True
    except (OSError, ValueError, TypeError):
        pass
    db = Path(db_path) if db_path else paths.assets_db
    if db.exists():
        conn = connect(db)
        try:
            row = conn.execute("SELECT max(create_time), count(*) FROM messages").fetchone()
            out["latest_message_ts"] = row[0]
            out["latest_message_at"] = datetime.fromtimestamp(row[0]).strftime("%Y-%m-%d %H:%M:%S") if row[0] else None
            out["messages_total"] = row[1]
            out["live_lag_seconds"] = int(max(0, now() - row[0])) if row[0] else None
            try:
                out["embed_pending"] = conn.execute("SELECT count(*) FROM embed_pending").fetchone()[0]
            except sqlite3.OperationalError:
                out["embed_pending"] = None
        finally:
            conn.close()
    started = out.get("started_at")
    if out.get("running") and started:
        out["uptime_seconds"] = int(max(0, now() - started))
    else:
        out["uptime_seconds"] = 0
    try:
        out["state_age_seconds"] = int(max(0, now() - state_path.stat().st_mtime))
    except OSError:
        out["state_age_seconds"] = None
    out["log_path"] = str(paths.work_dir / "logs" / "watch.log")
    out["state"] = str(state_path)
    out["generated_at"] = datetime.fromtimestamp(now()).strftime("%Y-%m-%d %H:%M:%S")
    return out


def _human_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "n/a"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d{(seconds % 86400) // 3600:02d}h"


def format_status(payload: dict[str, Any]) -> str:
    """One-screen summary for `wca watch --status` (no JSON)."""
    running = payload.get("running")
    pid = payload.get("pid")
    if running:
        head = f"wca watch: running (pid {pid}, up {_human_duration(payload.get('uptime_seconds'))})"
    else:
        stopped = payload.get("stopped_at")
        when = datetime.fromtimestamp(stopped).strftime("%Y-%m-%d %H:%M:%S") if stopped else "unknown"
        age = payload.get("state_age_seconds")
        head = (f"wca watch: STOPPED (last exit {when}, state written {_human_duration(age)} ago)"
                f"\n  hint: scripts/install_watch.sh install   # launchd keeps it alive")
    lines = [head]
    cycle_bits = []
    for name, key in (("refresh", "last_refresh_seconds"), ("sync", "last_sync_seconds"),
                      ("files", "last_files_seconds")):
        if payload.get(key) is not None:
            cycle_bits.append(f"{name} {payload[key]}s")
    last = payload.get("last_cycle_at") or payload.get("last_sync_at")
    cycle_ts = datetime.fromtimestamp(last).strftime("%H:%M:%S") if last else "never"
    lines.append(f"  cycles: {payload.get('cycles')}   errors: {payload.get('errors')}"
                 f" (consecutive {payload.get('consecutive_errors')})")
    lines.append(f"  last cycle: {cycle_ts} {_human_duration(payload.get('last_cycle_seconds'))}"
                 + (" (" + ", ".join(cycle_bits) + ")" if cycle_bits else ""))
    lines.append(f"  written last sync: {payload.get('last_sync_written')}"
                 f"   messages: {payload.get('messages_total')}")
    lines.append(f"  newest message: {payload.get('latest_message_at')}"
                 f"   lag: {_human_duration(payload.get('index_lag_seconds'))}"
                 f"   live lag: {_human_duration(payload.get('live_lag_seconds'))}")
    if payload.get("recent_latencies"):
        lines.append(f"  latency: p50 {_human_duration(payload.get('latency_p50_seconds'))}"
                     f" / p90 {_human_duration(payload.get('latency_p90_seconds'))}"
                     f" / max {_human_duration(payload.get('latency_max_seconds'))}"
                     f" (n={len(payload['recent_latencies'])})")
    last_ok = payload.get("last_success_at")
    lines.append(f"  last success: {datetime.fromtimestamp(last_ok).strftime('%Y-%m-%d %H:%M:%S') if last_ok else 'never'}"
                 + (f" ({_human_duration(payload.get('state_age_seconds'))} ago)" if last_ok else ""))
    lines.append(f"  embed pending: {payload.get('embed_pending')}"
                 f"   db: {payload.get('db') or payload.get('state_file', '')}")
    if payload.get("last_error"):
        lines.append(f"  last error: {payload['last_error']}")
    lines.append(f"  log: {payload.get('log_path')}")
    return "\n".join(lines)

