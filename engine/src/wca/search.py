"""Hybrid retrieval over assets.db: FTS5(BM25) + optional local vector search.

Contract (docs/SPEC.md section 7):
* FTS is always available - messages_fts is maintained by wca sync and holds
  jieba-tokenised text for every message. It is the fallback for every mode.
* The semantic layer is optional and grows over time (wca embed). When it has no
  chunks yet, --mode auto degrades to keyword search and reports
  "semantic": {"available": false} so callers can show coverage.
* Fusion uses Reciprocal Rank Fusion (RRF, k=60) so the two rankers never need a
  shared score scale. Every hit keeps its provenance (fts / vec / both).
* Pagination is offset/limit on the fused list; when both rankers run we pull
  offset+limit candidates from each one before fusing.

Row identity is (chat_id, db_shard, local_id); chat_id is TEXT (may contain
"@chatroom"), so nothing here may cast it to int.
"""
from __future__ import annotations

import datetime
import json
import re
import copy
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import html  # noqa: E402  (stdlib, kept beside the other imports)
import os
import math
import time
from collections import OrderedDict
import threading
from threading import Lock

RRF_K = 60
SNIPPET_BEFORE = 48
SNIPPET_AFTER = 72


@dataclass
class SearchOptions:
    query: str = ""
    mode: str = "auto"              # fts | hybrid | semantic | auto
    limit: int = 20
    offset: int = 0
    page: int | None = None
    chat: str | None = None          # exact chat_id, or display_name / chat_id substring
    after: int | None = None
    before: int | None = None
    base_type: int | None = None
    types: list[str] | None = None  # label or raw base_type values (see type_clause)
    sender: str | None = None
    context: int = 0                 # neighbouring messages per hit (0 = off)
    highlight: bool = True
    json: bool = False
    semantic_k: int = 0              # 0 -> 4 * (offset + limit)
    rrf_k: int = RRF_K
    w_fts: float = 1.0              # RRF weight, keyword ranker
    w_vec: float = 1.0              # RRF weight, vector ranker
    has_attachments: bool = False   # only messages with a linked attachment
    group_only: bool = False        # only group chats (<id>@chatroom)
    exts: list[str] | None = None   # attachment extension filter (pdf, xlsx, ...)
    min_size: int | None = None
    max_size: int | None = None
    db: str | None = None


_TOKEN_CACHE: "OrderedDict[str, list[str]]" = OrderedDict()
_TOKEN_CACHE_MAX = 1024
_CHAT_NAMES_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def fts_tokens(text: str) -> list[str]:
    """jieba tokens for the MATCH expression (messages_fts stores jieba output)."""
    text = (text or "").strip()
    if not text:
        return []
    cached = _TOKEN_CACHE.get(text)
    if cached is not None:
        _TOKEN_CACHE.move_to_end(text)
        return list(cached)
    try:
        import jieba
        toks = [t.strip() for t in jieba.lcut(text)]
    except Exception:                                    # pragma: no cover
        toks = re.split(r"[\s\W_]+", text)
    out: list[str] = []
    for t in toks:
        if not t or not re.search(r"\w", t):
            continue
        if t not in out:
            out.append(t)
    _TOKEN_CACHE[text] = list(out)
    while len(_TOKEN_CACHE) > _TOKEN_CACHE_MAX:
        _TOKEN_CACHE.popitem(last=False)
    return out


def match_expr(tokens: Sequence[str], op: str = "AND") -> str:
    quoted = ['"' + t.replace('"', '""') + '"' for t in tokens]
    return (" " + op + " ").join(quoted)


def type_clause(label: str | int) -> tuple[str, list[Any]]:
    """Map the UI type vocabulary (or a raw base_type) to a SQL fragment."""
    raw = str(label).strip().lower()
    if raw.isdigit():
        return "m.base_type = ?", [int(raw)]
    return {
        "text": ("m.base_type = 1", []),
        "image": ("m.base_type = 3", []),
        "voice": ("m.base_type = 34", []),
        "video": ("m.base_type = 43", []),
        "sticker": ("m.base_type = 47", []),
        "emoji": ("m.base_type = 47", []),
        "file": ("m.base_type = 49 AND m.appmsg_type = 6", []),
        "link": ("m.base_type = 49 AND m.appmsg_type = 5", []),
        "app": ("m.base_type = 49", []),
        "system": ("m.base_type = 10000", []),
        "other": ("m.base_type NOT IN (1, 3, 34, 43, 47, 49, 10000)", []),
    }.get(raw, ("1 = 1", []))

