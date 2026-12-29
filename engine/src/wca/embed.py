"""Local vectorization pipeline: chunk -> ONNX embedding -> FAISS index.

Design (see docs/EMBED.md):
  * text  = message content (会话 + 发送者 + 时间 + 正文) or extracted file text
  * chunk = 1 chunk for short texts, sentence-bounded 400..600 char windows with
            80 char overlap for long ones; every chunk keeps its owner id
  * store = data/vectors/<model_slug>/{vectors.f32, ids.i64, meta.json, index.faiss}
            append-only raw vectors (crash safe) + a FAISS index rebuilt from them
  * state = assets.db: chunks / embed_state / embed_pending (owner -> vector map)
  * runs  = L1 (recent --months window, newest first) + incremental tail
            + L2 backfill (month by month, newest -> oldest) + pending queue

Everything is resumable: every page is (raw vectors fsync) -> (chunks + cursor in
one SQLite transaction), so a killed run loses at most one page and never leaves
a chunk row without a vector.
"""
from __future__ import annotations

import json
import os
import re
import html as html_mod
from collections import OrderedDict
import sqlite3
import sys
import time
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

DAY = 86_400
MONTH_DAYS = 30.44
CHUNK_TARGET = 500
CHUNK_OVERLAP = 80
CHUNK_MAX = 600
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

EMBED_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id     INTEGER PRIMARY KEY,
    owner_kind   TEXT NOT NULL CHECK (owner_kind IN ('message','window','file')),
    owner_id     TEXT NOT NULL,
    seq          INTEGER NOT NULL DEFAULT 0,
    chat_id      TEXT,
    create_time  INTEGER,
    text         TEXT NOT NULL,
    text_len     INTEGER NOT NULL DEFAULT 0,
    model        TEXT NOT NULL,
    dim          INTEGER NOT NULL,
    created_at   INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    UNIQUE (owner_kind, owner_id, seq, model)
);
CREATE INDEX IF NOT EXISTS chunks_owner_idx ON chunks(owner_kind, owner_id);
CREATE INDEX IF NOT EXISTS chunks_time_idx  ON chunks(create_time);
CREATE INDEX IF NOT EXISTS chunks_model_idx ON chunks(model);

CREATE TABLE IF NOT EXISTS embed_state (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

-- which messages a window chunk covers (quotes the original rows on a hit)
CREATE TABLE IF NOT EXISTS chunk_members (
    chunk_id    INTEGER NOT NULL,
    chat_id     TEXT NOT NULL,
    db_shard    INTEGER NOT NULL,
    local_id    INTEGER NOT NULL,
    seq         INTEGER NOT NULL DEFAULT 0,
    create_time INTEGER,
    PRIMARY KEY (chunk_id, chat_id, db_shard, local_id)
);
CREATE INDEX IF NOT EXISTS chunk_members_msg_idx   ON chunk_members(chat_id, db_shard, local_id);
CREATE INDEX IF NOT EXISTS chunk_members_chunk_idx ON chunk_members(chunk_id);

-- other components (wca watch, attachment extractor) can ask for a re-embed here
CREATE TABLE IF NOT EXISTS embed_pending (
    owner_kind  TEXT NOT NULL,
    owner_id    TEXT NOT NULL,
    reason      TEXT,
    enqueued_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    PRIMARY KEY (owner_kind, owner_id)
);
"""

# pure placeholders carry no semantics; system traffic is noise
_PLACEHOLDERS = {
    "[图片]", "[语音]", "[视频]", "[表情]", "[动画表情]", "[文件]", "[位置]", "[链接]",
    "[小程序]", "[红包]", "[微信红包]", "微信红包", "[转账]", "[聊天记录]", "[音乐]",
    "[视频号]", "[公众号]", "[接龙]", "[卡券]", "[发票]", "[直播]", "[群公告]", "[拍一拍]",
}
_NOISE_PREFIXES = ("当前版本不支持展示", "该消息类型", "你撤回了一条消息", "对方撤回了一条消息",
                   "撤回了一条消息", "以下是新消息")
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
_DES_RE = re.compile(r"<des>(.*?)</des>", re.S)
_URL_RE = re.compile(r"<url>(.*?)</url>", re.S)
_SENT_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]?", re.S)


# ---------------------------------------------------------------- text helpers
def _clean(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[ \t\u00a0]+", " ", s).strip()


def link_title_des(raw_xml: str | None) -> tuple[str, str, str]:
    """Return (title, summary, url) from an appmsg link XML blob."""
    xml = raw_xml or ""
    title = _clean(_TITLE_RE.search(xml).group(1)) if _TITLE_RE.search(xml) else ""
    desc = _clean(_DES_RE.search(xml).group(1)) if _DES_RE.search(xml) else ""
    url = _clean(_URL_RE.search(xml).group(1)) if _URL_RE.search(xml) else ""
    # WeChat escapes quotes/ampersands inside <title>/<des>; titles read badly raw
    return (html_mod.unescape(html_mod.unescape(title)),
            html_mod.unescape(html_mod.unescape(desc)),
            html_mod.unescape(url))


def strip_link_prefix(content: str) -> str:
    body = content.strip()
    for prefix in ("[链接]", "[分享]", "[卡片消息]"):
        if body.startswith(prefix):
            body = body[len(prefix):].strip()
    return body


def build_message_text(chat_name: str | None, sender: str | None, ts: int | None,
                       body: str, *, appmsg_type: int | None = None,
                       link_xml: str | None = None) -> str:
    """会话 + 发送者 + 时间 + 正文, with link messages reduced to title + summary."""
    body = _clean(body)
    if appmsg_type == 5:
        title, desc, url = link_title_des(link_xml)
        fallback = strip_link_prefix(body)
        if title:
            body = f"链接《{title}》"
            if desc:
                body += f"：{desc}"
        elif fallback:
            body = f"链接：{fallback}"
        elif url:
            body = f"链接：{url}"
    parts = [f"会话：{_clean(chat_name) or '未知会话'}"]
    who = _clean(sender)
    if who:
        parts.append(f"发送者：{who}")
    if ts:
        parts.append("时间：" + datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M"))
    parts.append(f"内容：{body}" if body else "内容：")
    return "；".join(parts)


def is_noise(content: str | None, base_type: int | None, appmsg_type: int | None) -> bool:
    """Skip pure placeholders and system chatter (they only pollute the index)."""
    body = _clean(content)
    if base_type == 10000:                      # 系统消息
        return True
    if not body:
        return True
    if body in _PLACEHOLDERS:
        return True
    if any(body.startswith(p) for p in _NOISE_PREFIXES):
        return True
    if appmsg_type == 5 and len(body) <= 2:
        return True
    return False


def chunk_text(text: str, target: int = CHUNK_TARGET, overlap: int = CHUNK_OVERLAP,
               hard_max: int = CHUNK_MAX) -> list[str]:
    """Sentence-bounded windows of ~target chars (max hard_max) with char overlap."""
    text = re.sub(r"\s+", " ", _clean(text))
    if not text:
        return []
    if len(text) <= hard_max:
        return [text]
    sents: list[str] = []
    for match in _SENT_RE.finditer(text):
        s = match.group(0)
        while len(s) > hard_max:                # pathological single sentence
            sents.append(s[:hard_max])
            s = s[hard_max:]
        if s.strip():
            sents.append(s)
    chunks: list[str] = []
    cur = ""
    for s in sents:
        if not cur:
            cur = s
        elif len(cur) + len(s) <= target:
            cur += s
        else:
            chunks.append(cur)
            tail = cur[-overlap:] if overlap else ""
            cur = tail + s if len(tail) + len(s) <= hard_max else s
    if cur:
        chunks.append(cur)
    return [c.strip() for c in chunks if c.strip()]


def message_owner_id(chat_id: str, db_shard: int, local_id: int) -> str:
    return f"{chat_id}:{db_shard}:{local_id}"


_COV_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _live_coverage_counts(conn: sqlite3.Connection, model: str) -> dict[str, Any]:
    """Single source of truth for coverage numbers, always computed live from DB."""
    total = int(conn.execute("SELECT count(*) FROM messages").fetchone()[0])
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    chunks = msg_chunks = members = covered = 0
    if "chunks" in tables:
        chunks = int(conn.execute("SELECT count(*) FROM chunks WHERE model=?", (model,)).fetchone()[0])
        msg_chunks = int(conn.execute(
            "SELECT count(DISTINCT owner_id) FROM chunks WHERE model=? AND owner_kind='message'",
            (model,)).fetchone()[0])
        covered = msg_chunks
    if "chunk_members" in tables:
        try:
            members = int(conn.execute(
                "SELECT count(DISTINCT chat_id || ':' || db_shard || ':' || local_id)"
                " FROM chunk_members").fetchone()[0])
            if "chunks" in tables:
                covered = int(conn.execute(
                    "SELECT count(*) FROM ("
                    "  SELECT chat_id || ':' || db_shard || ':' || local_id AS k FROM chunk_members"
                    "  UNION"
                    "  SELECT owner_id FROM chunks WHERE model=? AND owner_kind='message')",
                    (model,)).fetchone()[0])
            else:
                covered = members
        except sqlite3.Error:
            pass
    pending = 0
    try:
        pending = int(conn.execute("SELECT count(*) FROM embed_pending").fetchone()[0])
    except sqlite3.Error:
        pass
    return {
        "messages_total": total,
        "covered_messages": covered,
        "coverage_pct": round(100 * covered / total, 2) if total else 0.0,
        "chunks": chunks,
        "window_members_distinct": members,
        "message_chunks_distinct": msg_chunks,
        "pending": pending,
    }


def coverage_stats(conn: sqlite3.Connection, model: str, *, ttl: float = 45.0) -> dict[str, Any]:
    """One definition of "how many messages can be searched semantically".

    A message is covered when it is a row in chunk_members (window chunk) OR its
    (chat_id, db_shard, local_id) key is the owner_id of a message-level chunk
    (long messages, link cards, backfilled older months). Counting chunks instead
    would under-report by 3-6x because one window chunk covers up to 10 messages;
    counting owner_id without db_shard would silently collapse the cross-shard
    local_id collisions documented in docs/SPEC.md §1.5.
    """
    now = time.time()
    cached = _COV_CACHE.get(str(model or ""))
    if cached and cached[0] > now:
        return dict(cached[1])
    out = _live_coverage_counts(conn, model)
    _COV_CACHE[str(model or "")] = (now + float(ttl), dict(out))
    return out


def refresh_coverage_snapshot(conn: sqlite3.Connection, cfg: Any, model: str) -> dict[str, Any] | None:
    """Recompute live coverage (including messages_total and pending) and persist it.

    Called at the end of sync and embed runs, and periodically while a run is
    active.  Readers (search/web/MCP/menu) stay O(1) but no longer see a stale
    denominator or pending queue.
    """
    try:
        stats = _live_coverage_counts(conn, model)
        try:
            stats["max_chunk_id"] = int(conn.execute(
                "SELECT coalesce(max(chunk_id), 0) FROM chunks").fetchone()[0] or 0)
        except sqlite3.Error:
            stats["max_chunk_id"] = 0
        stats["coverage_source"] = "embedder"
        stats["updated_at"] = datetime.now().isoformat(timespec="seconds")
        save_coverage_snapshot(cfg, model, stats)
        _COV_CACHE.pop(str(model or ""), None)
        return stats
    except (sqlite3.Error, OSError, ValueError):
        return None


def coverage_from_snapshot(conn: sqlite3.Connection, cfg: Any, model: str) -> dict[str, Any] | None:
    """Coverage without counting the 2M-row tables: last snapshot + a cheap delta.

    The snapshot is written by wca embed --status / the end of a run. Anything
    embedded since then is folded in from chunk_id > snapshot.max_chunk_id, so a
    search that runs while a backfill is progressing still shows fresh numbers
    at O(new rows) instead of O(2M rows).
    """
    snap = load_coverage_snapshot(cfg, model)
    if not snap:
        return None
    base_max = int(snap.get("max_chunk_id") or 0)
    try:
        now_max = int(conn.execute("SELECT max(chunk_id) FROM chunks").fetchone()[0] or 0)
    except (sqlite3.Error, TypeError):
        return None
    out = dict(snap)
    out["coverage_source"] = "snapshot"
    out["max_chunk_id"] = now_max
    # No delta on the read path.  While a backfill runs, "everything since the last
    # snapshot" grows without bound: measured 333,932 member rows -> 0.73 s for the
    # count(*) form and 4.24 s for count(DISTINCT ...), i.e. every search paid that
    # to print a coverage percentage.  The writer refreshes the snapshot instead
    # (Embedder.refresh_coverage_snapshot, every 5 min), so this stays O(1).
    total = int(out.get("messages_total") or 0)
    if total:
        out["coverage_pct"] = round(100 * int(out.get("covered_messages") or 0) / total, 2)
    return out


def coverage_snapshot_path(cfg: Any, model: str) -> Path:
    """Where a finished run parks its coverage numbers (readers stay O(1))."""
    return Path(cfg.paths.work_dir) / "vectors" / slugify(model) / "coverage.json"


def save_coverage_snapshot(cfg: Any, model: str, stats: dict[str, Any]) -> Path | None:
    try:
        path = coverage_snapshot_path(cfg, model)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(stats)
        payload["model"] = model
        payload["coverage_as_of"] = int(time.time())
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return path
    except OSError:
        return None


def load_coverage_snapshot(cfg: Any, model: str) -> dict[str, Any] | None:
    try:
        path = coverage_snapshot_path(cfg, model)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "covered_messages" not in data:
            return None
        return data
    except (OSError, ValueError):
        return None


def slugify(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "__", name).strip("_") or "model"


# ------------------------------------------------------------------ vector views
class _FlatSnapshotView:
    """Exact search over a persisted FlatIP snapshot plus appended tail rows.

    A running embedder only appends to vectors.f32/ids.i64; the 850 MB FAISS
    snapshot is rebuilt on its own threshold.  Between rebuilds queries search
    the mmap snapshot for rows [0, base_n) and exact-scan the small tail
    [base_n, n), merging by score.  The tail is read from the raw files on every
    query, so a separate process sees newly embedded vectors immediately.
    """

    def __init__(self, store: "VectorStore", base: Any, base_n: int):
        self.store = store
        self.base = base
        self.base_n = max(0, int(base_n))

    @property
    def ntotal(self) -> int:
        return self.store.count()

    def search(self, qvec: "np.ndarray", k: int):
        q = np.ascontiguousarray(qvec, dtype=np.float32)
        if q.ndim == 1:
            q = q.reshape(1, -1)
        k = max(int(k), 1)
        n = self.store.count()
        scores: list[float] = []
        ids: list[int] = []
        if self.base is not None and self.base_n > 0:
            try:
                bs, bi = self.base.search(q, min(k, self.base_n))
                for sc, cid in zip(bs[0], bi[0]):
                    cid = int(cid)
                    if cid >= 0:
                        scores.append(float(sc))
                        ids.append(cid)
            except Exception:
                pass
        tail = n - self.base_n
        if tail > 0:
            vecs = np.memmap(self.store.vec_path, dtype=np.float32, mode="r",
                             shape=(n, self.store.dim))
            ids_m = np.memmap(self.store.id_path, dtype=np.int64, mode="r", shape=(n,))
            try:
                tv = np.asarray(vecs[self.base_n:n], dtype=np.float32)
                ti = np.asarray(ids_m[self.base_n:n])
            finally:
                del vecs, ids_m
            ts = tv @ q[0]
            take = min(k, tail)
            if take < tail:
                idx = np.argpartition(-ts, take - 1)[:take]
                idx = idx[np.argsort(-ts[idx])]
            else:
                idx = np.argsort(-ts)
            for j in idx:
                scores.append(float(ts[j]))
                ids.append(int(ti[j]))
        out_s = np.full((1, k), -1.0, dtype=np.float32)
        out_i = np.full((1, k), -1, dtype=np.int64)
        if scores:
            order = np.argsort(-np.asarray(scores, dtype=np.float32))[:k]
            for pos, j in enumerate(order):
                out_s[0, pos] = scores[j]
                out_i[0, pos] = ids[j]
        return out_s, out_i


class _HnswView:
    """HNSW base snapshot over rows [0, base_n) plus exact tail scan.

    HNSW positions are row indices into ids.i64, so appending new vectors never
    invalidates the base graph: positions of existing rows do not change.  Only
    compaction (which rewrites rows) deletes the graph; a background rebuild
    folds the tail into a new snapshot once it reaches a threshold.
    """

    def __init__(self, store: "VectorStore", base: Any, base_n: int):
        self.store = store
        self.base = base
        self.base_n = max(0, int(base_n))

    @property
    def ntotal(self) -> int:
        return self.store.count()

    def search(self, qvec: "np.ndarray", k: int):
        q = np.ascontiguousarray(qvec, dtype=np.float32)
        if q.ndim == 1:
            q = q.reshape(1, -1)
        k = max(int(k), 1)
        n = self.store.count()
        scores: list[float] = []
        pos_out: list[int] = []
        if self.base is not None and self.base_n > 0:
            try:
                bs, bp = self.base.search(q, min(k, self.base_n))
                for sc, p in zip(bs[0], bp[0]):
                    p = int(p)
                    if 0 <= p < self.base_n:
                        scores.append(float(sc))
                        pos_out.append(p)
            except Exception:
                pass
        tail = n - self.base_n
        if tail > 0:
            vecs = np.memmap(self.store.vec_path, dtype=np.float32, mode="r",
                             shape=(n, self.store.dim))
            try:
                tv = np.asarray(vecs[self.base_n:n], dtype=np.float32)
            finally:
                del vecs
            ts = tv @ q[0]
            take = min(k, tail)
            if take < tail:
                idx = np.argpartition(-ts, take - 1)[:take]
                idx = idx[np.argsort(-ts[idx])]
            else:
                idx = np.argsort(-ts)
            for j in idx:
                scores.append(float(ts[j]))
                pos_out.append(self.base_n + int(j))
        out_s = np.full((1, k), -1.0, dtype=np.float32)
        out_p = np.full((1, k), -1, dtype=np.int64)
        if scores:
            order = np.argsort(-np.asarray(scores, dtype=np.float32))[:k]
            for slot, j in enumerate(order):
                out_s[0, slot] = scores[j]
                out_p[0, slot] = pos_out[j]
        return out_s, out_p


# ------------------------------------------------------------------ vector store
class VectorStore:
    """Append-only float32 vectors + int64 ids on disk, plus an in-memory FAISS index."""

    def __init__(self, root: Path, dim: int, model: str):
        self.root = Path(root)
        self.dim = int(dim)
        self.model = model
        self.vec_path = self.root / "vectors.f32"
        self.id_path = self.root / "ids.i64"
        self.index_path = self.root / "index.faiss"
        self.hnsw_path = self.root / "hnsw.faiss"
        self.hnsw_meta_path = self.root / "hnsw.json"
        self.meta_path = self.root / "meta.json"
        self.index = None
        self._fh_v = None
        self._fh_i = None
        self._ids_cache: Any = None
        self._ids_cache_n = -1
        self.root.mkdir(parents=True, exist_ok=True)
        # Crash between the vectors.f32 fsync and the ids.i64 fsync in append()
        # leaves one file longer than the other.  Always realign before anything
        # reads rows by index: a silent misalignment maps every subsequent query
        # to the wrong message.
        self.ensure_aligned()

    # -- persisted counts ---------------------------------------------------
    def count(self) -> int:
        if not self.id_path.exists():
            return 0
        return self.id_path.stat().st_size // 8

    def ensure_aligned(self, *, repair: bool = True) -> dict[str, int]:
        """Force vectors.f32 and ids.i64 to describe the same rows.

        Row count is min(vectors rows, id rows); partial trailing rows (a torn
        write) also count as missing.  With repair=True both files are truncated
        to that common row count and fsync'd; the caller gets the counts before
        and after so status/tests can report the recovery.
        """
        row_bytes = 4 * int(self.dim)
        info = {"vec_rows": 0, "id_rows": 0, "rows": 0, "vec_bytes": 0,
                "id_bytes": 0, "truncated": 0}
        if not self.vec_path.exists() and not self.id_path.exists():
            return info
        try:
            vec_bytes = self.vec_path.stat().st_size if self.vec_path.exists() else 0
            id_bytes = self.id_path.stat().st_size if self.id_path.exists() else 0
        except OSError:
            return info
        vec_rows = vec_bytes // row_bytes if row_bytes else 0
        id_rows = id_bytes // 8
        rows = min(vec_rows, id_rows)
        want_v = rows * row_bytes
        want_i = rows * 8
        info.update({"vec_rows": vec_rows, "id_rows": id_rows, "rows": rows,
                     "vec_bytes": vec_bytes, "id_bytes": id_bytes})
        if vec_bytes == want_v and id_bytes == want_i:
            return info
        info["truncated"] = max(vec_rows - rows, id_rows - rows)
        if not repair:
            return info
        print(f"[store] vector/id mismatch: vectors={vec_rows} rows ({vec_bytes}B), "
              f"ids={id_rows} rows ({id_bytes}B); truncating both to {rows} rows",
              file=sys.stderr, flush=True)
        for path, target in ((self.vec_path, want_v), (self.id_path, want_i)):
            path.parent.mkdir(parents=True, exist_ok=True)
            mode = "r+b" if path.exists() else "wb"
            with open(path, mode) as fh:
                fh.truncate(target)
                fh.flush()
                os.fsync(fh.fileno())
        # Any cached index built on the old row count is no longer trustworthy.
        VectorStore._INDEX_CACHE.pop(str(self.root), None)
        VectorStore._FULL_CACHE.pop(str(self.root), None)
        VectorStore._HNSW_CACHE.pop(str(self.hnsw_path), None)
        self._ids_cache = None
        self._ids_cache_n = -1
        return info

    def append(self, ids: np.ndarray, vecs: np.ndarray) -> None:
        ids = np.ascontiguousarray(ids, dtype=np.int64)
        vecs = np.ascontiguousarray(vecs, dtype=np.float32)
        if ids.size != vecs.shape[0] or vecs.shape[1] != self.dim:
            raise ValueError(f"shape mismatch ids={ids.shape} vecs={vecs.shape} dim={self.dim}")
        if self._fh_v is None:
            self.ensure_aligned()
            self._fh_v = open(self.vec_path, "ab")
            self._fh_i = open(self.id_path, "ab")
        self._fh_v.write(vecs.tobytes())
        self._fh_i.write(ids.tobytes())
        self._fh_v.flush()
        self._fh_i.flush()
        os.fsync(self._fh_v.fileno())
        os.fsync(self._fh_i.fileno())

    def close(self) -> None:
        for fh in (self._fh_v, self._fh_i):
            if fh is not None:
                fh.close()
        self._fh_v = self._fh_i = None

    def compact(self, valid_ids: set[int]) -> tuple[int, int]:
        """Drop vectors whose chunk row never landed (killed between append and commit).

        append() fsyncs the raw vectors BEFORE the chunks transaction commits, so a
        process killed in between leaves orphan vectors; they are harmless for search
        only if nothing reads them, so every run repairs the store at startup.
        Returns (kept, dropped).
        """
        self.ensure_aligned()
        n = self.count()
        if not n:
            return 0, 0
        ids = np.memmap(self.id_path, dtype=np.int64, mode="r", shape=(n,))
        vecs = np.memmap(self.vec_path, dtype=np.float32, mode="r", shape=(n, self.dim))
        keep = np.fromiter((1 if int(i) in valid_ids else 0 for i in ids), dtype=np.int8, count=n)
        kept = int(keep.sum())
        dropped = n - kept
        if not dropped:
            del ids, vecs
            return kept, 0
        tmp_v = self.vec_path.with_suffix(".f32.tmp")
        tmp_i = self.id_path.with_suffix(".i64.tmp")
        block = 50_000
        with open(tmp_v, "wb") as fv, open(tmp_i, "wb") as fi:
            for start in range(0, n, block):
                sel = keep[start:start + block].astype(bool)
                if not sel.any():
                    continue
                fv.write(np.ascontiguousarray(vecs[start:start + block][sel]).tobytes())
                fi.write(np.ascontiguousarray(ids[start:start + block][sel]).tobytes())
            fv.flush()
            fi.flush()
            os.fsync(fv.fileno())
            os.fsync(fi.fileno())
        del ids, vecs
        os.replace(tmp_v, self.vec_path)
        os.replace(tmp_i, self.id_path)
        self.close()
        for path in (self.index_path, self.hnsw_path, self.hnsw_meta_path):
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass
        VectorStore._INDEX_CACHE.pop(str(self.root), None)
        VectorStore._FULL_CACHE.pop(str(self.root), None)
        VectorStore._HNSW_CACHE.pop(str(self.hnsw_path), None)
        self.index = None
        self._ids_cache = None
        self._ids_cache_n = -1
        self.write_meta({"faiss_count": 0, "hnsw_count": 0})
        return kept, dropped

    # -- faiss --------------------------------------------------------------
    def load_index(self, block: int = 50_000, verbose: bool = False) -> "faiss.Index":  # noqa: F821
        import faiss

        self.ensure_aligned()
        n = self.count()
        index = faiss.IndexIDMap2(faiss.IndexFlatIP(self.dim))
        if n:
            vecs = np.memmap(self.vec_path, dtype=np.float32, mode="r", shape=(n, self.dim))
            ids = np.memmap(self.id_path, dtype=np.int64, mode="r", shape=(n,))
            if verbose:
                print(f"[index] loading {n} vectors (dim={self.dim})", file=sys.stderr)
            for start in range(0, n, block):
                chunk_v = np.ascontiguousarray(vecs[start:start + block])
                chunk_i = np.ascontiguousarray(ids[start:start + block])
                index.add_with_ids(chunk_v, chunk_i)
            del vecs, ids
        self.index = index
        return index

    # snapshot file cache: root -> ((mtime_ns, size), base_rows, faiss index)
    _INDEX_CACHE: dict[str, tuple[tuple[int, int], int, Any]] = {}
    _FULL_CACHE: dict[str, tuple[int, Any]] = {}

    def _add_range(self, index: Any, start: int, end: int, block: int = 50_000) -> None:
        """Feed vectors[start:end] into an existing index (the tail an appending run added)."""
        self.ensure_aligned()
        n = self.count()
        if end > n or start >= end:
            return
        vecs = np.memmap(self.vec_path, dtype=np.float32, mode="r", shape=(n, self.dim))
        ids = np.memmap(self.id_path, dtype=np.int64, mode="r", shape=(n,))
        try:
            for s in range(start, end, block):
                e = min(end, s + block)
                index.add_with_ids(np.ascontiguousarray(vecs[s:e]),
                                   np.ascontiguousarray(ids[s:e]))
        finally:
            del vecs, ids

    def open_index(self) -> Any:
        """Open the exact FlatIP path as snapshot + in-memory tail.

        The persisted snapshot is reused when it describes a prefix of the store;
        rows appended since then are exact-scanned from vectors.f32.  Queries no
        longer force a full 850 MB rewrite just because the store grew.  If no
        snapshot exists we build the full index in memory and cache it (without
        writing it back; compaction/threshold decides when to persist).
        """
        self.ensure_aligned()
        n = self.count()
        key = str(self.root)
        if self.index_path.exists():
            try:
                st = self.index_path.stat()
                stamp = (st.st_mtime_ns, st.st_size)
            except OSError:
                stamp = None
            cached = VectorStore._INDEX_CACHE.get(key)
            if cached and stamp is not None and cached[0] == stamp and cached[1] <= n:
                return _FlatSnapshotView(self, cached[2], cached[1])
            try:
                idx = self._read_snapshot()
                base_n = int(idx.ntotal)
                if 0 <= base_n <= n:
                    if stamp is not None:
                        VectorStore._INDEX_CACHE[key] = (stamp, base_n, idx)
                    return _FlatSnapshotView(self, idx, base_n)
            except Exception:
                pass
        cached_full = VectorStore._FULL_CACHE.get(key)
        if cached_full and cached_full[0] <= n:
            idx = cached_full[1]
            try:
                self._add_range(idx, cached_full[0], n)
                VectorStore._FULL_CACHE[key] = (n, idx)
                return idx
            except Exception:
                VectorStore._FULL_CACHE.pop(key, None)
        idx = self.load_index()
        VectorStore._FULL_CACHE[key] = (n, idx)
        return idx

    def _read_snapshot(self) -> "faiss.Index":  # noqa: F821
        """Open the persisted faiss snapshot, mapped rather than copied.

        The vectors are 410 MB at 37 % coverage and will pass 1.5 GB at full
        coverage.  read_index() copies them into anonymous memory, which macOS
        then compresses or swaps out when the UI sits idle -- the next query has
        to fault 400 MB back in (measured: 10 s first query after 90 s idle).
        IO_FLAG_MMAP keeps them file-backed: repeats come from the page cache and
        an evicted page is a cheap file read, not a swap-in.
        """
        import faiss

        try:
            return faiss.read_index(str(self.index_path), faiss.IO_FLAG_MMAP)
        except Exception:
            return faiss.read_index(str(self.index_path))

    # hnsw file cache: path -> ((mtime_ns, size), base_rows, faiss index)
    _HNSW_CACHE: dict[str, tuple[tuple[int, int], int, Any]] = {}
    _HNSW_LOCK = threading.Lock()

    def _open_hnsw_base(self) -> tuple[Any, int] | None:
        self.ensure_aligned()
        n = self.count()
        if n <= 0 or not self.hnsw_path.is_file():
            return None
        key = str(self.hnsw_path)
        try:
            st = self.hnsw_path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            return None
        cached = VectorStore._HNSW_CACHE.get(key)
        if cached and cached[0] == stamp:
            base_n, idx = cached[1], cached[2]
            if 0 < base_n <= n:
                return idx, base_n
            return None
        with VectorStore._HNSW_LOCK:
            cached = VectorStore._HNSW_CACHE.get(key)
            if cached and cached[0] == stamp:
                base_n, idx = cached[1], cached[2]
                if 0 < base_n <= n:
                    return idx, base_n
                return None
            try:
                import faiss
                try:
                    idx = faiss.read_index(str(self.hnsw_path), faiss.IO_FLAG_MMAP)
                except Exception:
                    idx = faiss.read_index(str(self.hnsw_path))
                base_n = int(idx.ntotal)
                # base_n > n means compaction rewrote rows underneath the graph.
                if base_n <= 0 or base_n > n:
                    return None
                ef = int(os.environ.get("WCA_HNSW_EF_SEARCH", "256") or 256)
                try:
                    idx.hnsw.efSearch = max(16, min(512, ef))
                except Exception:
                    pass
                VectorStore._HNSW_CACHE[key] = (stamp, base_n, idx)
                return idx, base_n
            except Exception:
                return None

    def open_hnsw(self) -> Any | None:
        """Open the prebuilt HNSW graph as base + exact tail; None means fall back."""
        try:
            got = self._open_hnsw_base()
        except Exception:
            return None
        if got is None:
            return None
        idx, base_n = got
        return _HnswView(self, idx, base_n)

    def search_hnsw(self, qvec: "np.ndarray", k: int) -> tuple[list[float], list[int]] | None:
        idx = self.open_hnsw()
        if idx is None:
            return None
        try:
            self.ensure_aligned()
            n = self.count()
            scores, pos = idx.search(np.ascontiguousarray(qvec, dtype="float32"), int(k))
            if self._ids_cache is None or self._ids_cache_n != n:
                self._ids_cache = np.memmap(self.id_path, dtype=np.int64, mode="r", shape=(n,))
                self._ids_cache_n = n
            ids = self._ids_cache
            out_s: list[float] = []
            out_i: list[int] = []
            for s, p in zip(scores[0], pos[0]):
                p = int(p)
                if 0 <= p < n:
                    out_s.append(float(s))
                    out_i.append(int(ids[p]))
            return out_s, out_i
        except Exception:
            return None

    def snapshot_count(self) -> int | None:
        """Row count described by the persisted index.faiss (None when absent)."""
        if not self.index_path.exists():
            return None
        meta = self.read_meta()
        if "faiss_count" in meta:
            try:
                return int(meta.get("faiss_count") or 0)
            except (TypeError, ValueError):
                pass
        # Legacy meta without the sidecar counter: the snapshot exists and is
        # usable as a base+tail prefix, so do not force a one-time 850 MB rewrite.
        return self.count()

    def save_faiss(self) -> None:
        if self.index is None:
            return
        import faiss

        tmp = self.index_path.with_suffix(".faiss.tmp")
        faiss.write_index(self.index, str(tmp))
        os.replace(tmp, self.index_path)
        VectorStore._INDEX_CACHE.pop(str(self.root), None)
        try:
            self.write_meta({"faiss_count": int(self.index.ntotal)})
        except OSError:
            pass

    def write_meta(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "model": self.model,
            "dim": self.dim,
            "count": self.count(),
            "vectors_file": self.vec_path.name,
            "ids_file": self.id_path.name,
            "updated_at": int(time.time()),
        }
        if self.meta_path.exists():
            try:
                meta = {**json.loads(self.meta_path.read_text(encoding="utf-8")), **meta}
            except json.JSONDecodeError:
                pass
        if extra:
            meta.update(extra)
        self.meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta

    def read_meta(self) -> dict[str, Any]:
        if not self.meta_path.exists():
            return {}
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}


# --------------------------------------------------------------------- embedder
@dataclass
class EmbedOptions:
    rebuild: bool = False
    backfill: bool = False
    status: bool = False
    compact: bool = False
    months: int = 12
    batch_size: int | None = None
    page_size: int = 2048
    limit: int | None = None
    max_seconds: float | None = None
    since: int | None = None
    model: str | None = None
    threads: int = 0
    quiet: bool = False
    progress_secs: float = 5.0
    dedupe: bool = True
    # Two processes on the same box beat one process on 8 cores when the model already
    # saturates less than one core-group; --shard i/N splits the chat list round-robin.
    shard: int = 0
    shards: int = 1


_PROJECT_MODELS = Path(__file__).resolve().parents[2] / "data" / "models"
INT8_SUBDIR = "bge-small-zh-v1.5-int8"


def model_dirs(work_dir: str | Path) -> tuple[Path, Path | None]:
    """Resolve (cache_dir, int8_dir) for the embedding model.

    The work dir normally holds both (downloaded by the first run), but a fresh or
    throw-away WCA_WORK_DIR (tests, fixtures) would otherwise trigger a re-download;
    falling back to the repo's data/models keeps those runs offline.
    """
    work = Path(work_dir) / "models"
    candidates = [work, _PROJECT_MODELS]
    cache = work
    for cand in candidates:
        if (cand / "blobs").is_dir() or any(cand.glob("models--*")):
            cache = cand
            break
    int8 = None
    for cand in candidates:
        if (cand / INT8_SUBDIR / "model_optimized.onnx").is_file():
            int8 = cand / INT8_SUBDIR
            break
    return cache, int8


_MODEL_CACHE: dict[str, "EmbeddingModel"] = {}


class EmbeddingModel:
    """Thin fastembed wrapper: lazy import, optional int8 dir, L2-normalised output."""

    def __new__(cls, model_name: str, dim: int, cache_dir: Path, *,
                threads: int = 0, providers: Sequence[str] | None = None,
                specific_model_path: Path | None = None,
                hf_endpoint: str = "") -> "EmbeddingModel":
        key = "|".join([model_name, str(cache_dir), str(threads or 0),
                        ",".join(providers or ()), str(specific_model_path or ""), str(dim)])
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            return cached
        return super().__new__(cls)

    def __init__(self, model_name: str, dim: int, cache_dir: Path, *,
                 threads: int = 0, providers: Sequence[str] | None = None,
                 specific_model_path: Path | None = None, hf_endpoint: str = ""):
        if getattr(self, "_ready", False):
            return
        if hf_endpoint:
            os.environ.setdefault("HF_ENDPOINT", hf_endpoint)
        from fastembed import TextEmbedding

        key = "|".join([model_name, str(cache_dir), str(threads or 0),
                        ",".join(providers or ()), str(specific_model_path or ""), str(dim)])
        kwargs: dict[str, Any] = {"model_name": model_name, "cache_dir": str(cache_dir)}
        if specific_model_path is not None:
            kwargs["specific_model_path"] = str(specific_model_path)
        if threads:
            kwargs["threads"] = int(threads)
        if providers:
            kwargs["providers"] = list(providers)
        self.model_name = model_name
        self.dim = int(dim)
        self._model = TextEmbedding(**kwargs)
        self._ready = True
        _MODEL_CACHE[key] = self

    def encode(self, texts: Sequence[str], batch_size: int = 256,
               normalize: bool = True) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        import faiss

        # Length-bucketed batching: fastembed pads every batch to the longest member,
        # and a mixed batch of 20-char and 400-char windows spends most of its FLOPs on
        # padding. Sorting by length first makes each batch nearly uniform (measured
        # ~2x on real window text), then we restore the caller's order.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        vecs = np.zeros((len(texts), self.dim), dtype=np.float32)
        for start in range(0, len(order), max(int(batch_size), 1)):
            idxs = order[start:start + max(int(batch_size), 1)]
            sub = [texts[i] for i in idxs]
            for row, i in zip(self._model.embed(sub, batch_size=len(sub)), idxs):
                vecs[i] = row
        if normalize and vecs.size:
            faiss.normalize_L2(vecs)
        return np.ascontiguousarray(vecs)

    def encode_queries(self, texts: Sequence[str], batch_size: int = 32) -> np.ndarray:
        return self.encode([QUERY_PREFIX + t for t in texts], batch_size=batch_size)


# ---------------------------------------------------------------------- runner
class Embedder:
    def __init__(self, cfg: Any, opts: EmbedOptions | None = None, db_path: str | Path | None = None):
        self.cfg = cfg
        self.opts = opts or EmbedOptions()
        self.db_path = Path(db_path) if db_path else Path(cfg.paths.assets_db)
        self.model_name = self.opts.model or cfg.model.embed_model
        self.dim = int(cfg.model.embed_dim)
        self.slug = slugify(self.model_name)
        base = Path(cfg.paths.work_dir) / "vectors" / self.slug
        # Sharded runs (--shard i/N) write disjoint vector files: two processes cannot
        # append to one vectors.f32 without interleaving, so each shard owns a directory
        # and SemanticIndex merges them at query time.
        self.store = VectorStore(base / f"shard{self.shard}" if self.shards > 1 else base,
                                 self.dim, self.model_name)
        self.conn: sqlite3.Connection | None = None
        self.model: EmbeddingModel | None = None
        self.next_id = 1
        self.t_start = time.time()
        self._last_progress = 0.0
        self.stats: dict[str, Any] = {
            "rows_scanned": 0, "rows_embedded": 0, "rows_skipped": 0, "chunks": 0,
            "jobs": [], "interrupted": False,
        }

    # -- sharding -----------------------------------------------------------
    @property
    def shard(self) -> int:
        return int(getattr(self.opts, "shard", 0) or 0)

    @property
    def shards(self) -> int:
        return max(int(getattr(self.opts, "shards", 1) or 1), 1)

    @property
    def id_key(self) -> str:
        return "next_id" if self.shards == 1 else f"next_id:shard{self.shard}"

    @property
    def id_start(self) -> int:
        # disjoint id ranges keep chunk_id unique across shard processes without a lock
        return self.shard * 1_000_000_000 + 1

    # -- plumbing -----------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=120.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=120000")
        # Embedding is rebuildable state, and every batch is committed before the chat
        # cursor moves, so losing the WAL tail after a crash only means recomputing the
        # last few batches — never a gap. Full fsync on a 3.7 GB database measured
        # 231 ms per 64-row commit (vs 1 ms here) and starved the pipeline.
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA journal_mode=WAL")
        self.conn = conn
        return conn

    def _maybe_checkpoint(self) -> None:
        """Reclaim the WAL every N batch commits.

        Readers (the web UI, --status) open the same database; a long-lived writer that
        never checkpoints leaves a multi-hundred-MB -wal file behind and every reader
        pays for it. PASSIVE never blocks and never raises, and because each batch is
        already committed a checkpoint cannot lose data.
        """
        self._commits = getattr(self, "_commits", 0) + 1
        if self._commits % 32:
            return
        try:
            self.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            pass

    def ensure_schema(self) -> None:
        conn = self.conn or self._connect()
        # schema v1 only allowed message/file chunks; windows need a rebuilt table
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone()
        if row and "'window'" not in (row[0] or ""):
            print("[migrate] chunks table predates window chunks: recreating", file=sys.stderr, flush=True)
            conn.execute("DROP TABLE IF EXISTS chunks")
            conn.execute("DELETE FROM embed_state WHERE key LIKE 'cursor:%' OR key LIKE 'win:%'")
        conn.executescript(EMBED_SCHEMA)
        # v2: window owner_id now embeds db_shard.  Rewrite existing rows once
        # (deriving the shard from the first member) instead of leaving old and
        # new identities side by side.
        if self.get_state("window_owner_v2") != "1":
            try:
                has_members = self._has_members()
            except Exception:
                has_members = False
            if has_members:
                cur = conn.execute(
                    "UPDATE chunks SET owner_id = ("
                    " SELECT cm.chat_id || ':' || cm.db_shard || ':' ||"
                    "        substr(chunks.owner_id, length(cm.chat_id) + 2)"
                    " FROM chunk_members cm WHERE cm.chunk_id = chunks.chunk_id"
                    " ORDER BY cm.seq, cm.local_id LIMIT 1"
                    ") WHERE owner_kind='window' AND EXISTS ("
                    " SELECT 1 FROM chunk_members cm WHERE cm.chunk_id = chunks.chunk_id)")
                if cur.rowcount:
                    conn.commit()
            self.set_state("window_owner_v2", "1")
            conn.commit()

    def _has_members(self) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_members'"
        ).fetchone() is not None

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM embed_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_state(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO embed_state(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, int(time.time())))

    def _load_cursor(self, key: str) -> tuple | None:
        raw = self.get_state(f"cursor:{key}")
        return tuple(json.loads(raw)) if raw and raw != "END" else None

    def _cursor_done(self, key: str) -> bool:
        return (self.get_state(f"cursor:{key}") or "") == "END"

    def _save_cursor(self, key: str, value: tuple | None, done: bool = False) -> None:
        if not done and value is None:
            return  # nothing consumed yet: leave the previous cursor untouched
        payload = "END" if done else json.dumps(list(value), ensure_ascii=False)
        self.set_state(f"cursor:{key}", payload)

    def progress(self, line: str) -> None:
        if self.opts.quiet:
            return
        now = time.time()
        if now - self._last_progress >= self.opts.progress_secs:
            self._last_progress = now
            print(line, file=sys.stderr, flush=True)

    def live(self, phase: str, done: float, t0: float, unit: str = "windows",
             force: bool = False) -> None:
        """Publish a mid-run rate to embed_state so --status can show live progress/ETA.

        Only the finished run used to write last_rate, so a three-hour job reported
        0.0/s and eta_minutes=null the whole time. Written at most every 10s.
        """
        now = time.time()
        if not force and now - getattr(self, "_last_live", 0.0) < 10:
            return
        self._last_live = now
        secs = max(now - t0, 1e-6)
        payload = {"phase": phase, "rate": round(done / secs, 3), "unit": unit,
                   "done": int(done), "t": int(now)}
        try:
            self.set_state("live", json.dumps(payload))
            self.conn.execute("COMMIT")
        except sqlite3.Error:
            pass
        if now - getattr(self, "_last_snap", 0.0) >= 300:
            self._last_snap = now
            try:
                self.refresh_coverage_snapshot()
            except Exception:                             # never fail a run for stats
                pass

    def refresh_coverage_snapshot(self) -> dict[str, Any] | None:
        """Recompute live coverage numbers (including messages_total + pending)."""
        return refresh_coverage_snapshot(self.conn, self.cfg, self.model_name)

    @property
    def batch_size(self) -> int:
        """Texts per inference batch: CLI > config.toml > 32 (tuned, docs/EMBED.md §6)."""
        return max(int(self.opts.batch_size or getattr(self.cfg.model, "batch_size", 0) or 32), 8)

    @property
    def pool_size(self) -> int:
        """Windows collected before encoding so length-sorting has something to work with.

        fastembed pads each batch to its longest member; a flat 8x the batch size keeps
        the pools cheap while cutting padding waste (64 -> 38 -> 33 texts/s measured).
        """
        return self.batch_size * 8

    # -- model/index -------------------------------------------------------
    def load_model(self) -> EmbeddingModel:
        if self.model is not None:
            return self.model
        threads = self.opts.threads or getattr(self.cfg.model, "threads", 0) or 0
        providers = None
        cache_dir, int8_dir = model_dirs(self.cfg.paths.work_dir)
        specific = int8_dir if getattr(self.cfg.model, "use_int8", True) else None
        if getattr(self.cfg.model, "providers", ""):
            providers = [p.strip() for p in str(self.cfg.model.providers).split(",") if p.strip()]
            if "CPUExecutionProvider" not in providers:
                providers.append("CPUExecutionProvider")
        if not self.opts.quiet:
            print(f"[model] {self.model_name} dim={self.dim} threads={threads or 'auto'} "
                  f"batch={self.batch_size} int8={bool(specific)} "
                  f"providers={providers or ['CPUExecutionProvider(default)']} "
                  f"onnx={specific / 'model_optimized.onnx' if specific else 'fp32 (fastembed default)'}",
                  file=sys.stderr, flush=True)
        t0 = time.time()
        self.model = EmbeddingModel(
            self.model_name, self.dim, cache_dir,
            threads=threads, providers=providers, specific_model_path=specific,
            hf_endpoint=self.cfg.model.hf_endpoint)
        if not self.opts.quiet:
            print(f"[model] loaded in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
        return self.model

    def load_index(self) -> None:
        if self.store.index is None:
            self.store.load_index(verbose=not self.opts.quiet)

    # -- bookkeeping -------------------------------------------------------
    def _snapshot(self) -> tuple:
        row = self.conn.execute(
            "SELECT (SELECT count(*) FROM messages), (SELECT coalesce(max(create_time),0) FROM messages), "
            "(SELECT count(*) FROM file_texts), (SELECT coalesce(max(extracted_at),0) FROM file_texts)"
        ).fetchone()
        return tuple(row)

    def _reset(self) -> None:
        conn = self.conn
        n = conn.execute("SELECT count(*) FROM chunks WHERE model=?", (self.model_name,)).fetchone()[0]
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM chunks WHERE model=?", (self.model_name,))
        conn.execute("DELETE FROM embed_state")
        conn.execute("COMMIT")
        for path in (self.store.vec_path, self.store.id_path, self.store.index_path,
                     self.store.hnsw_path, self.store.hnsw_meta_path):
            if path.exists():
                path.unlink()
        VectorStore._INDEX_CACHE.pop(str(self.store.root), None)
        VectorStore._FULL_CACHE.pop(str(self.store.root), None)
        VectorStore._HNSW_CACHE.pop(str(self.store.hnsw_path), None)
        self.next_id = 1
        print(f"[rebuild] dropped {n} chunks and the vector store", file=sys.stderr, flush=True)

    def _pending_count(self) -> int:
        return int(self.conn.execute("SELECT count(*) FROM embed_pending").fetchone()[0])

    @staticmethod
    def _faiss_snapshot_threshold() -> int:
        try:
            return max(1, int(os.environ.get("WCA_FAISS_SNAPSHOT_DELTA", "20000") or 20000))
        except ValueError:
            return 20000

    def _existing(self, owner_kind: str, owner_ids: list[str]) -> set[str]:
        if not owner_ids or not self.opts.dedupe:
            return set()
        found: set[str] = set()
        for i in range(0, len(owner_ids), 400):
            batch = owner_ids[i:i + 400]
            marks = ",".join("?" * len(batch))
            rows = self.conn.execute(
                f"SELECT owner_id FROM chunks WHERE model=? AND owner_kind=? AND owner_id IN ({marks})",
                [self.model_name, owner_kind, *batch]).fetchall()
            found.update(r[0] for r in rows)
        return found

    # -- embedding ---------------------------------------------------------
    def _embed_rows(self, owner_kind: str, rows: list[tuple[str, str, str | None, int | None, str]]) -> int:
        """rows = (owner_id, text, chat_id, create_time, text_full). Chunk, embed, persist."""
        if not rows:
            return 0
        existing = self._existing(owner_kind, [r[0] for r in rows])
        fresh = [r for r in rows if r[0] not in existing]
        self.stats["rows_skipped"] += len(rows) - len(fresh)
        if not fresh:
            return 0
        chunk_texts: list[str] = []
        chunk_meta: list[tuple[str, int, str | None, int | None]] = []
        for owner_id, text, chat_id, create_time, _full in fresh:
            for seq, piece in enumerate(chunk_text(text)):
                chunk_texts.append(piece)
                chunk_meta.append((owner_id, seq, chat_id, create_time))
        if not chunk_texts:
            return 0
        vecs = self.load_model().encode(chunk_texts, batch_size=self.batch_size)
        ids = np.arange(self.next_id, self.next_id + len(chunk_texts), dtype=np.int64)
        model = self.load_model()
        if self.store.index is not None:                   # keep an explicitly loaded index warm
            self.store.index.add_with_ids(vecs, ids)
        self.store.append(ids, vecs)                       # durable, fsync'd
        now = int(time.time())
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT OR IGNORE INTO chunks(chunk_id, owner_kind, owner_id, seq, chat_id, create_time,"
            " text, text_len, model, dim, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(int(ids[i]), owner_kind, chunk_meta[i][0], chunk_meta[i][1], chunk_meta[i][2],
              chunk_meta[i][3], chunk_texts[i], len(chunk_texts[i]), model.model_name, self.dim, now)
             for i in range(len(chunk_texts))])
        self.next_id += len(chunk_texts)
        self.set_state(self.id_key, str(self.next_id))
        conn.execute("COMMIT")
        self._maybe_checkpoint()
        self.stats["chunks"] += len(chunk_texts)
        self.stats["rows_embedded"] += len(fresh)
        return len(fresh)

    def _check_budget(self) -> bool:
        if self.opts.max_seconds and time.time() - self.t_start > self.opts.max_seconds:
            self.stats["interrupted"] = True
            return False
        if self.opts.limit and self.stats["rows_embedded"] >= self.opts.limit:
            self.stats["interrupted"] = True
            return False
        return True

    # -- SQL jobs ----------------------------------------------------------
    MESSAGE_COLS = ("m.chat_id, m.db_shard, m.local_id, m.create_time, m.base_type, m.appmsg_type, "
                    "m.sender_name, m.sender_username, m.is_sender, m.content, "
                    "CASE WHEN m.appmsg_type = 5 THEN m.raw_content END AS link_xml, "
                    "c.display_name AS chat_name")

    def _message_rows(self, where: str, params: list[Any], *, cursor: tuple | None,
                      desc: bool, limit: int) -> list[sqlite3.Row]:
        op = "<" if desc else ">"
        cur_sql = ""
        args = list(params)
        if cursor is not None:
            cur_sql = (f" AND (m.create_time, m.chat_id, m.db_shard, m.local_id) {op} (?,?,?,?)")
            args += list(cursor)
        order = "DESC" if desc else "ASC"
        sql = (f"SELECT {self.MESSAGE_COLS} FROM messages m "
               f"LEFT JOIN chats c ON c.chat_id = m.chat_id "
               f"WHERE m.create_time IS NOT NULL AND {where}{cur_sql} "
               f"ORDER BY m.create_time {order}, m.chat_id {order}, m.db_shard {order}, "
               f"m.local_id {order} LIMIT ?")
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def _rows_to_payload(self, rows: Iterable[sqlite3.Row]) -> list[tuple[str, str, str | None, int | None, str]]:
        out = []
        for r in rows:
            self.stats["rows_scanned"] += 1
            if is_noise(r["content"], r["base_type"], r["appmsg_type"]):
                continue
            sender = r["sender_name"] or r["sender_username"]
            if r["is_sender"]:
                sender = sender or "我"
            body = r["content"] or ""
            if r["appmsg_type"] == 5:
                title, desc, _url = link_title_des(r["link_xml"]) if "link_xml" in r.keys() else ("", "", "")
                if not title and not desc:
                    body = strip_link_prefix(body)
            text = build_message_text(r["chat_name"], sender, r["create_time"], body)
            out.append((message_owner_id(r["chat_id"], r["db_shard"], r["local_id"]), text,
                        r["chat_id"], r["create_time"], body))
        return out

    def _run_message_job(self, name: str, where: str, params: list[Any], *, desc: bool,
                         cursor_key: str | None = None, persist: bool = True) -> str:
        """Loop one keyset-paginated message job. Returns 'done'|'interrupted'.

        persist=False is used by the incremental tail: that job is already bounded by
        the watermark and de-duplicates through the chunks table, so it must not latch
        an "END" cursor that would freeze future runs.
        """
        cursor_key = cursor_key or name
        if persist and self._cursor_done(cursor_key):
            return "done"
        cursor = self._load_cursor(cursor_key) if persist else None
        t0 = time.time()
        done = 0
        while True:
            if not self._check_budget():
                self._save_cursor(cursor_key, cursor)
                return "interrupted"
            rows = self._message_rows(where, params, cursor=cursor, desc=desc, limit=self.opts.page_size)
            if not rows:
                if persist:
                    self._save_cursor(cursor_key, None, done=True)
                self._finish_job(name, done, t0)
                return "done"
            payload = self._rows_to_payload(rows)
            self._embed_rows("message", payload)
            last = rows[-1]
            cursor = (last["create_time"], last["chat_id"], last["db_shard"], last["local_id"])
            if persist:
                self._save_cursor(cursor_key, cursor)
            done += len(rows)
            self.live(name, done, t0, unit="messages")
            self.progress(f"[{name}] scanned={self.stats['rows_scanned']} embedded={self.stats['rows_embedded']} "
                          f"skipped={self.stats['rows_skipped']} chunks={self.stats['chunks']} "
                          f"rate={self.stats['rows_embedded'] / max(time.time() - t0, 1e-6):.1f}/s")
        # unreachable

    def _finish_job(self, name: str, rows: int, t0: float) -> None:
        secs = time.time() - t0
        self.stats["jobs"].append({"job": name, "rows": rows, "secs": round(secs, 1),
                                   "rate": round(rows / secs, 2) if secs else None})
        if not self.opts.quiet:
            print(f"[{name}] done: {rows} rows in {secs:.1f}s", file=sys.stderr, flush=True)

    # -- individual phases -------------------------------------------------
    def _window_start(self) -> int:
        return int(time.time() - self.opts.months * MONTH_DAYS * DAY) if self.opts.months else 0

    def _read_conn(self) -> sqlite3.Connection:
        if getattr(self, "_rconn", None) is None:
            c = sqlite3.connect("file:" + str(self.db_path) + "?mode=ro", uri=True, timeout=60)
            c.row_factory = sqlite3.Row
            self._rconn = c
        return self._rconn

    def _chat_list(self, start: int) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            "SELECT chat_id, max(create_time) AS last FROM messages WHERE create_time >= ?"
            " GROUP BY chat_id ORDER BY last DESC", (start,)).fetchall()
        chats = [(r["chat_id"], int(r["last"] or 0)) for r in rows]
        if int(self.opts.shards or 1) > 1:
            # round-robin over a deterministic (newest-first) order: two processes cover
            # disjoint chats and both keep the "recent first" property
            n = int(self.opts.shards)
            chats = [c for i, c in enumerate(chats) if i % n == int(self.opts.shard)]
        return chats

    def _existing_windows(self, owner_ids: list[str]) -> dict[str, tuple[int, str, tuple]]:
        """Map owner_id -> (chunk_id, text, member signature) for window chunks."""
        found: dict[str, tuple[int, str, tuple]] = {}
        if not owner_ids:
            return found
        for i in range(0, len(owner_ids), 200):
            batch = owner_ids[i:i + 200]
            marks = ",".join("?" * len(batch))
            rows = self.conn.execute(
                f"SELECT chunk_id, owner_id, text FROM chunks WHERE model=? AND owner_kind='window'"
                f" AND owner_id IN ({marks})", [self.model_name, *batch]).fetchall()
            if not rows:
                continue
            cids = [int(r[0]) for r in rows]
            cmarks = ",".join("?" * len(cids))
            members_map: dict[int, list[tuple]] = {}
            for m in self.conn.execute(
                    f"SELECT chunk_id, chat_id, db_shard, local_id FROM chunk_members"
                    f" WHERE chunk_id IN ({cmarks}) ORDER BY chunk_id, seq, local_id", cids):
                members_map.setdefault(int(m[0]), []).append(
                    (str(m[1]), int(m[2] or 0), int(m[3] or 0)))
            for cid, oid, text in rows:
                found[str(oid)] = (int(cid), str(text), tuple(members_map.get(int(cid), ())))
        return found

    def _invalidate_semantic_meta(self) -> None:
        try:
            meta_path = self.store.root / "semmeta" / "meta.json"
            if meta_path.exists():
                meta_path.unlink()
        except OSError:
            pass

    def _embed_windows(self, windows: list[dict[str, Any]]) -> int:
        """Persist one batch of conversation windows (1 window = 1 vector).

        A window whose owner_id already exists is skipped only when its text and
        member list are unchanged; when new messages join a window (or its text
        changes) the old chunk/members/vector are replaced.
        """
        if not windows:
            return 0
        existing = self._existing_windows([w["owner_id"] for w in windows])
        fresh: list[dict[str, Any]] = []
        replace: list[tuple[dict[str, Any], int]] = []
        for w in windows:
            cur = existing.get(w["owner_id"])
            if cur is None:
                fresh.append(w)
                continue
            _cid, old_text, old_members = cur
            want_members = tuple((m["chat_id"], int(m["db_shard"]), int(m["local_id"]))
                                 for m in w["members"])
            if old_text == w["text"] and old_members == want_members:
                continue
            replace.append((w, int(_cid)))
        new_windows = fresh + [w for w, _ in replace]
        self.stats["rows_skipped"] += len(windows) - len(new_windows)
        self.stats["windows_replaced"] = self.stats.get("windows_replaced", 0) + len(replace)
        self.stats["windows"] = self.stats.get("windows", 0) + len(new_windows)
        if not new_windows:
            return 0
        texts = [w["text"] for w in new_windows]
        vecs = self.load_model().encode(texts, batch_size=self.batch_size)
        ids = np.arange(self.next_id, self.next_id + len(texts), dtype=np.int64)
        if self.store.index is not None:
            self.store.index.add_with_ids(vecs, ids)
        self.store.append(ids, vecs)
        now = int(time.time())
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        if replace:
            old_ids = [cid for _, cid in replace]
            marks = ",".join("?" * len(old_ids))
            conn.execute(f"DELETE FROM chunk_members WHERE chunk_id IN ({marks})", old_ids)
            conn.execute(f"DELETE FROM chunks WHERE chunk_id IN ({marks})", old_ids)
            self._invalidate_semantic_meta()
        conn.executemany(
            "INSERT OR IGNORE INTO chunks(chunk_id, owner_kind, owner_id, seq, chat_id,"
            " create_time, text, text_len, model, dim, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(int(ids[i]), "window", w["owner_id"], 0, w["chat_id"], w["start_time"],
              w["text"], len(w["text"]), self.model_name, self.dim, now)
             for i, w in enumerate(new_windows)])
        members = []
        for i, w in enumerate(new_windows):
            for m in w["members"]:
                members.append((int(ids[i]), m["chat_id"], m["db_shard"], m["local_id"],
                                m["seq"], m["create_time"]))
        conn.executemany(
            "INSERT OR IGNORE INTO chunk_members(chunk_id, chat_id, db_shard, local_id,"
            " seq, create_time) VALUES(?,?,?,?,?,?)", members)
        self.next_id += len(texts)
        self.set_state(self.id_key, str(self.next_id))
        conn.execute("COMMIT")
        self._maybe_checkpoint()
        self.stats["chunks"] += len(texts)
        self.stats["rows_embedded"] += len(new_windows)
        return len(new_windows)

    def _phase_windows(self) -> None:
        """Newest conversations first: every chat is one resumable unit."""
        from .chunker import iter_windows, is_noise as chunk_is_noise
        start = self._window_start()
        chats = self._chat_list(start)
        names = {r["chat_id"]: (r["display_name"] or r["chat_id"])
                 for r in self.conn.execute("SELECT chat_id, display_name FROM chats")}
        base_key = "winbase:%d" % int(self.opts.months or 0)
        try:
            winbase = json.loads(self.get_state(base_key) or "{}")
        except ValueError:
            winbase = {}
        for k in ("scanned", "noise", "members", "windows"):
            winbase.setdefault(k, 0)
        rconn = self._read_conn()
        t0 = time.time()
        done = 0
        skipped = 0
        for idx, (chat_id, last) in enumerate(chats, 1):
            if self.stats["interrupted"]:
                break
            if not self._check_budget():
                break
            key = "win2:%d:%s" % (int(self.opts.months or 0), chat_id)
            # Signature over count/max time/sum(local_id): detects both new messages
            # and late-arriving rows with an older create_time (max time alone missed
            # them and skipped window replacement).
            sig_row = rconn.execute(
                "SELECT count(*), coalesce(max(create_time),0), coalesce(sum(local_id),0)"
                " FROM messages WHERE chat_id=? AND create_time>=?",
                (chat_id, start)).fetchone()
            sig = "%d:%d:%d" % (int(sig_row[0] or 0), int(sig_row[1] or 0), int(sig_row[2] or 0))
            if self.get_state(key) == sig:
                skipped += 1
                continue
            # fetchall, not a lazy cursor: holding a read transaction open while the
            # writer appends blocks WAL checkpoints, which is what grew the -wal file to
            # 251 MB and made commits crawl
            rows = rconn.execute(
                "SELECT m.chat_id, m.db_shard, m.local_id, m.create_time, m.base_type,"
                " m.appmsg_type, m.is_sender, m.sender_name, m.sender_username, m.content"
                " FROM messages m WHERE m.chat_id=? AND m.create_time>=?"
                " ORDER BY m.create_time, m.local_id", (chat_id, start)).fetchall()
            # Append-only windowing: messages already covered by a persisted window
            # chunk are never folded into a new chunk.  Replacing a window used to
            # delete its chunk row and append a fresh vector, orphaning the old one
            # (~380 orphans/run on the real DB -> a 1.8 GB full compact every 2 runs
            # that also deleted HNSW).  Now new messages simply start a fresh window
            # while the already-persisted windows stay valid and searchable.
            covered: set[tuple[int, int]] = set()
            for m in rconn.execute(
                    "SELECT cm.db_shard, cm.local_id FROM chunk_members cm"
                    " JOIN chunks c ON c.chunk_id = cm.chunk_id"
                    " WHERE cm.chat_id = ? AND c.owner_kind = 'window' AND c.model = ?",
                    (chat_id, self.model_name)):
                covered.add((int(m[0] or 0), int(m[1] or 0)))
            scanned_n = len(rows)
            noise_n = sum(
                1 for r in rows
                if chunk_is_noise(r["content"], r["base_type"], r["appmsg_type"]))
            new_rows = [dict(r) for r in rows
                        if (int(r["db_shard"] or 0), int(r["local_id"])) not in covered]
            batch: list[dict[str, Any]] = []
            # Keep the same scanned/noise bookkeeping as before (noise rows are
            # re-seen each time and cancel out in scanned - noise).
            chat_stats = {"scanned": scanned_n, "noise": noise_n, "members": 0, "windows": 0}
            for w in iter_windows(new_rows, names):
                chat_stats["members"] += len(w["members"])
                chat_stats["windows"] += 1
                batch.append(w)
                # pool a whole chat stretch before encoding: encode() sorts by length, and
                # the wider the pool, the fewer padded tokens per inference batch
                if len(batch) >= self.pool_size:
                    done += self._embed_windows(batch)
                    batch = []
                    self.live("windows", done, t0)
                    if not self._check_budget():
                        break
            if batch:
                done += self._embed_windows(batch)
            for k in chat_stats:
                winbase[k] += chat_stats[k]
            if not self.stats["interrupted"]:
                self.set_state(key, sig)
                self.set_state(base_key, json.dumps(winbase))
            if not self.opts.quiet and (idx % 20 == 0 or idx == len(chats)):
                pct = 100.0 * idx / max(len(chats), 1)
                rate = self.stats["rows_embedded"] / max(time.time() - t0, 0.001)
                print(f"[windows] {idx}/{len(chats)} chats ({pct:.0f}%) "
                      f"windows={done} rate={rate:.1f}/s skipped_chats={skipped} "
                      f"noise={winbase['noise']}/{winbase['scanned']}",
                      file=sys.stderr, flush=True)
        if not self.stats["interrupted"]:
            # "done" is what makes the fast path safe: a bucket that was interrupted
            # mid-way already has a winbase row (written per chat), but must be resumed
            winbase["done"] = True
            self.set_state(base_key, json.dumps(winbase))
            self._save_cursor("windows", None, done=True)
        self._finish_job("windows", done, t0)

    def _phase_links(self) -> None:
        self._run_message_job("links", "m.appmsg_type = 5", [], desc=False, cursor_key="links")

    def _phase_files(self) -> None:
        if self._cursor_done("files"):
            return
        t0 = time.time()
        done = 0
        cursor = self.get_state("cursor:files")
        after = int(cursor) if cursor and cursor != "END" else 0
        while True:
            if not self._check_budget():
                return
            rows = self.conn.execute(
                "SELECT ft.attachment_id, ft.text, a.file_name, a.kind, a.chat_id, a.msg_time, "
                "c.display_name AS chat_name FROM file_texts ft "
                "LEFT JOIN attachments a ON a.attachment_id = ft.attachment_id "
                "LEFT JOIN chats c ON c.chat_id = a.chat_id "
                "WHERE ft.attachment_id > ? ORDER BY ft.attachment_id LIMIT ?",
                (after, self.opts.page_size)).fetchall()
            if not rows:
                self.set_state("cursor:files", "END")
                self._finish_job("files", done, t0)
                return
            payload = []
            for r in rows:
                self.stats["rows_scanned"] += 1
                text_body = _clean(r["text"])
                if len(text_body) < 20:
                    continue
                head = f"文件：{_clean(r['file_name']) or ('附件' + str(r['attachment_id']))}；"
                head += f"类型：{r['kind']}；"
                if r["chat_name"]:
                    head += f"会话：{r['chat_name']}；"
                text = head + "正文：" + text_body
                payload.append((str(r["attachment_id"]), text, r["chat_id"], r["msg_time"], text_body))
            self._embed_rows("file", payload)
            after = int(rows[-1]["attachment_id"])
            self.set_state("cursor:files", str(after))
            done += len(rows)
            self.progress(f"[files] scanned={done} embedded={self.stats['rows_embedded']} "
                          f"chunks={self.stats['chunks']}")
        # unreachable

    def _pending_owners(self, limit: int = 512) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self.conn.execute(
            "SELECT owner_kind, owner_id FROM embed_pending ORDER BY enqueued_at LIMIT ?", (limit,))]

    def _phase_pending(self) -> None:
        while True:
            owners = self._pending_owners()
            if not owners:
                return
            if not self._check_budget():
                return
            self._reembed_owners(owners)
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("DELETE FROM embed_pending WHERE owner_kind=? AND owner_id=?", owners)
            conn.execute("COMMIT")
            self._maybe_checkpoint()

    def _reembed_owners(self, owners: list[tuple[str, str]]) -> None:
        """Drop existing chunks for these owners, then re-embed their current text."""
        conn = self.conn
        for kind, oid in owners:
            if kind == "message":
                chat_id, shard, local_id = oid.rsplit(":", 2)
                rows = self.conn.execute(
                    f"SELECT {self.MESSAGE_COLS} FROM messages m LEFT JOIN chats c ON c.chat_id=m.chat_id "
                    f"WHERE m.chat_id=? AND m.db_shard=? AND m.local_id=?",
                    (chat_id, int(shard), int(local_id))).fetchall()
                payload = self._rows_to_payload(rows)
            elif kind == "file":
                rows = self.conn.execute(
                    "SELECT ft.attachment_id, ft.text, a.file_name, a.kind, a.chat_id, a.msg_time, "
                    "c.display_name AS chat_name FROM file_texts ft "
                    "LEFT JOIN attachments a ON a.attachment_id=ft.attachment_id "
                    "LEFT JOIN chats c ON c.chat_id=a.chat_id WHERE ft.attachment_id=?",
                    (int(oid),)).fetchall()
                payload = []
                for r in rows:
                    body = _clean(r["text"])
                    if len(body) < 20:
                        continue
                    text = (f"文件：{_clean(r['file_name']) or oid}；类型：{r['kind']}；"
                            + (f"会话：{r['chat_name']}；" if r["chat_name"] else "") + "正文：" + body)
                    payload.append((str(r["attachment_id"]), text, r["chat_id"], r["msg_time"], body))
            else:
                continue
            if not payload:
                continue
            old_ids = [r[0] for r in conn.execute(
                "SELECT chunk_id FROM chunks WHERE model=? AND owner_kind=? AND owner_id=?",
                (self.model_name, kind, oid))]
            if old_ids:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM chunks WHERE model=? AND owner_kind=? AND owner_id=?",
                             (self.model_name, kind, oid))
                conn.execute("COMMIT")
            self.opts.dedupe = False       # force re-embed even though we just deleted
            try:
                self._embed_rows(kind, payload)
            finally:
                self.opts.dedupe = True

    def _backfill_months(self) -> list[tuple[int, int]]:
        """All months older than the L1 window, newest first."""
        row = self.conn.execute("SELECT min(create_time), max(create_time) FROM messages WHERE create_time IS NOT NULL").fetchone()
        if not row or not row[0]:
            return []
        start = self._window_start()
        oldest = int(row[0])
        out: list[tuple[int, int]] = []
        cursor = start
        while cursor > oldest:
            m_end = cursor
            m_start = cursor - 30 * DAY
            out.append((m_start, m_end))
            cursor = m_start
        return out

    def _phase_window_month(self, m0: int, m1: int, month_key: str) -> int:
        """Window-chunk one older month. Unlike _run_message_job this keeps the 3-5x
        window compression: one vector per 5-10 min stretch instead of per message."""
        from .chunker import iter_windows
        done = 0
        names = {r["chat_id"]: (r["display_name"] or r["chat_id"])
                 for r in self.conn.execute("SELECT chat_id, display_name FROM chats")}
        rows = self.conn.execute(
            "SELECT chat_id, max(create_time) AS last FROM messages"
            " WHERE create_time >= ? AND create_time < ? GROUP BY chat_id ORDER BY last DESC",
            (m0, m1)).fetchall()
        chats = [(r["chat_id"], int(r["last"] or 0)) for r in rows]
        if int(self.opts.shards or 1) > 1:
            n = int(self.opts.shards)
            chats = [c for i, c in enumerate(chats) if i % n == int(self.opts.shard)]
        rconn = self._read_conn()
        t0 = time.time()
        for chat_id, last in chats:
            if not self._check_budget():
                return done
            ckey = "winm:%s:%s" % (month_key, chat_id)
            if self.get_state(ckey) == str(last):
                continue
            data = rconn.execute(
                "SELECT m.chat_id, m.db_shard, m.local_id, m.create_time, m.base_type,"
                " m.appmsg_type, m.is_sender, m.sender_name, m.sender_username, m.content"
                " FROM messages m WHERE m.chat_id=? AND m.create_time>=? AND m.create_time<?"
                " ORDER BY m.create_time, m.local_id", (chat_id, m0, m1)).fetchall()
            batch: list[dict[str, Any]] = []
            for w in iter_windows((dict(r) for r in data), names):
                batch.append(w)
                if len(batch) >= self.pool_size:
                    done += self._embed_windows(batch)
                    batch = []
                    self.live("windows", done, t0)
                    if not self._check_budget():
                        return done
            if batch:
                done += self._embed_windows(batch)
            self.set_state(ckey, str(last))
        if not self.opts.quiet:
            print(f"[backfill] {month_key}: {done} windows from {len(chats)} chats "
                  f"in {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
        return done

    def _phase_backfill(self) -> None:
        months = self._backfill_months()
        if not months:
            return
        for m0, m1 in months:
            if not self._check_budget():
                return
            month_key = datetime.fromtimestamp(m0).strftime("%Y-%m")
            if self.get_state("winm_done:" + month_key) == "1":
                continue
            self._phase_window_month(m0, m1, month_key)
            if self.stats["interrupted"]:
                return
            self.set_state("winm_done:" + month_key, "1")
            done_n = int(self.get_state("backfill_done_months", "0") or 0) + 1
            self.set_state("backfill_done_months", str(done_n))

    # -- public entry ------------------------------------------------------
    def status(self) -> dict[str, Any]:
        self._connect()
        self.ensure_schema()
        conn = self.conn
        chunks_total = int(conn.execute("SELECT count(*) FROM chunks WHERE model=?", (self.model_name,)).fetchone()[0])
        # Always live numbers here: status is the writer's own report and the
        # source for coverage.json, so a 45 s read cache must not leak into it.
        cov = _live_coverage_counts(conn, self.model_name)
        msg_done = cov["covered_messages"]
        file_done = int(conn.execute(
            "SELECT count(DISTINCT owner_id) FROM chunks WHERE model=? AND owner_kind='file'",
            (self.model_name,)).fetchone()[0])
        msgs_total = int(conn.execute("SELECT count(*) FROM messages").fetchone()[0])
        files_total = int(conn.execute("SELECT count(*) FROM file_texts").fetchone()[0])
        # the reported bucket may differ from --months (we report the widest finished
        # bucket), so denominator and numerator must use the SAME bucket start
        _ = self._window_start()
        # placeholder/system traffic never gets a vector, so the honest denominator is
        # the non-noise message count persisted by the windows phase
        bases: dict[int, dict[str, Any]] = {}
        for key, value in conn.execute("SELECT key, value FROM embed_state WHERE key LIKE 'winbase:%'"):
            try:
                bases[int(str(key).split(":")[1])] = json.loads(value or "{}")
            except (ValueError, IndexError):
                continue
        done_buckets = {b for b, d in bases.items() if d.get("done")}
        # report the bucket the caller asked for when it has any progress (it is
        # usually the run in flight); only fall back to a finished bucket otherwise
        bucket = int(self.opts.months or 0)
        if not bucket:
            bucket = max(done_buckets) if done_buckets else 0
        if bucket not in bases and done_buckets:
            bucket = max(done_buckets)
        bucket_start = int(time.time() - bucket * MONTH_DAYS * DAY) if bucket else 0
        win_total = int(conn.execute("SELECT count(*) FROM messages WHERE create_time >= ?",
                                     (bucket_start,)).fetchone()[0])
        win_done = int(conn.execute(
            "SELECT count(DISTINCT chat_id || ':' || db_shard || ':' || local_id)"
            " FROM chunk_members WHERE create_time >= ?", (bucket_start,)).fetchone()[0])
        winbase = bases.get(bucket, {})
        win_scanned = int(winbase.get("scanned", 0) or 0)
        win_noise = int(winbase.get("noise", 0) or 0)
        win_denom = win_scanned - win_noise
        if not winbase.get("done") or not win_denom:
            # unfinished bucket: scanned/noise only cover the chats processed so far,
            # so compare against every message inside the window instead
            win_denom = win_total
        pending = self._pending_count()
        # prefer the rate published by the run that is happening right now; the old
        # last_rate was only written when a job ended, so a long job looked stalled
        try:
            live = json.loads(self.get_state("live") or "{}")
        except ValueError:
            live = {}
        live_fresh = bool(live) and int(live.get("t", 0) or 0) >= int(time.time()) - 600
        rate = float(live.get("rate") or 0) if live_fresh else 0.0
        if not rate:
            rate = float(self.get_state("last_rate", "0") or 0)
        remaining = max(msgs_total - msg_done, 0)
        eta_minutes = None
        if rate > 0:
            if live_fresh and live.get("unit") == "windows" and winbase.get("windows"):
                # windows are the unit being produced, so ETA must not divide messages
                avg_win = max(float(winbase.get("members", 0)) / float(winbase["windows"]), 1.0)
                eta_minutes = round((max(win_total - win_done, 0) / avg_win) / rate / 60, 1)
            else:
                eta_minutes = round(remaining / rate / 60, 1)
        store_n = self.store.count()
        result = {
            "model": self.model_name,
            "dim": self.dim,
            "store": str(self.store.root),
            "chunks": chunks_total,
            "vectors": store_n,
            "messages_total": msgs_total,
            "covered_messages": msg_done,          # messages reachable by semantic search
            "messages_embedded": msg_done,         # legacy alias, same number
            "coverage_pct": round(100 * msg_done / msgs_total, 2) if msgs_total else 0.0,
            "window_members_distinct": cov.get("window_members_distinct", 0),
            "message_chunks_distinct": cov.get("message_chunks_distinct", 0),
            "window_months": bucket or self.opts.months,
            "window_total": win_total,
            "window_scanned": win_scanned,
            "window_noise": win_noise,
            "window_embedded": win_done,
            "window_bucket_done": bool(winbase.get("done")),
            "buckets": {str(b): {"scanned": int(d.get("scanned", 0) or 0),
                                 "noise": int(d.get("noise", 0) or 0),
                                 "windows": int(d.get("windows", 0) or 0),
                                 "done": bool(d.get("done"))}
                        for b, d in sorted(bases.items())},
            "window_coverage_pct": round(100 * win_done / win_denom, 2) if win_denom else 0.0,
            "file_texts_total": files_total,
            "file_texts_embedded": file_done,
            "pending": pending,
            "last_rate_per_sec": rate,
            "rate_source": "live" if live_fresh else ("last_run" if rate else None),
            "live_phase": live.get("phase") if live_fresh else None,
            "eta_minutes": eta_minutes,
            "backfill_done_months": int(self.get_state("backfill_done_months", "0") or 0),
            "cursors": {r[0][7:]: r[1] for r in conn.execute(
                "SELECT key, value FROM embed_state WHERE key LIKE 'cursor:%' ORDER BY key")},
            "watermark": int(self.get_state("watermark", "0") or 0),
            "windows": int(self.conn.execute(
                "SELECT count(*) FROM chunks WHERE owner_kind='window' AND model=?",
                (self.model_name,)).fetchone()[0]),
            "window_members": int(self.conn.execute(
                "SELECT count(DISTINCT chat_id || ':' || db_shard || ':' || local_id)"
                " FROM chunk_members").fetchone()[0]) if self._has_members() else 0,
            "max_chunk_id": int(conn.execute("SELECT max(chunk_id) FROM chunks").fetchone()[0] or 0),
            "updated_at": self.get_state("updated_at"),
        }
        # readers (wca search / web UI) never recount the 2M-row tables:
        # they read this snapshot instead (see load_coverage_snapshot)
        save_coverage_snapshot(self.cfg, self.model_name, result)
        return result

    def _chunk_id_set(self) -> set[int]:
        return {int(r[0]) for r in self.conn.execute(
            "SELECT chunk_id FROM chunks WHERE model=?", (self.model_name,))}

    def compact(self) -> dict[str, Any]:
        """Repair vectors that never got a chunk row (run killed between append and commit).

        Compaction rewrites vectors.f32/ids.i64, so any baked-in Flat/HNSW snapshot
        is invalidated.  When an HNSW snapshot existed it is rebuilt here from the
        compacted vectors (configurable with WCA_COMPACT_REBUILD_HNSW=0) so a
        maintenance pass never silently strips semantic search back to Flat.
        """
        self._connect()
        self.ensure_schema()
        valid = self._chunk_id_set()
        had_hnsw = self.store.hnsw_path.is_file()
        hnsw_meta: dict[str, Any] = {}
        if had_hnsw:
            try:
                hnsw_meta = json.loads(self.store.hnsw_meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                hnsw_meta = {}
        kept, dropped = self.store.compact(valid)
        self.store.index = None
        hnsw_rebuilt = False
        if kept > 0:
            self.store.load_index()
            self.store.save_faiss()
            rebuild_hnsw = str(os.environ.get("WCA_COMPACT_REBUILD_HNSW", "1")).strip().lower() \
                not in ("0", "false", "no", "off")
            if had_hnsw and rebuild_hnsw:
                try:
                    build_hnsw_for_store(
                        self.store,
                        m=max(4, int(hnsw_meta.get("m") or 16)),
                        ef_construction=max(16, int(hnsw_meta.get("ef_construction") or 100)),
                        threads=int(getattr(getattr(self.cfg, "model", None), "threads", 0) or 0),
                        progress=False,
                    )
                    hnsw_rebuilt = self.store.hnsw_path.is_file()
                except Exception as exc:  # noqa: BLE001 - Flat remains usable
                    print(f"[warn] hnsw rebuild after compact failed: {exc}",
                          file=sys.stderr, flush=True)
                    for path in (self.store.hnsw_path, self.store.hnsw_meta_path):
                        try:
                            if path.exists():
                                path.unlink()
                        except OSError:
                            pass
        self.store.write_meta({
            "faiss_count": self.store.count() if kept > 0 and self.store.index_path.is_file() else 0,
            "hnsw_count": self.store.count() if hnsw_rebuilt else 0,
            "hnsw_preserved": bool(hnsw_rebuilt),
        })
        self.stats["compacted"] = True
        return {"chunks": len(valid), "vectors_kept": kept, "vectors_dropped": dropped,
                "hnsw_preserved": bool(had_hnsw and hnsw_rebuilt),
                "store": str(self.store.root)}

    def _repair_if_needed(self) -> None:
        """Compact orphan vectors only past a threshold and a fraction of the store.

        Routine runs must never rewrite the whole ~1.8 GB vector pair or drop the
        HNSW snapshot: orphan vectors are harmless (search hydration drops unknown
        chunk ids).  Window chunking is append-only now, so normal embedding adds
        no orphans at all; only a killed run between the fsync'd append and the
        chunk commit can leak a handful.  Auto-compaction therefore waits until
        both an absolute floor (WCA_COMPACT_ORPHANS, default 50000) and a ratio
        (WCA_COMPACT_ORPHANS_RATIO, default 5%) are exceeded.  `wca embed --compact`
        remains the explicit maintenance path and always compacts.
        """
        if self.shards > 1:
            return
        rows = int(self.conn.execute("SELECT count(*) FROM chunks WHERE model=?",
                                     (self.model_name,)).fetchone()[0])
        n = self.store.count()
        if n > rows:
            orphans = n - rows
            try:
                limit = max(1, int(os.environ.get("WCA_COMPACT_ORPHANS", "50000") or 50000))
            except ValueError:
                limit = 50000
            try:
                ratio = max(0.0, float(os.environ.get("WCA_COMPACT_ORPHANS_RATIO", "0.05") or 0.05))
            except ValueError:
                ratio = 0.05
            auto = orphans >= limit and (rows <= 0 or orphans >= rows * ratio)
            if self.opts.compact or auto:
                print(f"[repair] {orphans} orphan vector(s) (vectors={n}, chunks={rows}, "
                      f"threshold={limit}/{ratio:.0%}); compacting",
                      file=sys.stderr, flush=True)
                self.compact()
            elif not self.opts.quiet:
                print(f"[repair] {orphans} orphan vector(s) below threshold {limit}/"
                      f"{ratio:.0%}; leaving for explicit --compact", file=sys.stderr, flush=True)

    def run(self) -> dict[str, Any]:
        self._connect()
        self.ensure_schema()
        if self.opts.rebuild:
            self._reset()
        self._repair_if_needed()
        self.next_id = int(self.get_state(self.id_key, str(self.id_start)) or self.id_start)

        snap = self._snapshot()
        snap_raw = json.dumps(list(snap))
        prev_snap = self.get_state("snapshot")
        pending = self._pending_count()
        # new_tail deliberately keeps no cursor (it is bounded by the watermark), so it
        # must not be part of the "everything finished" test.
        raw_base = self.get_state("winbase:%d" % int(self.opts.months or 0))
        try:
            bucket_done = bool(json.loads(raw_base or "{}").get("done"))
        except ValueError:
            bucket_done = False
        all_done = (self._cursor_done("windows") and self._cursor_done("links")
                    and self._cursor_done("files") and bucket_done)
        if not self.opts.rebuild and not self.opts.backfill and not self.opts.since \
                and prev_snap == snap_raw and all_done and pending == 0:
            stats = {"skipped": "no new data since last run", "snapshot": list(snap),
                     "chunks": 0, "rows_embedded": 0,
                     "status": self.status()}
            return stats

        self.store.read_meta()
        faiss_threshold = self._faiss_snapshot_threshold()
        try:
            if pending and self.shards == 1:
                self._phase_pending()
            if not self.opts.backfill:
                self._phase_windows()
                # links/files are cheap and share one cursor, so a sharded pass leaves
                # them to a normal single-process run afterwards
                if not self.stats["interrupted"] and self.shards == 1:
                    self._phase_links()
            if not self.stats["interrupted"] and self.shards == 1:
                self._phase_files()
            if not self.stats["interrupted"] and self.opts.backfill:
                self._phase_backfill()
        finally:
            self.store.write_meta({"next_id": self.next_id})
            # Persist the FlatIP snapshot only when asked (--rebuild/--compact) or
            # when the appended tail reached its threshold.  The query path serves
            # snapshot + tail exactly, so an incremental run no longer rewrites
            # ~850 MB after every batch.
            try:
                n_vec = self.store.count()
                snap_n = self.store.snapshot_count()
                need_snap = bool(self.opts.rebuild)
                if snap_n is None:
                    need_snap = n_vec > 0 or need_snap
                elif n_vec - snap_n >= faiss_threshold:
                    need_snap = True
                if need_snap and n_vec > 0 and (self.stats["chunks"] > 0 or self.opts.rebuild):
                    self.store.load_index()
                    self.store.save_faiss()
                elif not (self.opts.quiet):
                    if snap_n is not None and n_vec != snap_n:
                        print(f"[index] snapshot has {snap_n} rows, store {n_vec} "
                              f"(tail {n_vec - snap_n}/{faiss_threshold}); deferring flat rebuild",
                              file=sys.stderr, flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] could not write index.faiss: {exc}", file=sys.stderr)
            secs = time.time() - self.t_start
            if not self.stats["interrupted"]:
                self.set_state("snapshot", snap_raw)
            self.set_state("store", str(self.store.root))
            self.set_state("updated_at", datetime.now().isoformat(timespec="seconds"))
            self.set_state("last_rate", f"{self.stats['rows_embedded'] / secs:.2f}" if secs else "0")
            self.stats["secs"] = round(secs, 1)
            self.stats["store"] = str(self.store.root)
            self.stats["vectors"] = self.store.count()
            try:
                self.refresh_coverage_snapshot()
            except Exception:  # noqa: BLE001 - never fail a run for stats
                pass
            self.stats["status"] = self.status()

        return self.stats


# ----------------------------------------------------------------- retrieval API
class SemanticMeta:
    """Compact mmap-sidecar for chunks/chunk_members (turns 20-40ms random
    SQLite page reads on the first semantic query into ~0.2ms array lookups)."""

    def __init__(self, root: Path):
        self.root = root
        meta_path = root / "semmeta" / "meta.json"
        if not meta_path.is_file():
            raise FileNotFoundError("semantic metadata sidecar missing")
        self.meta = json.loads(meta_path.read_text(encoding="utf-8"))
        d = root / "semmeta"
        self.lookup = np.load(d / "chunk_lookup.npy", mmap_mode="r")
        self.chunk_ids = np.load(d / "chunk_ids.npy", mmap_mode="r")
        self.kind = np.load(d / "kind.npy", mmap_mode="r")
        self.chat_idx = np.load(d / "chat_idx.npy", mmap_mode="r")
        self.seq = np.load(d / "seq.npy", mmap_mode="r")
        self.create_time = np.load(d / "create_time.npy", mmap_mode="r")
        self.owner_off = np.load(d / "owner_off.npy", mmap_mode="r")
        self.owner_len = np.load(d / "owner_len.npy", mmap_mode="r")
        self.member_off = np.load(d / "member_off.npy", mmap_mode="r")
        self.m_chat_idx = np.load(d / "m_chat_idx.npy", mmap_mode="r")
        self.m_shard = np.load(d / "m_shard.npy", mmap_mode="r")
        self.m_local = np.load(d / "m_local.npy", mmap_mode="r")
        self.chats = json.loads((d / "chats.json").read_text(encoding="utf-8"))
        self.owner_blob = (d / "owner_blob.bin").read_bytes()
        self.chunk_count = int(self.meta.get("chunks") or 0)

    def valid_for(self, chunks_count: int) -> bool:
        return chunks_count == self.chunk_count and len(self.chunk_ids) == chunks_count

    def row_index(self, chunk_id: int) -> int:
        cid = int(chunk_id)
        if cid < 0 or cid >= len(self.lookup):
            return -1
        return int(self.lookup[cid])

    def owner_of(self, ridx: int) -> str:
        off = int(self.owner_off[ridx])
        ln = int(self.owner_len[ridx])
        if ln <= 0:
            return ""
        return self.owner_blob[off:off + ln].decode("utf-8", "replace")

    def chat_of(self, ridx: int) -> str:
        i = int(self.chat_idx[ridx])
        if 0 <= i < len(self.chats):
            return self.chats[i]
        return ""

    def chunk_row(self, chunk_id: int) -> dict[str, Any] | None:
        ridx = self.row_index(chunk_id)
        if ridx < 0:
            return None
        kinds = ("message", "window", "file")
        k = int(self.kind[ridx])
        return {
            "chunk_id": int(self.chunk_ids[ridx]),
            "owner_kind": kinds[k] if 0 <= k < 3 else "file",
            "owner_id": self.owner_of(ridx) if k == 0 else "",
            "seq": int(self.seq[ridx]),
            "chat_id": self.chat_of(ridx),
            "create_time": int(self.create_time[ridx]),
        }

    def members(self, chunk_id: int) -> list[dict[str, Any]]:
        ridx = self.row_index(chunk_id)
        if ridx < 0:
            return []
        a = int(self.member_off[ridx])
        b = int(self.member_off[ridx + 1])
        out = []
        for i in range(a, b):
            ci = int(self.m_chat_idx[i])
            out.append({
                "chat_id": self.chats[ci] if 0 <= ci < len(self.chats) else "",
                "db_shard": int(self.m_shard[i]),
                "local_id": int(self.m_local[i]),
            })
        return out


def build_semantic_meta(cfg: Any) -> dict[str, Any]:
    """Build semmeta/ from chunks + chunk_members for instant semantic hydration."""
    t0 = time.time()
    root = Path(cfg.paths.work_dir) / "vectors" / slugify(cfg.model.embed_model)
    d = root / "semmeta"
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{cfg.paths.assets_db}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        chunk_rows = conn.execute(
            "SELECT chunk_id, owner_kind, owner_id, seq, chat_id, create_time "
            "FROM chunks ORDER BY chunk_id").fetchall()
        chunks = len(chunk_rows)
        if chunks <= 0:
            return {"ok": False, "error": "no chunks"}
        chat_map: dict[str, int] = {}
        chats: list[str] = []
        def cidx(cid: str | None) -> int:
            cid = str(cid or "")
            i = chat_map.get(cid)
            if i is None:
                i = len(chats)
                chat_map[cid] = i
                chats.append(cid)
            return i
        chunk_ids = np.empty(chunks, dtype=np.uint32)
        kinds = np.empty(chunks, dtype=np.uint8)
        chat_idxs = np.empty(chunks, dtype=np.uint32)
        seqs = np.empty(chunks, dtype=np.int32)
        times = np.empty(chunks, dtype=np.int64)
        owner_off = np.empty(chunks, dtype=np.uint64)
        owner_len = np.empty(chunks, dtype=np.uint32)
        owner_parts: list[bytes] = []
        owner_total = 0
        max_cid = 0
        kind_code = {"message": 0, "window": 1, "file": 2}
        for i, r in enumerate(chunk_rows):
            cid = int(r["chunk_id"])
            if cid > max_cid:
                max_cid = cid
            chunk_ids[i] = cid
            k = kind_code.get(str(r["owner_kind"]), 2)
            kinds[i] = k
            chat_idxs[i] = cidx(r["chat_id"])
            seqs[i] = int(r["seq"] or 0)
            times[i] = int(r["create_time"] or 0)
            if k == 0:
                b = str(r["owner_id"] or "").encode("utf-8")
                owner_off[i] = owner_total
                owner_len[i] = len(b)
                owner_parts.append(b)
                owner_total += len(b)
            else:
                owner_off[i] = owner_total
                owner_len[i] = 0
        count_by_cid = dict(conn.execute(
            "SELECT chunk_id, count(*) FROM chunk_members GROUP BY chunk_id").fetchall())
        member_off = np.zeros(chunks + 1, dtype=np.uint64)
        total_members = 0
        for i, cid in enumerate(chunk_ids):
            member_off[i] = total_members
            total_members += int(count_by_cid.get(int(cid), 0))
        member_off[chunks] = total_members
        m_chat_idx = np.empty(total_members, dtype=np.uint32)
        m_shard = np.empty(total_members, dtype=np.uint8)
        m_local = np.empty(total_members, dtype=np.int64)
        # dense chunk lookup
        lookup = np.full(max_cid + 1, -1, dtype=np.int32)
        lookup[chunk_ids.astype(np.int64)] = np.arange(chunks, dtype=np.int32)
        cur = {int(cid): i for i, cid in enumerate(chunk_ids)}
        pos = 0
        for r in conn.execute(
                "SELECT chunk_id, chat_id, db_shard, local_id FROM chunk_members "
                "ORDER BY chunk_id, create_time, local_id"):
            ci = int(r["chunk_id"])
            if ci not in cur:
                continue
            m_chat_idx[pos] = cidx(r["chat_id"])
            m_shard[pos] = int(r["db_shard"] or 0) & 0xFF
            m_local[pos] = int(r["local_id"] or 0)
            pos += 1
        if pos != total_members:
            m_chat_idx = np.resize(m_chat_idx, pos)
            m_shard = np.resize(m_shard, pos)
            m_local = np.resize(m_local, pos)
            member_off[chunks] = pos
        # save atomically enough for practical purposes (files replaced last is meta.json)
        np.save(d / "chunk_lookup.npy", lookup)
        np.save(d / "chunk_ids.npy", chunk_ids)
        np.save(d / "kind.npy", kinds)
        np.save(d / "chat_idx.npy", chat_idxs)
        np.save(d / "seq.npy", seqs)
        np.save(d / "create_time.npy", times)
        np.save(d / "owner_off.npy", owner_off)
        np.save(d / "owner_len.npy", owner_len)
        (d / "owner_blob.bin").write_bytes(b"".join(owner_parts))
        np.save(d / "member_off.npy", member_off)
        np.save(d / "m_chat_idx.npy", m_chat_idx)
        np.save(d / "m_shard.npy", m_shard)
        np.save(d / "m_local.npy", m_local)
        (d / "chats.json").write_text(json.dumps(chats, ensure_ascii=False), encoding="utf-8")
        payload = {"ok": True, "chunks": chunks, "max_chunk_id": max_cid,
                   "members": int(pos), "chats": len(chats),
                   "seconds": round(time.time() - t0, 2)}
        (d / "meta.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return payload
    finally:
        conn.close()


class SemanticIndex:
    """Query-side helper used by wca.search and scripts/eval_queries.py."""

    def __init__(self, cfg: Any, model_name: str | None = None):
        self.cfg = cfg
        self.model_name = model_name or cfg.model.embed_model
        self.dim = int(cfg.model.embed_dim)
        self.slug = slugify(self.model_name)
        self.store = VectorStore(Path(cfg.paths.work_dir) / "vectors" / self.slug, self.dim, self.model_name)
        # two-process runs write to per-shard stores and are merged at query time
        shard_root = self.store.root
        # the single-process store stays searchable even after a sharded run added dirs
        self.stores = [self.store] + [VectorStore(p, self.dim, self.model_name)
                                      for p in sorted(shard_root.glob("shard*")) if p.is_dir()]
        self._model_obj: EmbeddingModel | None = None
        self._local = threading.local()
        self._qvec_cache: "OrderedDict[str, Any]" = OrderedDict()
        self._qvec_cache_max = 128
        self._qvec_lock = threading.Lock()
        self._sem_meta: SemanticMeta | None = None
        self._sem_meta_checked = False

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(f"file:{self.cfg.paths.assets_db}?mode=ro", uri=True, timeout=60)
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def model(self) -> EmbeddingModel:
        if self._model_obj is None:
            cache_dir, int8_dir = model_dirs(self.cfg.paths.work_dir)
            threads = int(getattr(self.cfg.model, "threads", 0) or 0)
            self._model_obj = EmbeddingModel(
                self.model_name, self.dim, cache_dir,
                threads=threads, hf_endpoint=self.cfg.model.hf_endpoint,
                specific_model_path=(int8_dir if getattr(self.cfg.model, "use_int8", True) else None))
        return self._model_obj

    def semantic_meta(self) -> SemanticMeta | None:
        if self._sem_meta_checked:
            return self._sem_meta
        self._sem_meta_checked = True
        try:
            meta = SemanticMeta(self.store.root)
            try:
                cc = int(self.conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
            except sqlite3.Error:
                cc = meta.chunk_count
            if meta.valid_for(cc):
                self._sem_meta = meta
        except Exception:
            self._sem_meta = None
        return self._sem_meta

    def search(self, query: str, k: int = 10) -> list[dict[str, Any]]:
        stores = [s for s in self.stores if s.count() > 0]
        if not stores:
            return []
        with self._qvec_lock:
            qvec = self._qvec_cache.get(query)
            if qvec is not None:
                self._qvec_cache.move_to_end(query)
        if qvec is None:
            qvec = self.model().encode_queries([query])
            with self._qvec_lock:
                self._qvec_cache[query] = qvec
                while len(self._qvec_cache) > self._qvec_cache_max:
                    self._qvec_cache.popitem(last=False)
        # a sharded build keeps one faiss file per shard; merge by score before dedupe
        hits: list[tuple[float, int]] = []
        for store in stores:
            hres = store.search_hnsw(qvec, k * 3)
            if hres is not None:
                hs, hi = hres
                hits.extend((float(s), int(i)) for s, i in zip(hs, hi) if i >= 0)
                continue
            scores, ids = store.open_index().search(qvec, k * 3)
            hits.extend((float(s), int(i)) for s, i in zip(scores[0], ids[0]) if i >= 0)
        hits.sort(key=lambda x: -x[0])
        hits = hits[: k * 3]
        wanted = [cid for _, cid in hits]
        if not wanted:
            return []
        smeta = self.semantic_meta()
        if smeta is not None:
            rows = {}
            for cid in wanted:
                row = smeta.chunk_row(cid)
                if row is not None:
                    rows[cid] = row
        else:
            marks = ",".join("?" * len(wanted))
            rows = {int(r["chunk_id"]): dict(r) for r in self.conn.execute(
                f"SELECT chunk_id, owner_kind, owner_id, seq, chat_id, create_time FROM chunks "
                f"WHERE chunk_id IN ({marks})", wanted)}
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for score, cid in hits:
            cid = int(cid)
            row = rows.get(cid)
            if row is None:
                continue
            key = f"{row['owner_kind']}:{row.get('owner_id', '')}:{cid}"
            if key in seen:
                continue
            seen.add(key)
            item = {
                "score": round(float(score), 4),
                "chunk_id": cid,
                "owner_kind": row["owner_kind"],
                "owner_id": row.get("owner_id", ""),
                "seq": row.get("seq", 0),
                "chat_id": row.get("chat_id", ""),
                "create_time": row.get("create_time", 0),
            }
            if row["owner_kind"] == "message":
                parts = str(row.get("owner_id", "")).rsplit(":", 2)
                if len(parts) == 3:
                    item["chat_id"], item["db_shard"], item["local_id"] = parts[0], int(parts[1]), int(parts[2])
            out.append(item)
            if len(out) >= k:
                break
        return out

    def members(self, chunk_id: int) -> list[dict[str, Any]]:
        """Messages covered by a window chunk (chunk_members, t4 window chunking)."""
        try:
            has = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='chunk_members'").fetchone()
            if not has:
                return []
            rows = self.conn.execute(
                "SELECT chat_id, db_shard, local_id FROM chunk_members WHERE chunk_id=?"
                " ORDER BY create_time, local_id", (int(chunk_id),)).fetchall()
        except sqlite3.Error:
            return []
        return [dict(r) for r in rows]

    def members_bulk(self, chunk_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
        """Batch version of members(): one SQL query for every window chunk hit."""
        out: dict[int, list[dict[str, Any]]] = {}
        ids = sorted({int(c) for c in chunk_ids if c is not None})
        if not ids:
            return out
        smeta = self.semantic_meta()
        if smeta is not None:
            for cid in ids:
                ms = smeta.members(cid)
                if ms:
                    out[cid] = ms
            return out
        for start in range(0, len(ids), 200):
            part = ids[start:start + 200]
            marks = ",".join("?" * len(part))
            try:
                rows = self.conn.execute(
                    "SELECT chunk_id, chat_id, db_shard, local_id FROM chunk_members"
                    f" WHERE chunk_id IN ({marks}) ORDER BY chunk_id, create_time, local_id",
                    part).fetchall()
            except sqlite3.Error:
                continue
            for r in rows:
                cid = int(r["chunk_id"])
                out.setdefault(cid, []).append({
                    "chat_id": r["chat_id"], "db_shard": int(r["db_shard"]),
                    "local_id": int(r["local_id"]),
                })
            # Window chunks with no member rows (should not happen) are skipped.
        return out

    def coverage(self) -> dict[str, Any]:
        stats = None
        try:
            stats = coverage_from_snapshot(self.conn, self.cfg, self.model_name)
        except sqlite3.Error:
            stats = None
        if stats is None:
            stats = coverage_stats(self.conn, self.model_name)
        stats["messages_embedded"] = stats["covered_messages"]   # legacy alias
        return stats


# ------------------------------------------------------------ HNSW snapshot
def build_hnsw_for_store(store: VectorStore, *, m: int = 16, ef_construction: int = 100,
                         threads: int = 0, progress: bool = True) -> dict[str, Any]:
    """Build an approximate-nearest-neighbour HNSW snapshot from vectors.f32.

    Positions inserted into HNSW are sequential (0..n-1), matching ids.i64;
    search maps returned positions back to chunk ids.  Written atomically so
    queries keep using the flat snapshot until the build finishes.
    """
    import faiss
    store.ensure_aligned()
    n = store.count()
    if n <= 0:
        return {"ok": False, "error": "no vectors"}
    if threads:
        try:
            faiss.omp_set_num_threads(int(threads))
        except Exception:
            pass
    t0 = time.time()
    idx = faiss.IndexHNSWFlat(int(store.dim), int(m), faiss.METRIC_INNER_PRODUCT)
    try:
        idx.hnsw.efConstruction = int(ef_construction)
    except Exception:
        pass
    vecs = np.memmap(store.vec_path, dtype="float32", mode="r", shape=(n, int(store.dim)))
    block = 20000
    try:
        for start in range(0, n, block):
            end = min(n, start + block)
            idx.add(np.ascontiguousarray(vecs[start:end]))
            if progress and (start // block) % 4 == 0:
                print(f"[hnsw] added {end}/{n} ({end * 100.0 / n:.1f}%) in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
    finally:
        del vecs
    tmp = store.hnsw_path.with_suffix(".faiss.tmp")
    faiss.write_index(idx, str(tmp))
    os.replace(tmp, store.hnsw_path)
    VectorStore._HNSW_CACHE.pop(str(store.hnsw_path), None)
    meta = {
        "model": store.model, "dim": int(store.dim), "count": int(n),
        "m": int(m), "ef_construction": int(ef_construction),
        "ef_search": int(os.environ.get("WCA_HNSW_EF_SEARCH", "256") or 256),
        "built_at": int(time.time()), "seconds": round(time.time() - t0, 1),
    }
    try:
        tmp_meta = store.hnsw_meta_path.with_suffix(".json.tmp")
        tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_meta, store.hnsw_meta_path)
    except OSError:
        pass
    return {"ok": True, **meta, "bytes": store.hnsw_path.stat().st_size}


def build_hnsw(cfg: Any, *, m: int = 16, ef_construction: int = 100,
               threads: int = 0, progress: bool = True) -> list[dict[str, Any]]:
    """Build HNSW snapshots (plus the semantic metadata sidecar) for all stores."""
    idx = SemanticIndex(cfg)
    results = []
    for store in idx.stores:
        if store.count() > 0:
            try:
                results.append(build_hnsw_for_store(store, m=m, ef_construction=ef_construction,
                                                    threads=threads, progress=progress))
            except Exception as exc:
                results.append({"ok": False, "store": str(store.root),
                                "error": f"{type(exc).__name__}: {exc}"})
    try:
        build_semantic_meta(cfg)
    except Exception as exc:
        results.append({"ok": False, "step": "semmeta", "error": f"{type(exc).__name__}: {exc}"})
    return results


_HNSW_AUTOBUILD_THREAD: Any = None
_HNSW_AUTOBUILD_LOCK = None


def _hnsw_rebuild_threshold() -> int:
    try:
        return max(1, int(os.environ.get("WCA_HNSW_REBUILD_DELTA", "20000") or 20000))
    except ValueError:
        return 20000


def _hnsw_store_needs_build(store: VectorStore) -> bool:
    """Rebuild HNSW only when missing/stale or its tail reached the threshold.

    A small appended tail is served exactly by open_hnsw()/search_hnsw(), so an
    incremental embed run does not invalidate semantic search any more.
    """
    n = store.count()
    if n <= 0:
        return False
    if not store.hnsw_path.is_file():
        return True
    try:
        meta = json.loads(store.hnsw_meta_path.read_text(encoding="utf-8"))
        base_n = int(meta.get("count") or 0)
    except Exception:
        return True
    if base_n <= 0 or base_n > n:
        return True
    return (n - base_n) >= _hnsw_rebuild_threshold()


def _hnsw_needs_build(cfg: Any) -> bool:
    try:
        idx = SemanticIndex(cfg)
        stores = [s for s in idx.stores if s.count() > 0]
        if not stores:
            return False
        meta_path = idx.store.root / "semmeta" / "meta.json"
        if not meta_path.is_file():
            return True
        return any(_hnsw_store_needs_build(s) for s in stores)
    except Exception:
        return False


def maybe_build_hnsw_async(cfg: Any) -> bool:
    """Kick off a one-time background build of HNSW + semantic metadata.

    A fresh install keeping existing vectors gets the fast semantic path
    automatically; until it finishes, search transparently uses the exact flat
    snapshot.  Set WCA_HNSW_AUTOBUILD=0 to disable.
    """
    global _HNSW_AUTOBUILD_THREAD, _HNSW_AUTOBUILD_LOCK
    if str(os.environ.get("WCA_HNSW_AUTOBUILD", "1")).strip().lower() in ("0", "false", "no", "off"):
        return False
    if _HNSW_AUTOBUILD_LOCK is None:
        _HNSW_AUTOBUILD_LOCK = threading.Lock()
    with _HNSW_AUTOBUILD_LOCK:
        if _HNSW_AUTOBUILD_THREAD is not None and _HNSW_AUTOBUILD_THREAD.is_alive():
            return False
        if not _hnsw_needs_build(cfg):
            return False
        def work() -> None:
            try:
                build_semantic_meta(cfg)
                idx = SemanticIndex(cfg)
                threads = int(getattr(cfg.model, "threads", 0) or 0) or 8
                for store in idx.stores:
                    if store.count() <= 0:
                        continue
                    if _hnsw_store_needs_build(store):
                        build_hnsw_for_store(store, threads=threads, progress=False)
                print("[hnsw] background build complete", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[hnsw] background build failed: {exc}", flush=True)
        t = threading.Thread(target=work, name="wca-hnsw-build", daemon=True)
        _HNSW_AUTOBUILD_THREAD = t
        t.start()
        return True


_SEMANTIC_SHARED: dict[tuple[str, ...], SemanticIndex] = {}


def get_semantic_index(cfg: Any) -> SemanticIndex:
    """Process-wide SemanticIndex (reuses the SQLite connection + vector mmaps)."""
    key = (
        str(getattr(cfg.paths, "assets_db", "")),
        str(getattr(cfg.paths, "work_dir", "")),
        str(getattr(cfg.model, "embed_model", "")),
    )
    idx = _SEMANTIC_SHARED.get(key)
    if idx is None:
        idx = SemanticIndex(cfg)
        _SEMANTIC_SHARED[key] = idx
    return idx