class Messenger:
    """Read-only accessor used by wca search and the local Web UI."""

    def __init__(self, cfg: Any, db_path: str | Path | None = None):
        self.cfg = cfg
        self.db_path = Path(db_path) if db_path else Path(cfg.paths.assets_db)
        self.conn = sqlite3.connect("file:" + str(self.db_path) + "?mode=ro", uri=True, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA query_only=1")
        self._names: dict[str, str] | None = None

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def has_table(self, name: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None

    def chat_names(self) -> dict[str, str]:
        if self._names is None:
            key = str(self.db_path)
            now = time.time()
            hit = _CHAT_NAMES_CACHE.get(key)
            if hit is not None and now - hit[0] < 30.0:
                self._names = hit[1]
                return self._names
            try:
                self._names = {r["chat_id"]: (r["display_name"] or r["chat_id"])
                               for r in self.conn.execute("SELECT chat_id, display_name FROM chats")}
            except sqlite3.Error:
                self._names = {}
            if self._names:
                _CHAT_NAMES_CACHE[key] = (now, self._names)
        return self._names

    def filters(self, opts: SearchOptions) -> tuple[str, list[Any]]:
        sql, params = "", []
        if opts.chat:
            if ("@" in opts.chat or opts.chat.startswith("wxid_")) and len(opts.chat) > 6:
                sql += " AND m.chat_id = ?"
                params.append(opts.chat)
            else:
                sql += (" AND m.chat_id IN (SELECT chat_id FROM chats"
                        " WHERE display_name LIKE ? OR chat_id LIKE ?)")
                params += ["%" + opts.chat + "%", "%" + opts.chat + "%"]
        if opts.after:
            sql += " AND m.create_time >= ?"
            params.append(int(opts.after))
        if opts.before:
            sql += " AND m.create_time <= ?"
            params.append(int(opts.before))
        if opts.base_type is not None:
            sql += " AND m.base_type = ?"
            params.append(int(opts.base_type))
        if opts.types:
            clauses, tparams = [], []
            for t in opts.types:
                clause, cp = type_clause(t)
                if clause and clause not in clauses:
                    clauses.append(clause)
                    tparams += cp
            if clauses:
                sql += " AND (" + " OR ".join(clauses) + ")"
                params += tparams
        if opts.sender:
            sql += " AND (m.sender_username = ? OR m.sender_name LIKE ?)"
            params += [opts.sender, "%" + opts.sender + "%"]
        if opts.group_only:
            sql += " AND m.chat_id LIKE '%@chatroom'"
        if opts.has_attachments or opts.exts or opts.min_size or opts.max_size:
            # attachments has no db_shard column and local_id repeats across the 10
            # message shards of one chat (SPEC 1.5), so joining on (chat_id,
            # local_id) alone links a text message to whatever file message
            # happens to share that local_id in another shard -- verifier repro:
            # 48364719524@chatroom shard9 local76 (text, base_type 1) matched the
            # xlsx owned by shard0 local76.  Until the column lands, prove
            # ownership from the message itself: base_type must be able to carry
            # that attachment kind, and a file name must appear in the rendered
            # text ("[文件] 媒老板-电梯框架点位.xlsx (23.8 KB)").
            if opts.exts and not (opts.has_attachments or opts.min_size or opts.max_size):
                # An extension only exists on a file message, and 49 is that
                # message type: rejecting the other types here costs nothing (the
                # joined message row is already in hand) and keeps the expensive
                # ownership check off ~90% of the OR hits.
                sql += " AND m.base_type = 49"
            sub = ["a.chat_id = m.chat_id", "a.local_id = m.local_id", "a.dup_of IS NULL",
                   "(CASE WHEN a.kind = 'file' THEN"
                   " (m.base_type = 49 AND (a.file_name IS NULL OR instr(m.content, a.file_name) > 0))"
                   " WHEN a.kind = 'image' THEN m.base_type = 3"
                   " WHEN a.kind = 'video' THEN m.base_type = 43"
                   " WHEN a.kind = 'voice' THEN m.base_type = 34"
                   " WHEN a.kind = 'emoji' THEN m.base_type = 47"
                   " ELSE m.base_type IN (3, 43, 49) END)"]
            extra: list[Any] = []
            if opts.exts:
                exts = [str(e).lower().lstrip(".") for e in opts.exts if str(e).strip()]
                if exts:
                    sub.append("lower(a.ext) IN (" + ",".join(["?"] * len(exts)) + ")")
                    extra += exts
            if opts.min_size:
                sub.append("a.size >= ?")
                extra.append(int(opts.min_size))
            if opts.max_size:
                sub.append("a.size <= ?")
                extra.append(int(opts.max_size))
            sql += " AND EXISTS (SELECT 1 FROM attachments a WHERE " + " AND ".join(sub) + ")"
            params += extra
        return sql, params

    COLS = ("m.chat_id, m.db_shard, m.local_id, m.create_time, m.base_type,"
            " m.appmsg_type, m.sender_name, m.sender_username, m.is_sender, m.content")

    def fts(self, opts: SearchOptions, tokens: Sequence[str], want: int):
        if not tokens or not self.has_table("messages_fts"):
            return [], "missing"
        filters, fparams = self.filters(opts)
        for op in ("AND", "OR"):
            # Cap every pass, AND included: an uncapped pass makes SQLite
            # materialise *all* hits, join them to messages (random reads on a
            # WITHOUT ROWID table) and only then sort - 1.9 s for a single token
            # that matches 20 k rows, for a page of 5 results.  Ranking inside
            # messages_fts first bounds the join at CANDIDATE_CAP rows.
            rows = self._fts_ranked(match_expr(tokens, op), filters, fparams, want,
                                    cap=CANDIDATE_CAP)
            if rows:
                return rows, op.lower()
        # Prefix pass: the query is tokenised at query time, the index was
        # tokenised when the message was synced, so a word like \u589e\u5458 can miss
        # both as one token and as AND/OR of its parts. "\u589e"* is an
        # index-backed prefix scan (milliseconds), unlike the LIKE fallback.
        expr = " ".join('"' + t.replace('"', '""') + '"*' for t in tokens[:6])
        if expr and expr != match_expr(tokens, "AND"):
            rows = self._fts_ranked(expr, filters, fparams, want, cap=CANDIDATE_CAP)
            if rows:
                return rows, "prefix"
        return [], "none"

    def _fts_ranked(self, expr: str, filters: str, fparams: list, want: int, cap: int = 0):
        """Top `want` FTS hits, joined to messages and filtered.

        Rank first, join second.  Ordering the *joined* scan by bm25 makes SQLite
        materialise and sort every hit and run the attachment-ownership check on
        each: 2.4 s of message random reads for a 27 k-hit OR pass, 1.9 s for a
        single token matching 20 k rows, 15 s for ext=pdf where only 8 messages
        match.  Ranking messages_fts alone is an index-side sort, so the join only
        touches a bounded row set: `want`*3 when there is nothing to filter,
        CANDIDATE_CAP when a filter can reject the top hits.
        """
        cols = self.COLS
        # No filters: we only need the top `want` hits, so rank inside
        # messages_fts and join that handful (`want` random reads instead of
        # 5 000).  With filters the filter can reject most of the top hits, so
        # rank CANDIDATE_CAP deep.  Either way the join is bounded and the sort
        # happens on the small fts-only row set.
        depth = int(cap or CANDIDATE_CAP) if filters else max(int(want) * 3, 30)
        sql = ("SELECT " + cols + ", f.rank AS rank FROM ("
               " SELECT chat_id, db_shard, local_id, bm25(messages_fts) AS rank"
               " FROM messages_fts WHERE messages_fts MATCH ?"
               " ORDER BY rank LIMIT ?) f JOIN messages m"
               " ON m.chat_id=f.chat_id AND m.db_shard=f.db_shard AND m.local_id=f.local_id"
               " WHERE 1=1" + filters + " ORDER BY f.rank LIMIT ?")
        args = [expr, depth] + list(fparams) + [int(want)]
        try:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]
        except sqlite3.OperationalError:
            return []

    def like(self, opts: SearchOptions, tokens: Sequence[str], want: int):
        """Last-resort substring search so short or odd queries still hit something."""
        terms = [t for t in tokens if t]
        if not terms:
            return []
        if not self._like_affordable():
            return []
        where = " AND ".join(["m.content LIKE ?"] * len(terms))
        filters, fparams = self.filters(opts)
        sql = ("SELECT " + self.COLS + ", NULL AS rank FROM messages m WHERE "
               + where + filters + " ORDER BY m.create_time DESC LIMIT ?")
        params = ["%" + t + "%" for t in terms] + fparams + [int(want)]
        try:
            return [dict(r) for r in self.conn.execute(sql, params)]
        except sqlite3.Error:
            return []

    def _like_affordable(self) -> bool:
        """LIKE %term% cannot use an index: on the real 2.05 M-row table a single
        call costs ~74 s, which made the whole search look hung. It stays the safety
        net for small databases (fixtures, tests) and can be forced with
        WCA_LIKE_FALLBACK=1.

        Only consulted when FTS (AND, OR, prefix) found nothing, so this count() is a
        cold path that runs at most once per process.
        """
        if str(os.environ.get("WCA_LIKE_FALLBACK", "")).strip() in ("1", "true", "yes"):
            return True
        # file size instead of count(*): counting 2.05 M rows costs 1.5 s and
        # this check runs on the very path that is already slow.  Measure the
        # database actually being searched: wca search --db / the Web UI can point
        # at a fixture copy while cfg.paths.assets_db is the 4 GB real index.
        try:
            size = Path(self.db_path).stat().st_size
        except OSError:
            return False
        return size <= LIKE_ROW_LIMIT

    def semantic(self, opts: SearchOptions, want: int):
        info: dict[str, Any] = {"available": False}
        try:
            from .embed import get_semantic_index
            idx = get_semantic_index(self.cfg)
            if idx.store.count() == 0:
                info["reason"] = "no vectors yet (run: wca embed)"
                return [], info
            hits = idx.search(opts.query, k=want)
        except Exception as exc:                          # pragma: no cover - optional layer
            info["reason"] = type(exc).__name__ + ": " + str(exc)
            return [], info
        out: list[dict[str, Any]] = []
        cov = idx.coverage()
        window_ids = [int(h["chunk_id"]) for h in hits if h.get("owner_kind") == "window"]
        members_map = idx.members_bulk(window_ids) if window_ids else {}
        for h in hits:
            kind = h.get("owner_kind")
            if kind == "message":
                parts = str(h.get("owner_id", "")).rsplit(":", 2)
                if len(parts) != 3:
                    continue
                out.append({"chat_id": parts[0], "db_shard": int(parts[1]),
                            "local_id": int(parts[2]), "score": h["score"],
                            "chunk_id": int(h["chunk_id"]), "owner_kind": "message"})
            elif kind == "window":
                for m in members_map.get(int(h["chunk_id"]), []) or []:
                    out.append({**m, "score": h["score"],
                                "chunk_id": int(h["chunk_id"]), "owner_kind": "window"})
        info.update({"available": bool(out), "engine": idx.model_name,
                     "chunks": idx.store.count(), **cov})
        return out, info

    def restrict_keys(self, keys, opts: "SearchOptions") -> set[tuple[str, int, int]]:
        """SQL-side filter for rows that never went through SQL (vector hits).

        row_matches() can judge time / type / sender on the hydrated row, but
        --has-attachments / --ext / --min-size / --max-size live only in the
        attachments table, so those need one more query.  The candidate window
        is bounded (a few hundred rows) and messages is WITHOUT ROWID on the
        (chat_id, db_shard, local_id) triple, so a row-value IN is cheapest.
        """
        uniq: list[tuple[str, int, int]] = []
        seen: set[tuple[str, int, int]] = set()
        for k in keys:
            t = (str(k[0]), int(k[1]), int(k[2]))
            if t not in seen:
                seen.add(t)
                uniq.append(t)
        if not uniq:
            return set()
        where, wparams = self.filters(opts)
        out: set[tuple[str, int, int]] = set()
        for i in range(0, len(uniq), 200):
            part = uniq[i:i + 200]
            marks = ",".join(["(?,?,?)"] * len(part))
            sql = ("SELECT m.chat_id, m.db_shard, m.local_id FROM messages m"
                   " WHERE (m.chat_id, m.db_shard, m.local_id) IN (VALUES " + marks + ")"
                   + where)
            params = [v for k in part for v in k] + list(wparams)
            try:
                rows = self.conn.execute(sql, params).fetchall()
            except sqlite3.Error:
                return seen          # permissive beats hiding every hit
            for r in rows:
                out.add((str(r[0]), int(r[1]), int(r[2])))
        return out

    def hydrate(self, rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        out = [dict(r) for r in rows]
        names: dict[str, str] | None = None
        # semantic hits carry only (chat_id, db_shard, local_id, score): fill the rest
        thin = [r for r in out if r.get("create_time") is None]
        if thin:
            vals = ",".join(["(?,?,?)"] * len(thin))
            params: list[Any] = []
            for r in thin:
                params += [r["chat_id"], r["db_shard"], r["local_id"]]
            try:
                got = {(m["chat_id"], m["db_shard"], m["local_id"]): dict(m)
                       for m in self.conn.execute(
                           "SELECT " + self.COLS + " FROM messages m"
                           " WHERE (chat_id, db_shard, local_id) IN (VALUES " + vals + ")", params)}
            except sqlite3.Error:
                got = {}
            for r in thin:
                row = got.get((r["chat_id"], r["db_shard"], r["local_id"]))
                if row:
                    r.update(row)
        for item in out:
            if not item.get("chat_name"):
                if names is None:
                    names = self.chat_names()
                item["chat_name"] = names.get(item["chat_id"], item["chat_id"])
            if not item.get("who"):
                item["who"] = ("我" if item.get("is_sender") else
                               (item.get("sender_name") or item.get("sender_username") or "?"))
        return out

    def neighbours(self, chat_id: str, create_time: int, n: int) -> list[dict[str, Any]]:
        if n <= 0:
            return []
        cols = ("chat_id, db_shard, local_id, create_time, sender_name, sender_username,"
                " is_sender, content")
        before = self.conn.execute(
            "SELECT " + cols + " FROM messages WHERE chat_id=? AND create_time<=?"
            " ORDER BY create_time DESC, local_id DESC LIMIT ?",
            (chat_id, create_time, n + 1)).fetchall()
        after = self.conn.execute(
            "SELECT " + cols + " FROM messages WHERE chat_id=? AND create_time>?"
            " ORDER BY create_time ASC, local_id ASC LIMIT ?",
            (chat_id, create_time, n)).fetchall()
        return [dict(r) for r in reversed(before)] + [dict(r) for r in after]

    ATT_FIELDS = ("attachment_id, kind, chat_id, local_id, msg_time, rel_path, abs_path,"
                  " file_name, ext, size, sha256, content_md5, declared_md5, mapping,"
                  " mapping_kind, mapping_confidence, mapping_note, decrypt_state,"
                  " text_status, text_chars, thumb_path, decoded_path, dup_of")

    _MAPPING_LABEL = {
        "exact": "确定属于该消息",
        "dir": "会话附件目录（文件名+月份定位）",
        "approx": "同会话同月附件（位置近似）",
        "band": "同会话同月图片带（不是这条消息专属）",
        "unknown": "未定位",
    }

    def stats(self, top: int = 15) -> dict[str, Any]:
        def one(sql: str, *args) -> Any:
            try:
                row = self.conn.execute(sql, args).fetchone()
                return row[0] if row else None
            except sqlite3.Error:
                return None

        def rows(sql: str, *args) -> list[dict[str, Any]]:
            try:
                return [dict(r) for r in self.conn.execute(sql, args)]
            except sqlite3.Error:
                return []

        names = self.chat_names()
        payload: dict[str, Any] = {
            "db": str(self.db_path),
            "messages": one("SELECT count(*) FROM messages") or 0,
            "chats": one("SELECT count(DISTINCT chat_id) FROM messages") or 0,
            "fts_rows": one("SELECT count(*) FROM messages_fts") or 0,
            "chunks": one("SELECT count(*) FROM chunks") or 0,
            "attachments": one("SELECT count(*) FROM attachments WHERE kind <> 'thumb'") or 0,
        }
        payload["top_chats"] = [
            {**r, "chat_name": names.get(r["chat_id"], r["chat_id"])}
            for r in rows(
                "SELECT chat_id, count(*) AS messages, max(create_time) AS last_time"
                " FROM messages GROUP BY chat_id ORDER BY messages DESC LIMIT ?", int(top))]
        payload["monthly"] = rows(
            "SELECT strftime('%Y-%m', create_time, 'unixepoch', 'localtime') AS month,"
            " count(*) AS messages FROM messages GROUP BY month ORDER BY month DESC LIMIT 24")
        payload["types"] = rows(
            "SELECT base_type, appmsg_type, count(*) AS n FROM messages"
            " GROUP BY base_type, appmsg_type ORDER BY n DESC LIMIT 12")
        payload["attachment_kinds"] = rows(
            "SELECT kind, count(*) AS n, sum(coalesce(size, 0)) AS bytes FROM attachments"
            " WHERE kind <> 'thumb' GROUP BY kind ORDER BY n DESC")
        payload["file_exts"] = rows(
            "SELECT lower(ext) AS ext, count(*) AS n, sum(coalesce(size, 0)) AS bytes"
            " FROM attachments WHERE kind = 'file' AND dup_of IS NULL"
            " AND ext IS NOT NULL AND ext <> '' GROUP BY ext ORDER BY n DESC LIMIT 15")
        payload["texts"] = {"rows": one("SELECT count(*) FROM file_texts") or 0,
                            "chars": one("SELECT sum(chars) FROM file_texts") or 0,
                            "fts_rows": one("SELECT count(*) FROM file_texts_fts") or 0}
        payload["dedup"] = {
            "clusters": one("SELECT count(*) FROM (SELECT sha256 FROM attachments"
                            " WHERE sha256 IS NOT NULL AND dup_of IS NULL"
                            " GROUP BY sha256 HAVING count(*) > 1)") or 0,
            "duplicates": one("SELECT count(*) FROM attachments WHERE dup_of IS NOT NULL") or 0,
            "bytes_saved": one("SELECT sum(coalesce(size, 0)) FROM attachments"
                               " WHERE dup_of IS NOT NULL") or 0}
        payload["vector"] = self.vector_coverage()
        return payload

    def vector_coverage(self) -> dict[str, Any]:
        try:
            from .embed import coverage_stats
        except Exception:                                   # pragma: no cover
            return {"available": False}
        model = None
        try:
            row = self.conn.execute(
                "SELECT model FROM chunks GROUP BY model ORDER BY count(*) DESC LIMIT 1").fetchone()
            model = row[0] if row else None
        except sqlite3.Error:
            pass
        try:
            stats = coverage_stats(self.conn, model or "")
        except sqlite3.Error:
            return {"available": False, "model": model}
        stats["messages_embedded"] = stats.get("covered_messages", 0)
        stats["vector_ready"] = bool(stats.get("chunks"))
        stats["model"] = model
        return stats

    # --------------------------------------------------------------- attachments
    def _att_dict(self, att: dict[str, Any], mapping: str, certain: bool,
                  note: str | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        item = {k: att.get(k) for k in ("attachment_id", "kind", "chat_id", "local_id",
                                        "msg_time", "rel_path", "abs_path", "file_name",
                                        "ext", "size", "sha256", "content_md5",
                                        "declared_md5", "decrypt_state", "text_status",
                                        "text_chars", "thumb_path", "decoded_path", "dup_of",
                                        "mapping_confidence")}
        item["mapping"] = mapping
        item["mapping_kind"] = att.get("mapping_kind") or mapping
        item["mapping_certain"] = bool(certain)
        item["mapping_label"] = self._MAPPING_LABEL.get(mapping, mapping)
        item["mapping_note"] = note or att.get("mapping_note")
        decoded = bool(item.get("decoded_path"))
        item["decoded"] = decoded
        item["preview_ready"] = bool(item.get("decrypt_state") in ("plain", "xor", "v1") or decoded)
        if decoded:
            item["mime"] = "image/jpeg"
        else:
            item["mime"] = _mime_for(att.get("ext"), att.get("kind"))
        item["preview_url"] = "/api/attachment?id=%s" % att.get("attachment_id")
        if extra:
            item.update(extra)
        return item

    def _direct_attachments(self, keys: Sequence[tuple[str, int]]) -> dict[tuple[str, int], list[dict[str, Any]]]:
        out: dict[tuple[str, int], list[dict[str, Any]]] = {}
        if not keys or not self.has_table("attachments"):
            return out
        vals = ",".join(["(?,?)"] * len(keys))
        params: list[Any] = []
        for chat_id, local_id in keys:
            params += [chat_id, int(local_id)]
        try:
            got = self.conn.execute(
                "SELECT " + self.ATT_FIELDS + " FROM attachments"
                " WHERE (chat_id, local_id) IN (VALUES " + vals + ") AND dup_of IS NULL",
                params).fetchall()
        except sqlite3.Error:
            return out
        for att in got:
            out.setdefault((att["chat_id"], int(att["local_id"])), []).append(dict(att))
        return out

    def _band_attachments(self, row: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
        base = int(row.get("base_type") or 0)
        kind = {3: "image", 43: "video"}.get(base)
        ts = int(row.get("create_time") or 0)
        if not kind or not ts:
            return []
        dt = datetime.datetime.fromtimestamp(ts)
        start = int(datetime.datetime(dt.year, dt.month, 1).timestamp())
        nxt = (datetime.datetime(dt.year + 1, 1, 1) if dt.month == 12
               else datetime.datetime(dt.year, dt.month + 1, 1))
        end = int(nxt.timestamp())
        try:
            total = self.conn.execute(
                "SELECT count(*) FROM attachments WHERE chat_id=? AND kind=?"
                " AND dup_of IS NULL AND msg_time >= ? AND msg_time < ?",
                (row["chat_id"], kind, start, end)).fetchone()[0]
            got = self.conn.execute(
                "SELECT " + self.ATT_FIELDS + " FROM attachments WHERE chat_id=? AND kind=?"
                " AND dup_of IS NULL AND msg_time >= ? AND msg_time < ?"
                " ORDER BY abs(msg_time - ?) LIMIT ?",
                (row["chat_id"], kind, start, end, ts, int(limit))).fetchall()
        except sqlite3.Error:
            return []
        month = dt.strftime("%Y-%m")
        label = "图片" if kind == "image" else "视频"
        note = ("同会话同月%s带：%s 共 %d 个，这里按时间就近给 %d 个；"
                "无法确认其中哪一个是本条消息的附件" % (label, month, int(total), len(got)))
        return [self._att_dict(dict(att), "band", False, note,
                               {"band": {"month": month, "kind": kind, "total": int(total)}})
                for att in got]

    def annotated_attachments(self, rows: Sequence[dict[str, Any]],
                              band_limit: int = 8) -> dict[str, list[dict[str, Any]]]:
        """Attachments for search hits, with how sure we are that they belong to the message.

        Files/voice are linked by the message XML (mapping='exact'); images and
        videos have no message-level link in WeChat 4.x (t3 verified 0/1200 hits),
        so they come back as a same-chat same-month *band* with mapping='band'
        and mapping_certain=False. Callers must not present band items as
        "the attachment of this message".
        """
        out: dict[str, list[dict[str, Any]]] = {}
        if not rows or not self.has_table("attachments"):
            return out
        keys: list[tuple[str, int]] = []
        for row in rows:
            key = (row["chat_id"], int(row["local_id"]))
            if key not in keys:
                keys.append(key)
        direct = self._direct_attachments(keys)
        for row in rows:
            key = (row["chat_id"], int(row["local_id"]))
            items = [self._att_dict(att, "exact" if att.get("mapping") == "exact"
                                    else (att.get("mapping") or "dir"),
                                    att.get("mapping") == "exact")
                     for att in direct.get(key, [])]
            if not items:
                items = self._band_attachments(row, band_limit)
            if items:
                out[row_key(row)] = items
        return out

    # -------------------------------------------------------------------- files
    def _resolve_shards(self, pairs: Sequence[tuple[str, int]]) -> dict[tuple[str, int], list[tuple[int, int]]]:
        out: dict[tuple[str, int], list[tuple[int, int]]] = {}
        uniq = sorted({(c, int(l)) for c, l in pairs if c and l is not None})
        if not uniq or not self.has_table("messages"):
            return out
        vals = ",".join(["(?,?)"] * len(uniq))
        params: list[Any] = []
        for chat_id, local_id in uniq:
            params += [chat_id, local_id]
        try:
            got = self.conn.execute(
                "SELECT chat_id, local_id, db_shard, create_time FROM messages"
                " WHERE (chat_id, local_id) IN (VALUES " + vals + ")", params).fetchall()
        except sqlite3.Error:
            return out
        for chat_id, local_id, shard, ts in got:
            out.setdefault((chat_id, int(local_id)), []).append((int(shard), int(ts or 0)))
        return out

    def files(self, q: str = "", *, ext: Sequence[str] | None = None,
              kind: str | None = None, min_size: int | None = None,
              max_size: int | None = None, chat: str | None = None,
              since: int | None = None, until: int | None = None,
              limit: int = 20, offset: int = 0,
              include_dups: bool = False) -> dict[str, Any]:
        """Attachment search: file_texts_fts (extracted text) first, file name second."""
        started = time.time()
        tokens = fts_tokens(q) if (q or "").strip() else []
        where = ["a.kind <> 'thumb'"]
        params: list[Any] = []
        if not include_dups:
            where.append("a.dup_of IS NULL")
        if kind:
            where.append("a.kind = ?")
            params.append(kind)
        exts = [str(e).lower().lstrip(".") for e in (ext or []) if str(e).strip()]
        if exts:
            where.append("lower(a.ext) IN (" + ",".join(["?"] * len(exts)) + ")")
            params += exts
        if min_size:
            where.append("a.size >= ?")
            params.append(int(min_size))
        if max_size:
            where.append("a.size <= ?")
            params.append(int(max_size))
        if since:
            where.append("a.msg_time >= ?")
            params.append(int(since))
        if until:
            where.append("a.msg_time <= ?")
            params.append(int(until))
        if chat:
            where.append("(a.chat_id = ? OR c.display_name LIKE ?)")
            params += [chat, "%" + str(chat) + "%"]
        ranked: dict[int, int] = {}
        name_only = False
        if tokens:
            for op in ("AND", "OR"):
                try:
                    ranked = {int(r[0]): i for i, r in enumerate(
                        self.conn.execute(
                            "SELECT attachment_id, bm25(file_texts_fts) FROM file_texts_fts"
                            " WHERE file_texts_fts MATCH ? ORDER BY rank LIMIT ?",
                            (match_expr(tokens, op), (offset + limit) * 5)), start=1)}
                except sqlite3.Error:
                    ranked = {}
                if ranked:
                    break
        if ranked:
            ids = list(ranked)
            where.append("(a.attachment_id IN (" + ",".join(["?"] * len(ids)) + ")"
                         " OR a.file_name LIKE ?)")
            params += ids + ["%" + str(q) + "%"]
        elif (q or "").strip():
            where.append("(a.file_name LIKE ? OR a.ext LIKE ?)")
            params += ["%" + str(q) + "%", "%" + str(q) + "%"]
            name_only = True
        sql = ("SELECT a.*, c.display_name AS chat_name, ft.extractor, ft.chars AS extracted_chars,"
               " ft.text AS full_text FROM attachments a"
               " LEFT JOIN chats c ON c.chat_id = a.chat_id"
               " LEFT JOIN file_texts ft ON ft.attachment_id = a.attachment_id"
               " WHERE " + " AND ".join(where) +
               ("" if ranked else " ORDER BY a.msg_time DESC") + " LIMIT ?")
        try:
            rows = [dict(r) for r in self.conn.execute(sql, params + [int(offset + limit)])]
        except sqlite3.Error as exc:
            return {"query": q, "items": [], "total": 0, "error": str(exc),
                    "took_ms": int((time.time() - started) * 1000)}
        if ranked:
            rows.sort(key=lambda r: ranked.get(int(r["attachment_id"]), 10 ** 6))
        shards = self._resolve_shards([(r["chat_id"], r["local_id"]) for r in rows
                                       if r.get("chat_id") and r.get("local_id")])
        items = []
        for r in rows:
            chat_id, local_id = r.get("chat_id"), r.get("local_id")
            best = None
            for shard, ts in shards.get((chat_id, int(local_id)), []) if (chat_id and local_id) else []:
                if best is None or abs(ts - int(r.get("msg_time") or 0)) < abs(best[1] - int(r.get("msg_time") or 0)):
                    best = (shard, ts)
            body = r.pop("full_text", None) or ""
            pop_rank = ranked.get(int(r["attachment_id"]))
            item = self._att_dict(r, r.get("mapping") or "unknown",
                                  r.get("mapping") == "exact",
                                  r.get("mapping_note"))
            item.update({
                "chat_name": r.get("chat_name") or chat_id,
                "db_shard": best[0] if best else None,
                "message_id": ("%s:%s:%s" % (chat_id, best[0], local_id)
                               if best and chat_id and local_id else None),
                "match": "text" if (ranked and pop_rank) else ("name" if name_only else "text"),
                "rank": pop_rank,
                "extractor": r.get("extractor"),
                "extracted_chars": r.get("extracted_chars") or 0,
                "snippet": _html_snippet(body, tokens) if body else "",
            })
            items.append(item)
        total = len(items) + int(offset)
        if ranked or not (q or "").strip():
            try:
                total = int(self.conn.execute(
                    "SELECT count(*) FROM attachments a LEFT JOIN chats c ON c.chat_id = a.chat_id"
                    " WHERE " + " AND ".join(where), params).fetchone()[0])
            except sqlite3.Error:
                pass
        return {"query": q, "items": items, "total": total,
                "limit": int(limit), "offset": int(offset),
                "took_ms": int((time.time() - started) * 1000),
                "mode": "text+name" if ranked else ("name" if name_only else "filter")}

    # --------------------------------------------------------------------- show
    @staticmethod
    def encode_cursor(create_time: int, db_shard: int, local_id: int) -> str:
        return "%d:%d:%d" % (int(create_time), int(db_shard), int(local_id))

    @staticmethod
    def parse_cursor(raw: Any) -> tuple[int, int, int]:
        parts = str(raw or "").strip().split(":")
        if len(parts) != 3:
            raise ValueError("无效的上下文游标")
        try:
            return int(parts[0]), int(parts[1]), int(parts[2])
        except (TypeError, ValueError):
            raise ValueError("无效的上下文游标")

    def neighbours_page(self, chat_id: str, center_key: tuple[int, int, int],
                        before_limit: int = 0, after_limit: int = 0,
                        older_key: tuple[int, int, int] | None = None,
                        newer_key: tuple[int, int, int] | None = None) -> dict[str, Any]:
        """Stable `(create_time, db_shard, local_id)` cursor page around a message.

        `before` is ordered oldest -> newest; `after` is ordered oldest -> newest.
        Cursors are exclusive bounds for the next older/newer page, so equal
        timestamps never duplicate or disappear across pages.
        """
        chat_id = str(chat_id)
        bnd_before = older_key if older_key is not None else center_key
        bnd_after = newer_key if newer_key is not None else center_key
        cols = ("chat_id, db_shard, local_id, create_time, sender_name, sender_username,"
                " is_sender, content, base_type, appmsg_type")
        before_limit = max(0, min(200, int(before_limit or 0)))
        after_limit = max(0, min(200, int(after_limit or 0)))
        before: list[dict[str, Any]] = []
        has_more_before = False
        older_cursor = None
        if before_limit > 0:
            bt, bs, bl = bnd_before
            rows = self.conn.execute(
                "SELECT " + cols + " FROM messages WHERE chat_id=? AND "
                "(create_time < ? OR (create_time = ? AND (db_shard < ? OR (db_shard = ? AND local_id < ?)))) "
                "ORDER BY create_time DESC, db_shard DESC, local_id DESC LIMIT ?",
                (chat_id, bt, bt, bs, bs, bl, before_limit + 1)).fetchall()
            has_more_before = len(rows) > before_limit
            selected = list(reversed(rows[:before_limit]))
            before = [dict(r) for r in selected]
            if has_more_before and before:
                oldest = before[0]
                older_cursor = self.encode_cursor(oldest["create_time"], oldest["db_shard"], oldest["local_id"])
        after: list[dict[str, Any]] = []
        has_more_after = False
        newer_cursor = None
        if after_limit > 0:
            at, ash, al = bnd_after
            rows = self.conn.execute(
                "SELECT " + cols + " FROM messages WHERE chat_id=? AND "
                "(create_time > ? OR (create_time = ? AND (db_shard > ? OR (db_shard = ? AND local_id > ?)))) "
                "ORDER BY create_time ASC, db_shard ASC, local_id ASC LIMIT ?",
                (chat_id, at, at, ash, ash, al, after_limit + 1)).fetchall()
            has_more_after = len(rows) > after_limit
            selected = rows[:after_limit]
            after = [dict(r) for r in selected]
            if has_more_after and after:
                newest = after[-1]
                newer_cursor = self.encode_cursor(newest["create_time"], newest["db_shard"], newest["local_id"])
        return {"before": before, "after": after,
                "has_more_before": has_more_before, "has_more_after": has_more_after,
                "older_cursor": older_cursor, "newer_cursor": newer_cursor}

    def show(self, message_id: str, context: int = 2, *,
             before_limit: int | None = None, after_limit: int | None = None,
             older_cursor: str | None = None, newer_cursor: str | None = None) -> dict[str, Any]:
        try:
            chat_id, shard, local_id = str(message_id).rsplit(":", 2)
            key = (chat_id, int(shard), int(local_id))
        except (ValueError, AttributeError):
            raise SystemExit("show: message_id must look like '<chat_id>:<db_shard>:<local_id>'")
        row = self.conn.execute(
            "SELECT " + self.COLS + " FROM messages m WHERE m.chat_id=? AND m.db_shard=?"
            " AND m.local_id=?", key).fetchone()
        if row is None:
            raise SystemExit("show: message not found: " + str(message_id))
        msg = dict(row)
        msg["chat_name"] = self.chat_names().get(chat_id, chat_id)
        msg["who"] = ("我" if msg.get("is_sender")
                      else (msg.get("sender_name") or msg.get("sender_username") or "?"))
        center_key = (int(msg["create_time"]), int(msg["db_shard"]), int(msg["local_id"]))
        new_mode = any(v is not None for v in (before_limit, after_limit, older_cursor, newer_cursor))
        if new_mode:
            bl = 20 if before_limit is None else int(before_limit)
            al = 20 if after_limit is None else int(after_limit)
        else:
            n = max(0, int(context or 0))
            bl = al = n
        older_key = self.parse_cursor(older_cursor) if older_cursor else None
        newer_key = self.parse_cursor(newer_cursor) if newer_cursor else None
        page = self.neighbours_page(chat_id, center_key, before_limit=bl, after_limit=al,
                                    older_key=older_key, newer_key=newer_key)
        others = page["before"] + page["after"]
        # attach sender/chat metadata expected by legacy show callers
        for c in others:
            c["chat_name"] = msg["chat_name"]
            c["who"] = ("我" if c.get("is_sender")
                        else (c.get("sender_name") or c.get("sender_username") or "?"))
        atts = self.annotated_attachments([msg]).get(row_key(msg), [])
        for att in atts:
            if att.get("kind") != "file":
                continue
            try:
                text_row = self.conn.execute(
                    "SELECT extractor, chars, text FROM file_texts WHERE attachment_id=?",
                    (att["attachment_id"],)).fetchone()
            except sqlite3.Error:
                text_row = None
            if text_row:
                att["text_excerpt"] = (text_row["text"] or "")[:1200]
                att["text_total_chars"] = text_row["chars"]
                att["text_extractor"] = text_row["extractor"]
        return {"message": msg, "message_id": str(message_id),
                "context": {
                    "before": page["before"],
                    "after": page["after"],
                    "has_more_before": bool(page["has_more_before"]),
                    "has_more_after": bool(page["has_more_after"]),
                    "older_cursor": page["older_cursor"],
                    "newer_cursor": page["newer_cursor"],
                },
                "attachments": atts}


_TYPE_PREDICATES: dict[str, Any] = {
    "text": lambda b, a: b == 1,
    "image": lambda b, a: b == 3,
    "voice": lambda b, a: b == 34,
    "video": lambda b, a: b == 43,
    "sticker": lambda b, a: b == 47,
    "emoji": lambda b, a: b == 47,
    "file": lambda b, a: b == 49 and a == 6,
    "link": lambda b, a: b == 49 and a == 5,
    "app": lambda b, a: b == 49,
    "system": lambda b, a: b == 10000,
    "other": lambda b, a: b not in (1, 3, 34, 43, 47, 49, 10000),
}


def row_matches(row: dict[str, Any], opts: "SearchOptions") -> bool:
    """Python-side filter for semantic hits (they never went through SQL)."""
    ts = row.get("create_time") or 0
    if opts.after and ts and ts < int(opts.after):
        return False
    if opts.before and ts and ts > int(opts.before):
        return False
    if opts.types:
        bt = int(row.get("base_type") or 0)
        at = int(row.get("appmsg_type") or 0)
        ok = False
        for t in opts.types:
            raw = str(t).strip().lower()
            if raw.isdigit():
                ok = ok or bt == int(raw)
            else:
                pred = _TYPE_PREDICATES.get(raw)
                ok = ok or bool(pred and pred(bt, at))
        if not ok:
            return False
    if opts.chat:
        name = str(row.get("chat_name") or "")
        if opts.chat not in str(row.get("chat_id")) and opts.chat not in name:
            return False
    if opts.sender:
        who = str(row.get("sender_name") or "") + str(row.get("sender_username") or "")
        if opts.sender not in who:
            return False
    if opts.group_only and not str(row.get("chat_id") or "").endswith("@chatroom"):
        return False
    return True


def row_triple(row: dict[str, Any]) -> tuple[str, int, int]:
    """(chat_id, db_shard, local_id) -- the real primary key (SPEC 1.5)."""
    return (str(row["chat_id"]), int(row["db_shard"]), int(row["local_id"]))


def row_key(row: dict[str, Any]) -> str:
    return str(row["chat_id"]) + "|" + str(row["db_shard"]) + "|" + str(row["local_id"])


def fuse(fts_rows: Sequence[dict[str, Any]], vec_rows: Sequence[dict[str, Any]],
         k: int = RRF_K, limit: int = 20, offset: int = 0,
         w_fts: float = 1.0, w_vec: float = 1.0) -> list[dict[str, Any]]:
    """Reciprocal-rank fusion; every row keeps its provenance.

    w_fts / w_vec scale each ranker: a hit found only by FTS keeps
    w_fts/(k+rank), a hit found by both sums the two. 1.0/1.0 is plain RRF.
    """
    scored: dict[str, dict[str, Any]] = {}
    for rank, row in enumerate(fts_rows, start=1):
        item = scored.setdefault(row_key(row), {**row, "rrf": 0.0, "sources": [], "ranks": {}})
        item["rrf"] += w_fts / (k + rank)
        item["sources"].append("fts")
        item["ranks"]["fts"] = rank
        item["bm25"] = row.get("rank")
    for rank, row in enumerate(vec_rows, start=1):
        item = scored.setdefault(row_key(row), {**row, "rrf": 0.0, "sources": [], "ranks": {}})
        item["rrf"] += 1.0 / (k + rank)
        item["sources"].append("vector")
        item["ranks"]["vector"] = rank
        item["cos"] = row.get("score")
        for extra_key in ("chunk_id", "owner_kind", "chunk_owner"):
            if row.get(extra_key) is not None:
                item[extra_key] = row[extra_key]
    ranked = sorted(scored.values(), key=lambda r: (-r["rrf"], r["ranks"].get("fts", 10 ** 6)))
    for item in ranked:
        item["sources"] = sorted(set(item.pop("sources")))
    return ranked[offset: offset + limit]


ANSI = "\x1b[1;33m"
RESET = "\x1b[0m"


def snippet(text: str, tokens: Sequence[str], width: int = 160,
            highlight: bool = False) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if not text:
        return ""
    low = text.lower()
    pos = -1
    for tok in sorted([t for t in tokens if t], key=len, reverse=True):
        pos = low.find(tok.lower())
        if pos >= 0:
            break
    if pos < 0:
        return text[:width] + ("…" if len(text) > width else "")
    start = max(0, pos - SNIPPET_BEFORE)
    end = min(len(text), pos + SNIPPET_AFTER)
    out = ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
    if highlight:
        for tok in sorted({t for t in tokens if t}, key=len, reverse=True):
            out = re.sub(re.escape(tok), lambda m: ANSI + m.group(0) + RESET, out,
                         flags=re.IGNORECASE)
    return out


def fmt_time(ts: int | None) -> str:
    if not ts:
        return "?"
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")


def render_text(hits: Sequence[dict[str, Any]], tokens: Sequence[str], *,
                highlight: bool = False, context: int = 0,
                messenger: Messenger | None = None) -> str:
    lines: list[str] = []
    for i, h in enumerate(hits, start=1):
        src = "+".join(h.get("sources") or [])
        extra = []
        if h.get("rrf"):
            extra.append("rrf=%.4f" % h["rrf"])
        if h.get("bm25") is not None:
            extra.append("bm25=%.2f" % h["bm25"])
        if h.get("cos") is not None:
            extra.append("cos=%.3f" % h["cos"])
        lines.append("[%d] %s  %s  ·%s  (%s:%s:%s)  [%s] %s" % (
            i, fmt_time(h.get("create_time")), h.get("chat_name", h["chat_id"]),
            h.get("who", "?"), h["chat_id"], h["db_shard"], h["local_id"], src,
            " ".join(extra)))
        lines.append("    " + snippet(h.get("content") or "", tokens, highlight=highlight))
        if context and messenger is not None:
            for c in messenger.neighbours(h["chat_id"], h["create_time"], context):
                mark = ">" if (c["chat_id"], c["db_shard"], c["local_id"]) == (
                    h["chat_id"], h["db_shard"], h["local_id"]) else " "
                body = re.sub(r"\s+", " ", (c.get("content") or ""))[:120]
                lines.append("   %s %s %s: %s" % (
                    mark, fmt_time(c["create_time"]),
                    c.get("sender_name") or c.get("sender_username") or "?", body))
        lines.append("")
    if not hits:
        lines.append("(no hits)")
    return "\n".join(lines)


class Searcher:
    def __init__(self, cfg: Any, opts: SearchOptions | None = None,
                 db_path: str | Path | None = None):
        self.cfg = cfg
        self.opts = opts or SearchOptions()
        self.db_path = Path(db_path) if db_path else Path(self.opts.db or cfg.paths.assets_db)
        self.messenger: Messenger | None = None

    @property
    def db(self) -> Messenger:
        if self.messenger is None:
            self.messenger = Messenger(self.cfg, self.db_path)
        return self.messenger

    def run(self) -> dict[str, Any]:
        opts = self.opts
        if not (opts.query or "").strip():
            raise SystemExit("search: empty query")
        offset, limit = opts.offset, opts.limit
        if opts.page and opts.page > 0:
            offset = (opts.page - 1) * limit
        tokens = fts_tokens(opts.query)
        want = offset + limit
        mode = (opts.mode or "auto").lower()
        fts_rows: list[dict[str, Any]] = []
        vec_rows: list[dict[str, Any]] = []
        info: dict[str, Any] = {"mode": mode, "tokens": tokens, "fts": {}, "semantic": {}}

        fast_used = False
        if mode in ("auto", "hybrid", "fts"):
            fast = None
            try:
                from . import fastsearch
                fast = fastsearch.search(self.cfg, self.db_path, tokens, opts, want)
            except Exception:
                fast = None
            # The native daemon only answers authoritatively when it is fresh and
            # actually returned something; empty results or a lagging index (delta
            # truncated / awaiting rebuild) fall back to SQLite FTS so new or late
            # messages are never silently missed.
            if fast is not None and fast["rows"] and not fast.get("stale"):
                fts_rows = fast["rows"]
                info["fts"] = {"rows": len(fts_rows), "operator": fast["operator"],
                               "engine": "fast", "total": fast["total"],
                               "capped": bool(fast["capped"])}
                fast_used = True
            else:
                fts_rows, op = self.db.fts(opts, tokens, want)
                info["fts"] = {"rows": len(fts_rows), "operator": op}
                if fast is not None:
                    info["fts"]["fast_fallback"] = "stale" if fast.get("stale") else "empty"
                    info["fts"]["fast_rows"] = len(fast.get("rows") or [])
            if not fast_used and not fts_rows and mode != "fts":
                liked = self.db.like(opts, tokens, want)
                if liked:
                    fts_rows = liked
                    info["fts"]["operator"] = "like"
        if mode in ("auto", "hybrid", "semantic"):
            sem_want = opts.semantic_k or max(4 * want, 40)
            vec_rows, sinfo = self.db.semantic(opts, sem_want)
            info["semantic"] = sinfo
            if mode == "semantic" and not sinfo.get("available"):
                fast2 = None
                try:
                    from . import fastsearch
                    fast2 = fastsearch.search(self.cfg, self.db_path, tokens, opts, want)
                except Exception:
                    fast2 = None
                if fast2 is not None and fast2["rows"] and not fast2.get("stale"):
                    fts_rows = fast2["rows"]
                    info["fts"] = {"rows": len(fts_rows), "operator": fast2["operator"],
                                   "engine": "fast", "total": fast2["total"],
                                   "capped": bool(fast2["capped"]), "fallback": True}
                else:
                    fts_rows, op = self.db.fts(opts, tokens, want)
                    info["fts"] = {"rows": len(fts_rows), "operator": op, "fallback": True}
                    if fast2 is not None:
                        info["fts"]["fast_fallback"] = "stale" if fast2.get("stale") else "empty"

        filtering = bool(opts.types or opts.after or opts.before or opts.chat or opts.sender
                         or opts.group_only or opts.has_attachments or opts.exts
                         or opts.min_size or opts.max_size)
        sliced = False
        if mode == "fts":
            fused = [{**r, "sources": ["fts"], "ranks": {"fts": i}, "rrf": None}
                     for i, r in enumerate(fts_rows, 1)]
        elif filtering:
            # Filters drop rows and they must drop *vector* hits too, so
            # over-fetch before slicing -- otherwise a page comes back short.
            want_n = min(400, max(limit * 6, offset + limit * 4))
            fused = fuse(fts_rows, vec_rows, k=opts.rrf_k, limit=want_n, offset=0,
                         w_fts=opts.w_fts, w_vec=opts.w_vec)
        else:
            fused = fuse(fts_rows, vec_rows, k=opts.rrf_k, limit=limit, offset=offset,
                         w_fts=opts.w_fts, w_vec=opts.w_vec)
            sliced = True

        hits = self.db.hydrate(fused)
        if filtering:
            hits = [h for h in hits if row_matches(h, opts)]
            if opts.has_attachments or opts.exts or opts.min_size or opts.max_size:
                allowed = self.db.restrict_keys([row_triple(h) for h in hits], opts)
                hits = [h for h in hits if row_triple(h) in allowed]
        if not sliced:
            hits = hits[offset: offset + limit]
        return {"query": opts.query, "mode": mode, "limit": limit, "offset": offset,
                "hits": hits, "info": info}


def main_text(result: dict[str, Any], *, highlight: bool = False,
              context: int = 0, messenger: Messenger | None = None) -> str:
    tokens = result.get("info", {}).get("tokens") or fts_tokens(result.get("query", ""))
    body = render_text(result["hits"], tokens, highlight=highlight, context=context,
                       messenger=messenger)
    sem = result.get("info", {}).get("semantic") or {}
    ftsi = result.get("info", {}).get("fts") or {}
    foot = "fts: %s rows (op=%s)" % (ftsi.get("rows"), ftsi.get("operator"))
    if sem:
        if sem.get("available"):
            foot += "   semantic: %s chunks, coverage %s%% (engine %s)" % (
                sem.get("chunks"), sem.get("coverage_pct"), sem.get("engine"))
        else:
            foot += "   semantic: unavailable (%s)" % (sem.get("reason") or "no vectors")
    return body + "\n" + foot


def to_json(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)

# --------------------------------------------------------------------------- UI API
TYPE_LABELS = {
    1: "文本", 3: "图片", 34: "语音", 43: "视频", 47: "表情",
    48: "位置", 49: "文件/链接", 50: "通话", 10000: "系统", 10002: "系统",
}


def _type_label(base_type: int | None, appmsg_type: int | None = None) -> str:
    if base_type == 49:
        return {5: "链接", 6: "文件"}.get(appmsg_type or 0, "文件/链接")
    return TYPE_LABELS.get(base_type or 0, "其他")


def _mime_for(ext: str | None, kind: str | None) -> str | None:
    e = (ext or "").lower().lstrip(".")
    table = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
             "gif": "image/gif", "webp": "image/webp", "mp4": "video/mp4",
             "mov": "video/quicktime", "mp3": "audio/mpeg", "amr": "audio/amr",
             "pdf": "application/pdf", "doc": "application/msword",
             "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "xls": "application/vnd.ms-excel",
             "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             "ppt": "application/vnd.ms-powerpoint",
             "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
             "txt": "text/plain", "zip": "application/zip", "rar": "application/vnd.rar"}
    if e in table:
        return table[e]
    if kind == "image":
        return "image/jpeg"
    return None


def _html_snippet(text: str, tokens: Sequence[str], width: int = 160) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return ""
    low = text.lower()
    pos = -1
    for tok in tokens:
        p = low.find(tok.lower())
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        pos = 0
    start = max(0, pos - 48)
    end = min(len(text), start + width)
    chunk = text[start:end]
    escaped = html.escape(chunk, quote=False)
    for tok in sorted({t for t in tokens if t}, key=len, reverse=True):
        if not tok.strip():
            continue
        escaped = re.sub("(" + re.escape(html.escape(tok, quote=False)) + ")",
                         r"<mark>\1</mark>", escaped, flags=re.IGNORECASE)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + escaped + suffix


def _coverage(messenger: Messenger, cfg: Any, model: str | None) -> dict[str, Any]:
    """Coverage = distinct *messages* reachable by vector search (see embed.coverage_stats).

    A window chunk covers up to 10 messages and its owner_id is the chunk id, so
    counting distinct owner_id over owner_kind IN ('message','window') reports
    "number of chunks", not covered messages (it read 5.8% while 13.9% of messages
    were searchable). coverage_stats is the single implementation used by both
    /api/search and wca embed --status.
    """
    from .embed import coverage_from_snapshot, coverage_stats

    if not model:
        # The configured embedding model is the one wca embed writes; looking it
        # up avoids a GROUP BY over every chunk row (~25 ms on the full index).
        model = getattr(getattr(cfg, "model", None), "embed_model", None)
        if not model:
            try:
                row = messenger.conn.execute(
                    "SELECT model FROM chunks GROUP BY model ORDER BY count(*) DESC LIMIT 1").fetchone()
                model = row[0] if row else None
            except sqlite3.Error:
                model = None
    stats = None
    if model:
        try:
            stats = coverage_from_snapshot(messenger.conn, cfg, model)
        except sqlite3.Error:
            stats = None
    if stats is None:
        try:
            stats = coverage_stats(messenger.conn, model or "")
        except sqlite3.Error:
            stats = {"messages_total": 0, "covered_messages": 0, "coverage_pct": 0.0,
                     "chunks": 0, "window_members_distinct": 0, "message_chunks_distinct": 0}
    stats["messages_embedded"] = stats.get("covered_messages", 0)   # legacy alias
    stats["vector_ready"] = bool(stats.get("chunks"))
    stats["model"] = model
    return stats


def _attach_map(messenger: Messenger, keys: Sequence[tuple[str, int]]) -> dict[tuple[str, int], list[dict[str, Any]]]:
    out: dict[tuple[str, int], list[dict[str, Any]]] = {}
    if not keys or not messenger.has_table("attachments"):
        return out
    vals = ",".join(["(?,?)"] * len(keys))
    params: list[Any] = []
    for chat_id, local_id in keys:
        params += [chat_id, local_id]
    try:
        rows = messenger.conn.execute(
            "SELECT attachment_id, kind, chat_id, local_id, file_name, ext, size, mapping,"
            " mapping_note, decrypt_state, text_chars, dup_of, decoded_path FROM attachments"
            " WHERE (chat_id, local_id) IN (VALUES " + vals + ")", params)
    except sqlite3.Error:
        try:
            rows = messenger.conn.execute(
                "SELECT attachment_id, kind, chat_id, local_id, file_name, ext, size, mapping,"
                " mapping_note, decrypt_state, text_chars, dup_of, NULL AS decoded_path FROM attachments"
                " WHERE (chat_id, local_id) IN (VALUES " + vals + ")", params).fetchall()
        except sqlite3.Error:
            return out
    for r in rows:
        key = (r["chat_id"], r["local_id"])
        decoded = bool(r["decoded_path"])
        out.setdefault(key, []).append({
            "attachment_id": r["attachment_id"], "kind": r["kind"],
            "file_name": r["file_name"], "ext": r["ext"], "size": r["size"],
            "mapping": r["mapping"], "mapping_note": r["mapping_note"],
            "mapping_label": {"exact": "确定属于该消息", "approx": "可能属于该会话的附件",
                              "dir": "会话附件目录中的文件"}.get(r["mapping"] or "", r["mapping"]),
            "decrypt_state": r["decrypt_state"], "text_chars": r["text_chars"],
            "dup_of": r["dup_of"], "decoded": decoded,
            "preview_ready": bool(r["decrypt_state"] in ("plain", "xor", "v1") or decoded),
            "mime": "image/jpeg" if decoded else _mime_for(r["ext"], r["kind"]),
            "preview_url": "/api/attachment?id=%s" % r["attachment_id"],
            "thumb_url": "/api/attachment?id=%s&as=thumb" % r["attachment_id"],
            "thumb_ready": decoded,
        })
    return out


# --------------------------------------------------------------- hot caches
# Steady-state search on the real 2M-message DB costs ~0.3 s, of which 0.25 s is
# the FTS5 MATCH over 2.05 M rows. A typeahead UI repeats the same handful of
# queries for tens of seconds, so a tiny TTL cache turns repeats into ~0 ms.
# It is deliberately short-lived: chunks keep growing while a backfill runs.
_QUERY_CACHE: "OrderedDict[tuple, tuple[float, dict[str, Any]]]" = OrderedDict()
LIKE_ROW_LIMIT = 64 * 1024 * 1024
# Filtered FTS queries rank the FTS index first and only then join messages +
# attachments; this caps how many top hits pay the join.  5 k is far more than a
# page needs and keeps the worst case (rare --ext) near a second.
CANDIDATE_CAP = 5000  # bytes; above this a LIKE %term% scan is a hang, not a fallback
QUERY_CACHE_TTL = float(os.environ.get("WCA_QUERY_CACHE_TTL", "15") or 15)
_QUERY_CACHE_MAX = 64
_QUERY_CACHE_LOCK = Lock()


def cache_clear() -> None:
    with _QUERY_CACHE_LOCK:
        _QUERY_CACHE.clear()


def cache_info() -> dict[str, Any]:
    with _QUERY_CACHE_LOCK:
        return {"entries": len(_QUERY_CACHE), "ttl": QUERY_CACHE_TTL, "max": _QUERY_CACHE_MAX}


def _cache_get(key: tuple) -> dict[str, Any] | None:
    now = time.time()
    with _QUERY_CACHE_LOCK:
        hit = _QUERY_CACHE.get(key)
        if not hit:
            return None
        stamp, value = hit
        if stamp + QUERY_CACHE_TTL <= now:
            _QUERY_CACHE.pop(key, None)
            return None
        _QUERY_CACHE.move_to_end(key)
    out = copy.deepcopy(value)
    out["cached"] = True
    out["cache_age_ms"] = int((now - stamp) * 1000)
    return out


def _cache_put(key: tuple, value: dict[str, Any]) -> None:
    with _QUERY_CACHE_LOCK:
        _QUERY_CACHE[key] = (time.time(), copy.deepcopy(value))
        _QUERY_CACHE.move_to_end(key)
        while len(_QUERY_CACHE) > _QUERY_CACHE_MAX:
            _QUERY_CACHE.popitem(last=False)


def warm(cfg: Any = None, db: str | Path | None = None) -> dict[str, Any]:
    """Warm the search stack, delegating to the shared service when available.

    Web/MCP processes are thin clients of `wca.search_service`; proxying warm
    keeps the ~1 GB model+FAISS stack out of those processes.  The service
    itself (WCA_SEARCH_SERVICE=1) and callers when the service is unavailable
    warm in-process as before.
    """
    if os.environ.get("WCA_SEARCH_SERVICE") != "1":
        try:
            from .search_client import proxy_warm
            proxied = proxy_warm(cfg, db)
            if proxied is not None:
                return proxied
        except Exception:
            pass
    return _warm_local(cfg, db)


def _warm_local(cfg: Any = None, db: str | Path | None = None) -> dict[str, Any]:
    """Pay the one-time costs before the first request (called by wca serve).

    Measured on the real DB: jieba 0.5-1.2 s, ONNX model 0.9 s, faiss read 0.6 s,
    so the first search inside a cold server used to take ~1.8 s.
    """
    out: dict[str, Any] = {}
    t0 = time.time()
    try:
        fts_tokens("预热")
        out["jieba_ms"] = int((time.time() - t0) * 1000)
    except Exception as exc:
        out["jieba_error"] = str(exc)
    t0 = time.time()
    try:
        from .embed import SemanticIndex as _SemanticIndex, maybe_build_hnsw_async
        if cfg is None:
            from .config import load_config
            cfg = load_config()
        idx = _SemanticIndex(cfg)
        out["vectors"] = idx.store.count()
        if out["vectors"]:
            idx.model()
            if idx.store.open_hnsw() is None:
                idx.store.open_index()
            out["model"] = idx.model_name
            try:
                maybe_build_hnsw_async(cfg)
            except Exception:
                pass
        out["vectors_ms"] = int((time.time() - t0) * 1000)
    except Exception as exc:
        out["vectors_error"] = str(exc)
    return out


KEEPALIVE_SECONDS = float(os.environ.get("WCA_KEEPALIVE_SECONDS", "20") or 0)
_KEEPALIVE: dict[str, Any] = {"thread": None, "beats": 0, "errors": 0, "started_at": None}


def keepalive_once(cfg: Any = None, db: str | Path | None = None) -> dict[str, Any]:
    """Touch every hot component once, and report how long that took.

    A search needs four things resident: jieba's prefix dict, the onnx embedding
    model, the faiss index pages and the coverage snapshot.  Each of them is
    cached process-wide, but the OS is free to reclaim the file-backed parts
    while the UI sits idle, and the user pays for that on the first keystroke
    (measured: 10 s first query after ~90 s idle).
    """
    t0 = time.time()
    out: dict[str, Any] = warm(cfg, db)
    try:
        from .embed import SemanticIndex
        idx = SemanticIndex(cfg) if cfg is not None else SemanticIndex(load_config())
        ms = time.time()
        idx.search("预热", k=1)
        out["vector_search_ms"] = int((time.time() - ms) * 1000)
        out["coverage"] = idx.coverage().get("coverage_pct")
    except Exception as exc:                                   # pragma: no cover - optional
        out["vector_error"] = type(exc).__name__ + ": " + str(exc)[:200]
    out["total_ms"] = int((time.time() - t0) * 1000)
    return out


def start_keepalive(cfg: Any = None, db: str | Path | None = None,
                    seconds: float | None = None) -> dict[str, Any]:
    """Keep the search stack resident in the serving process (daemon thread).

    Set WCA_KEEPALIVE_SECONDS=0 to disable.  The thread only runs while the
    process lives, so tests and one-shot CLI calls never see it.
    """
    every = KEEPALIVE_SECONDS if seconds is None else float(seconds)
    if every <= 0:
        return {"started": False, "reason": "disabled"}
    with _QUERY_CACHE_LOCK:
        thread = _KEEPALIVE.get("thread")
        if thread is not None and thread.is_alive():
            return {"started": False, "reason": "already running", "seconds": every}
        stop = threading.Event()

        def loop() -> None:
            while not stop.is_set():
                try:
                    keepalive_once(cfg, db)
                    _KEEPALIVE["beats"] = int(_KEEPALIVE.get("beats") or 0) + 1
                except Exception:                              # pragma: no cover - never die
                    _KEEPALIVE["errors"] = int(_KEEPALIVE.get("errors") or 0) + 1
                stop.wait(every)

        thread = threading.Thread(target=loop, name="wca-keepalive", daemon=True)
        _KEEPALIVE.update({"thread": thread, "started_at": time.time(), "beats": 0,
                           "errors": 0, "stop": stop, "seconds": every})
        thread.start()
    return {"started": True, "seconds": every}


def keepalive_state() -> dict[str, Any]:
    return {k: v for k, v in _KEEPALIVE.items() if k in ("beats", "errors", "started_at", "seconds")}


def query(q: str = "", *, mode: str = "auto", chat: str | None = None,
          since: int | None = None, until: int | None = None,
          types: Sequence[str] | None = None, page: int = 1, limit: int = 20,
          sender: str | None = None, context: int = 0,
          has_attachments: bool = False, group_only: bool = False,
          exts: Sequence[str] | None = None, min_size: int | None = None,
          max_size: int | None = None, weights: tuple[float, float] | None = None,
          cfg: Any = None, db: str | Path | None = None) -> dict[str, Any]:
    """UI-facing search entry point (see docs/API.md). Never raises on empty index."""
    t0 = time.time()
    page = max(1, int(page or 1))
    limit = max(1, min(100, int(limit or 20)))
    type_list = [str(t).strip() for t in (types or []) if str(t).strip()]
    ext_list = [str(e).strip().lower().lstrip(".") for e in (exts or []) if str(e).strip()]
    w_fts, w_vec = weights if weights else (1.0, 1.0)
    opts = SearchOptions(query=q, mode=(mode or "auto").lower(), limit=limit,
                         offset=(page - 1) * limit, page=page, chat=chat,
                         after=since, before=until, types=type_list or None,
                         sender=sender, context=context, highlight=False,
                         has_attachments=bool(has_attachments), group_only=bool(group_only),
                         exts=ext_list or None, min_size=min_size, max_size=max_size,
                         w_fts=float(w_fts), w_vec=float(w_vec))
    # auto and hybrid are the same RRF/hybrid path; share their cache entry so a
    # caller asking for both (or a V2 two-stage client) does not pay twice.
    mode_key = "hybrid" if opts.mode in ("auto", "hybrid") else opts.mode
    key = (q, mode_key, chat, since, until, tuple(type_list), page, limit,
           sender, int(context or 0), int(bool(has_attachments)), int(bool(group_only)),
           tuple(ext_list), min_size, max_size, float(w_fts), float(w_vec), str(db or ""))
    hit = _cache_get(key)
    if hit is not None:
        hit["mode_requested"] = mode
        return hit
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    searcher = Searcher(cfg, opts, db)
    res = searcher.run()
    messenger = searcher.db or Messenger(cfg, db)
    info = res.get("info") or {}
    sem = info.get("semantic") or {}
    ftsi = info.get("fts") or {}
    tokens = info.get("tokens") or []
    hits = res.get("hits") or []
    attachments = messenger.annotated_attachments(hits)
    items = []
    for h in hits:
        srcs = h.get("sources") or ["fts"]
        kind = "both" if len(srcs) > 1 else ("vector" if "vector" in srcs else "fts")
        score = h.get("cos") if kind == "vector" else h.get("rrf")
        if score is None:
            score = h.get("rrf") if h.get("rrf") is not None else h.get("cos")
        items.append({
            "message_id": "%s:%s:%s" % (h["chat_id"], h["db_shard"], h["local_id"]),
            "chat_id": h["chat_id"], "chat_name": h.get("chat_name") or h["chat_id"],
            "sender": h.get("who") or "?", "is_sender": bool(h.get("is_sender")),
            "time": h.get("create_time"), "type": h.get("base_type"),
            "appmsg_type": h.get("appmsg_type"),
            "type_label": _type_label(h.get("base_type"), h.get("appmsg_type")),
            "content": h.get("content") or "",
            "snippet": _html_snippet(h.get("content") or "", tokens),
            "score": round(float(score), 4) if score is not None else None,
            "match_kind": kind,
            "sources": srcs,
            "ranks": h.get("ranks") or {},
            "rrf": round(float(h["rrf"]), 6) if h.get("rrf") is not None else None,
            "bm25": round(float(h["bm25"]), 4) if h.get("bm25") is not None else None,
            "cosine": round(float(h["cos"]), 4) if h.get("cos") is not None else None,
            "vector_from": ({"chunk_id": h.get("chunk_id"),
                             "owner_kind": h.get("owner_kind") or "window"}
                            if h.get("chunk_id") is not None else None),
            "attachments": attachments.get(row_key(h), []),
        })
    # Attachment/size filters match rarely and are checked per candidate, so an
    # exact count has to walk the whole FTS match set (measured 2.7 s even after
    # the rank-first rewrite).  For those, report a floor: what this page already
    # proves exists.  Cheap filters (chat/time/sender/type) keep exact counts.
    costly = bool(opts.exts or opts.min_size or opts.max_size or opts.has_attachments)
    if costly:
        total, total_capped = (page - 1) * limit + len(items), True
    elif ftsi.get("total") is not None:
        total, total_capped = int(ftsi.get("total") or 0), bool(ftsi.get("capped"))
    else:
        total, total_capped = _count_matches(messenger, opts, tokens, bool(sem.get("available")))
    pages = max(1, math.ceil(total / limit)) if total else 1
    sem_ok = bool(sem.get("available"))
    degraded = not sem_ok
    payload = {
        "api_version": "1", "query": q, "mode_requested": mode,
        "mode_used": "hybrid" if (mode != "fts" and sem_ok) else "fts",
        "degraded": degraded,
        "degraded_reason": None if sem_ok else "vector_coverage_missing",
        "items": items, "total": total, "total_capped": total_capped,
        "total_floor": costly,
        "page": page, "limit": limit, "pages": pages,
        "took_ms": int((time.time() - t0) * 1000),
        "coverage": _coverage(messenger, cfg, sem.get("engine")),
        "fts": {"rows": ftsi.get("rows"), "operator": ftsi.get("operator"),
                "engine": ftsi.get("engine", "sqlite")},
        "cached": False,
    }
    _cache_put(key, payload)
    return payload


COUNT_CAP = 1000    # a pager never needs an exact total over 2.05 M messages


def _count_matches(messenger: Messenger, opts: SearchOptions,
                   tokens: Sequence[str], has_vectors: bool,
                   cap: int = COUNT_CAP) -> tuple[int, bool]:
    """Cheap total for the pager: FTS AND count, falling back to OR.

    An exact count costs 2.5 s on the real DB: every FTS hit is a random read
    into the 4.1 GB messages table.  A pager only needs "more than a few
    pages", so the count stops at `cap` and the caller reports total_capped
    instead of making the user wait for a number nobody reads.
    """
    if not tokens:
        return 0, False
    where, params = messenger.filters(opts)
    for op in ("AND", "OR"):
        try:
            stmt = ("SELECT count(*) FROM (SELECT 1 FROM messages_fts f JOIN messages m"
                    " ON m.chat_id = f.chat_id AND m.db_shard = f.db_shard"
                    " AND m.local_id = f.local_id"
                    " WHERE messages_fts MATCH ?" + where + " LIMIT ?)")
            n = int(messenger.conn.execute(
                stmt, [match_expr(tokens, op)] + params + [int(cap) + 1]).fetchone()[0])
        except sqlite3.Error:
            n = 0
        if n:
            return min(n, cap), n > cap
    return 0, False



# ------------------------------------------------------------------ text output
def human_size(n: Any) -> str:
    try:
        val = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return ("%d %s" % (val, unit)) if unit == "B" else ("%.1f %s" % (val, unit))
        val /= 1024.0
    return "?"


def _plain_html(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment or ""))


def render_show(data: dict[str, Any]) -> str:
    msg = data.get("message") or {}
    lines = ["%s  %s  ·%s" % (fmt_time(msg.get("create_time")),
                              msg.get("chat_name") or msg.get("chat_id"),
                              msg.get("who") or "?"),
             "message_id: %s   type=%s" % (data.get("message_id"),
                                           _type_label(msg.get("base_type"), msg.get("appmsg_type"))),
             "-" * 64,
             re.sub(r"\s+", " ", msg.get("content") or "")[:2000], ""]
    ctx = data.get("context") or {}
    if ctx.get("before") or ctx.get("after"):
        lines.append("上下文（±%d）：" % max(len(ctx.get("before") or []), len(ctx.get("after") or [])))
        for c in ctx.get("before") or []:
            lines.append("  %s %s：%s" % (fmt_time(c.get("create_time")),
                                          c.get("sender_name") or c.get("sender_username") or "?",
                                          re.sub(r"\s+", " ", c.get("content") or "")[:120]))
        lines.append("  >>> [本条]")
        for c in ctx.get("after") or []:
            lines.append("  %s %s：%s" % (fmt_time(c.get("create_time")),
                                          c.get("sender_name") or c.get("sender_username") or "?",
                                          re.sub(r"\s+", " ", c.get("content") or "")[:120]))
        lines.append("")
    atts = data.get("attachments") or []
    if atts:
        lines.append("附件 %d 个：" % len(atts))
        for a in atts:
            lines.append("  [%s] %s  %s  ·%s" % (a.get("kind"), a.get("file_name"),
                                                 human_size(a.get("size")),
                                                 a.get("mapping_label") or a.get("mapping")))
            meta = []
            if a.get("sha256"):
                meta.append("sha256=" + str(a["sha256"])[:16])
            if a.get("thumb_path"):
                meta.append("thumb=" + str(a["thumb_path"]))
            if a.get("dup_of"):
                meta.append("dup_of=%s" % a["dup_of"])
            if meta:
                lines.append("      " + "  ".join(meta))
            if a.get("mapping_note"):
                lines.append("      " + str(a["mapping_note"]))
            if a.get("text_excerpt"):
                lines.append("      正文摘录：%s" % re.sub(r"\s+", " ", a["text_excerpt"])[:280])
            if a.get("abs_path"):
                lines.append("      " + str(a["abs_path"]))
    return "\n".join(lines)


def render_files(result: dict[str, Any]) -> str:
    lines: list[str] = []
    for i, it in enumerate(result.get("items") or [], start=1):
        lines.append("[%d] %s  %s  ·%s  %s   匹配=%s" % (
            i, it.get("file_name"), human_size(it.get("size")),
            it.get("chat_name") or it.get("chat_id") or "?",
            fmt_time(it.get("msg_time")), it.get("match")))
        meta = []
        if it.get("sha256"):
            meta.append("sha256=" + str(it["sha256"])[:16])
        if it.get("extracted_chars"):
            meta.append("%d 字正文" % it["extracted_chars"])
        if it.get("message_id"):
            meta.append("消息 " + str(it["message_id"]))
        meta.append(it.get("mapping_label") or str(it.get("mapping")))
        lines.append("    " + "  ".join(meta))
        if it.get("snippet"):
            lines.append("    " + _plain_html(it["snippet"])[:220])
        if it.get("thumb_path"):
            lines.append("    thumb: " + str(it["thumb_path"]))
        if it.get("abs_path"):
            lines.append("    " + str(it["abs_path"]))
        lines.append("")
    if not lines:
        lines.append("(no files)")
    lines.append("files: %d hit(s) in %d ms  mode=%s  total=%s" % (
        len(result.get("items") or []), int(result.get("took_ms") or 0),
        result.get("mode"), result.get("total")))
    return "\n".join(lines)
