"""Incremental sync: WeChat 4.x plain message DBs -> assets.db.

Design notes (see docs/DATA.md for the measured numbers):

* The 10 message_<N>.db.sqlite files are *time partitions*. The same
  Msg_<md5> table can live in several shards, but local_id restarts in every
  shard, so message identity is (chat_id, db_shard, local_id) — see schema.sql.
* Checkpointing is per (shard, table): sync_state.source = "message_<shard>/<md5>"
  with cursor_local_id = last local_id committed. A killed run resumes where it
  stopped and never duplicates rows (INSERT .. ON CONFLICT DO UPDATE).
* FTS rows use a stable 63-bit rowid derived from (chat_id, local_id), so a
  re-index is an INSERT OR REPLACE and stays idempotent.
"""
from __future__ import annotations

import hashlib
import itertools
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import wxmsg
from .config import Config
from .db import SCHEMA_PATH, checkpoint, connect, init_db

# WeChat keeps secondary indexes as shadow tables (Msg_<md5>_SENDERID / _SORTSEQ /
# _TYPE_SEQ). They show up in sqlite_master of the decrypted mirror but hold no
# message rows — and while wechat-mcp rewrites a shard they can even be listed
# without existing ("no such table"), so they are filtered everywhere.
SHADOW_SUFFIXES = ("_SENDERID", "_SORTSEQ", "_TYPE_SEQ")


def message_tables(con: sqlite3.Connection) -> list[str]:
    """Real Msg_<md5> tables of one shard, shadow index tables excluded."""
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
    ).fetchall()
    return sorted(t for (t,) in rows if not t.endswith(SHADOW_SUFFIXES))


MESSAGE_COLS = (
    "chat_id", "local_id", "db_shard", "server_id", "local_type", "base_type",
    "sub_type", "appmsg_type", "sort_seq", "create_time", "status", "sender_id",
    "sender_username", "sender_name", "is_sender", "content", "raw_content",
    "content_encoding", "attachment_id", "ingest_seq",
)
_INSERT_MESSAGE = (
    "INSERT INTO messages (" + ",".join(MESSAGE_COLS) + ") VALUES ("
    + ",".join("?" * len(MESSAGE_COLS)) + ") "
    "ON CONFLICT(chat_id, db_shard, local_id) DO UPDATE SET "
    "server_id=excluded.server_id, local_type=excluded.local_type, "
    "base_type=excluded.base_type, sub_type=excluded.sub_type, "
    "appmsg_type=excluded.appmsg_type, sort_seq=excluded.sort_seq, "
    "create_time=excluded.create_time, status=excluded.status, "
    "sender_id=excluded.sender_id, sender_username=excluded.sender_username, "
    "sender_name=excluded.sender_name, is_sender=excluded.is_sender, "
    "content=excluded.content, raw_content=excluded.raw_content, "
    "content_encoding=excluded.content_encoding, ingest_seq=excluded.ingest_seq"
)

_INSERT_CONTACT = (
    "INSERT INTO contacts (username,display_name,remark,nick_name,alias,local_type,"
    "is_group,is_friend,delete_flag,description,head_img_md5,md5,updated_at) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
    "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name, "
    "remark=excluded.remark, nick_name=excluded.nick_name, alias=excluded.alias, "
    "local_type=excluded.local_type, is_group=excluded.is_group, "
    "is_friend=excluded.is_friend, delete_flag=excluded.delete_flag, "
    "description=excluded.description, head_img_md5=excluded.head_img_md5, "
    "md5=excluded.md5, updated_at=excluded.updated_at"
)

_INSERT_CHAT = (
    "INSERT INTO chats (chat_id,md5,display_name,kind,local_type,is_hidden,msg_count,"
    "first_ts,last_ts,last_msg_ts,last_msg_summary,attach_dir,attach_count,unmapped,updated_at) "
    "VALUES (?,?,?,?,?,?,0,NULL,NULL,?,?,?,0,?,?) "
    "ON CONFLICT(chat_id) DO UPDATE SET md5=excluded.md5, "
    "display_name=excluded.display_name, kind=excluded.kind, "
    "local_type=excluded.local_type, is_hidden=excluded.is_hidden, "
    "last_msg_ts=excluded.last_msg_ts, last_msg_summary=excluded.last_msg_summary, "
    "attach_dir=excluded.attach_dir, unmapped=excluded.unmapped, updated_at=excluded.updated_at"
)


def fts_rowid(chat_id: str, db_shard: int, local_id: int) -> int:
    """Stable positive 63-bit FTS rowid for one message (collision probability ~0).

    db_shard is part of the key: local_id restarts inside every shard, so
    (chat_id, local_id) alone collides for ~43% of rows (docs/DATA.md).
    """
    digest = hashlib.blake2b(f"{chat_id}\x1f{db_shard}\x1f{local_id}".encode("utf-8"),
                             digest_size=8).digest()
    rid = int.from_bytes(digest, "big") & 0x7FFF_FFFF_FFFF_FFFF
    return rid or 1


@dataclass
class SyncOptions:
    full: bool = False
    shards: list[int] | None = None
    fts: bool = True
    batch_size: int = 2000
    limit: int | None = None
    quiet: bool = False
    progress_secs: float = 5.0
    fts_only: bool = False
    # Fill only the messages_fts rows that are missing (crash between the
    # messages commit and the FTS commit leaves holes nobody else repairs).
    fts_repair: bool = False
    # Fold the WAL after the run. Costs up to busy_timeout when another writer
    # (embed backfill) holds the DB, so short-lived incremental runs skip it and
    # let SQLite autocheckpoint instead.
    checkpoint: bool = True
    # Sum `count(*)` over all Msg_* tables (~2M rows, 1-2s) purely for the
    # progress line. The realtime loop skips it.
    count_rows: bool = True
    # Count every assets.db table at the end (another 2-4s on a 4.4GB DB).
    # The realtime loop skips it; `watch --status` answers its own questions.
    collect_counts: bool = True
    # SQLITE_BUSY wait for this run's connection. The realtime loop lowers it
    # to 5s so a long embed/serve transaction surfaces as a retryable error
    # instead of burning the whole 30s budget inside one PRAGMA.
    busy_timeout_ms: int = 30000


@dataclass
class TableStat:
    shard: int
    md5: str
    table: str
    rows: int = 0
    total: int = 0
    seconds: float = 0.0


class Sync:
    def __init__(self, cfg: Config, opts: SyncOptions | None = None,
                 echo: Callable[[str], None] = print, db_path: Path | None = None):
        self.cfg = cfg
        self.opts = opts or SyncOptions()
        self.echo = echo
        self.db_path = Path(db_path) if db_path else None
        self.conn: sqlite3.Connection | None = None
        self.stats: dict[str, Any] = {}
        self._contacts: dict[str, sqlite3.Row] = {}
        self._display: dict[str, str] = {}
        self._sessions: dict[str, sqlite3.Row] = {}
        self._chat_by_md5: dict[str, str] = {}
        self._self_wxid = ""
        self._touched_chats: set[str] = set()
        # (db_shard, local_id) of every message row this run inserted/updated,
        # grouped by chat: incremental FTS/aggregates only need these.
        self._new_by_chat: dict[str, list[tuple[int, int]]] = {}
        self._started = 0.0
        self._total_rows = 0
        self._done_rows = 0
        self._last_progress = 0.0
        self._jieba = None
        self._run_written = 0   # rows inserted/updated by *this* invocation
        self._ingest_seq = 0
        self._written_max_ts = 0

    # ------------------------------------------------------------ public
    def run(self) -> dict[str, Any]:
        t0 = time.time()
        self._started = t0
        paths = self.cfg.paths
        paths.ensure_work_dir()
        db_path = self.db_path or paths.assets_db
        db_path.parent.mkdir(parents=True, exist_ok=True)
        init_db(db_path, SCHEMA_PATH)
        self.conn = connect(db_path, busy_timeout_ms=self.opts.busy_timeout_ms)
        try:
            self._ingest_seq = self._load_ingest_seq()
            self._written_max_ts = 0
            self._log(f"assets.db: {db_path}")
            if self.opts.fts_repair:
                self._repair_fts()
                self._finish_stats(t0)
                return self.stats
            if self.opts.fts_only:
                from .db import recreate_fts

                # recreate_fts() drops every row, so the refill MUST be a full
                # rebuild. Passing full=False here only tokenized this run's
                # newly-written messages (_new_by_chat is empty on an fts-only
                # run) and left messages_fts at 0 rows.
                recreate_fts(self.conn)
                self._sync_fts(full=True)
                self._finish_stats(t0)
                return self.stats
            self._load_reference()
            self._write_reference()
            if self.opts.full:
                self._wipe_messages()
            dbs = paths.message_dbs()
            if self.opts.shards is not None:
                wanted = set(self.opts.shards)
                dbs = [p for p in dbs if int(p.name.split("_")[1].split(".")[0]) in wanted]
            self._total_rows = self._count_rows(dbs) if self.opts.count_rows else 0
            self._log(f"message shards: {len(dbs)}, rows to scan: {self._total_rows:,}")
            for idx, db_path in enumerate(dbs):
                self._sync_shard(db_path, idx, len(dbs))
                if self._limit_hit():
                    break
            self._update_chat_aggregates(touched_only=not self.opts.full)
            if self.opts.fts:
                self._sync_fts(full=self.opts.full)
            self._refresh_coverage()
            self._finish_stats(t0)
            return self.stats
        finally:
            if self.conn is not None:
                if self.opts.checkpoint:
                    # Fold the WAL back after a run (FTS rebuilds write a lot);
                    # best effort — a concurrent writer just leaves it for later.
                    checkpoint(self.conn)
                self.conn.close()
                self.conn = None

    def _load_ingest_seq(self) -> int:
        conn = self.conn
        assert conn is not None
        seq = 0
        try:
            row = conn.execute("SELECT value FROM schema_meta WHERE key='ingest_seq'").fetchone()
            if row and str(row[0]).strip().isdigit():
                seq = int(str(row[0]).strip())
        except sqlite3.Error:
            pass
        try:
            row = conn.execute("SELECT coalesce(max(ingest_seq),0) FROM messages").fetchone()
            if row and row[0] is not None:
                seq = max(seq, int(row[0]))
        except sqlite3.Error:
            pass
        return seq

    # ------------------------------------------------------------ logging
    def _log(self, msg: str) -> None:
        if not self.opts.quiet:
            self.echo(msg)

    def _progress(self, force: bool = False) -> None:
        if self.opts.quiet:
            return
        now = time.time()
        if not force and now - self._last_progress < self.opts.progress_secs:
            return
        self._last_progress = now
        total = self._total_rows or 1
        pct = 100.0 * self._done_rows / total
        rate = self._done_rows / max(0.001, now - self._started)
        self.echo(f"    .. {self._done_rows:,}/{total:,} rows ({pct:5.1f}%) "
                  f"{rate:,.0f} rows/s")

    # ------------------------------------------------------------ reference data
    def _load_reference(self) -> None:
        paths = self.cfg.paths
        acct = paths.wechat_root.name  # <account_id>
        self._self_wxid = acct.rsplit("_", 1)[0] if acct.count("_") else acct
        con = _open_ro(paths.contact_db)
        try:
            con.row_factory = sqlite3.Row
            self._contact_id: dict[int, str] = {}
            for row in con.execute(
                "SELECT id,username,local_type,alias,remark,nick_name,delete_flag,"
                "description,head_img_md5 FROM contact"
            ):
                self._contacts[row["username"]] = row
                self._contact_id[row["id"]] = row["username"]
                self._display[row["username"]] = wxmsg.normalize_display_name(
                    row["remark"], row["nick_name"], row["alias"], row["username"])
            # chatroom_member stores contact.id integers, not usernames
            self._room_members = []
            for tbl in ("chatroom_member", "chat_room_member"):
                try:
                    self._room_members = [
                        (self._contact_id.get(room_id), self._contact_id.get(member_id))
                        for room_id, member_id in con.execute(
                            f"SELECT room_id,member_id FROM {tbl}")
                    ]
                    break
                except sqlite3.Error:
                    continue
            self._room_members = [(r, m) for r, m in self._room_members if r and m]
        finally:
            con.close()
        con = _open_ro(paths.session_db)
        try:
            con.row_factory = sqlite3.Row
            for row in con.execute(
                "SELECT username,is_hidden,summary,last_timestamp,last_msg_type,"
                "last_msg_sender,last_sender_display_name FROM SessionTable"
            ):
                self._sessions[row["username"]] = row
        finally:
            con.close()

    def _write_reference(self) -> None:
        conn = self.conn
        assert conn is not None
        now = int(time.time())
        # account row
        paths = self.cfg.paths
        acct = paths.wechat_root.name
        conn.execute(
            "INSERT INTO account (account_id,wxid,display_name,wechat_root,plain_db_root,created_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET "
            "wechat_root=excluded.wechat_root, plain_db_root=excluded.plain_db_root",
            (acct, self._self_wxid, self._display.get(self._self_wxid), str(paths.wechat_root),
             str(paths.plain_db), now),
        )
        # contacts
        rows = []
        for username, c in self._contacts.items():
            rows.append((
                username, self._display.get(username), c["remark"], c["nick_name"], c["alias"],
                c["local_type"],
                1 if (username.endswith("@chatroom") or c["local_type"] == 2) else 0,
                1 if c["local_type"] == 1 else 0,
                c["delete_flag"] or 0, c["description"], c["head_img_md5"],
                wxmsg.md5_username(username), now,
            ))
        conn.executemany(_INSERT_CONTACT, rows)
        conn.commit()

        # chat md5 -> username (message tables + sessions, contacts fill names)
        md5_to_user = {wxmsg.md5_username(u): u for u in self._contacts}
        for u in self._sessions:
            md5_to_user.setdefault(wxmsg.md5_username(u), u)
        self._md5_to_user = md5_to_user
        # chats from message tables
        for db_path in paths.message_dbs():
            if self.opts.shards is not None:
                shard = int(db_path.name.split("_")[1].split(".")[0])
                if shard not in self.opts.shards:
                    continue
            con = _open_ro(db_path)
            try:
                for table in message_tables(con):
                    md5 = table[4:]
                    self._chat_by_md5[md5] = md5_to_user.get(md5) or f"md5:{md5}"
            finally:
                con.close()
        # sessions that have no message table still deserve a chat row
        for u in self._sessions:
            md5 = wxmsg.md5_username(u)
            self._chat_by_md5.setdefault(md5, u)

        chat_rows = []
        for md5, chat_id in self._chat_by_md5.items():
            username = md5_to_user.get(md5)
            c = self._contacts.get(username) if username else None
            session = self._sessions.get(username) if username else None
            if username:
                kind = wxmsg.chat_kind(username, c["local_type"] if c else None)
                display = self._display.get(username) or username
            else:
                kind = "other"
                display = f"已删除会话 {md5[:8]}"
            attach_dir = paths.attach_dir / md5
            chat_rows.append((
                chat_id, md5, display, kind,
                c["local_type"] if c else None,
                (session["is_hidden"] or 0) if session else 0,
                session["last_timestamp"] if session else None,
                session["summary"] if session else None,
                str(attach_dir) if attach_dir.is_dir() else None,
                0 if username else 1,
                now,
            ))
        conn.executemany(_INSERT_CHAT, chat_rows)
        conn.commit()

        # chat members (group rosters) for chats we know
        known_chat_ids = set(self._chat_by_md5.values())
        member_rows = []
        for room_id, member_id in getattr(self, "_room_members", []):
            if room_id in known_chat_ids:
                member_rows.append((room_id, member_id, self._display.get(member_id)))
        if member_rows:
            conn.executemany(
                "INSERT INTO chat_members (chat_id,member_username,display_name) VALUES (?,?,?) "
                "ON CONFLICT(chat_id,member_username) DO UPDATE SET display_name=excluded.display_name",
                member_rows,
            )
            conn.commit()
        self.stats["chats"] = len(chat_rows)
        self.stats["contacts"] = len(rows)
        self.stats["chat_members"] = len(member_rows)
        self._log(f"chats: {len(chat_rows):,}, contacts: {len(rows):,}, "
                  f"chat_members: {len(member_rows):,}")

    # ------------------------------------------------------------ message sync
    def _wipe_messages(self) -> None:
        conn = self.conn
        assert conn is not None
        self._log("--full: clearing messages / fts / message cursors")
        conn.execute("DELETE FROM messages_fts")
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM sync_state WHERE source LIKE 'message_%' OR source LIKE 'fts/%'")
        conn.commit()

    def _count_rows(self, dbs: Sequence[Path]) -> int:
        total = 0
        for db_path in dbs:
            con = _open_ro(db_path)
            try:
                for table in message_tables(con):
                    total += con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            finally:
                con.close()
        return total

    def _sync_shard(self, db_path: Path, idx: int, count: int) -> None:
        shard = int(db_path.name.split("_")[1].split(".")[0])
        con = _open_ro(db_path)
        names = {rowid: name for rowid, name in con.execute("SELECT rowid,user_name FROM Name2Id")}
        tables = message_tables(con)
        self._log(f"[{idx + 1}/{count}] message_{shard}.db.sqlite — {len(tables)} tables")
        for table in tables:
            if self._limit_hit():
                con.close()
                return
            md5 = table[4:]
            chat_id = self._chat_by_md5.get(md5) or f"md5:{md5}"
            t0 = time.time()
            written = self._sync_table(con, shard, table, md5, chat_id, names)
            secs = time.time() - t0
            if written:
                self.echo(
                    f"  {md5[:8]} {self._chat_name(chat_id)[:26]:26s} "
                    f"+{written:>7,} rows {written / max(0.001, secs):>9,.0f}/s"
                )
        con.close()

    def _chat_name(self, chat_id: str) -> str:
        row = self.conn.execute("SELECT display_name FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
        return row["display_name"] if row and row[0] else chat_id

    def _sync_table(self, con: sqlite3.Connection, shard: int, table: str, md5: str,
                    chat_id: str, names: dict[int, str]) -> int:
        conn = self.conn
        assert conn is not None
        source = f"message_{shard}/{md5}"
        state = conn.execute(
            "SELECT cursor_local_id FROM sync_state WHERE source=?", (source,)
        ).fetchone()
        after = state["cursor_local_id"] if state else 0
        query = (
            f'SELECT local_id,server_id,local_type,sort_seq,real_sender_id,create_time,'
            f'status,message_content,packed_info_data,WCDB_CT_message_content '
            f'FROM "{table}" WHERE local_id > ? ORDER BY local_id LIMIT ?'
        )
        written = seen = 0
        last_ts = 0
        while True:
            size = self.opts.batch_size
            if self.opts.limit:
                size = max(1, min(size, self.opts.limit - self._done_rows))
            batch = con.execute(query, (after, size)).fetchall()
            if not batch:
                break
            out = []
            for row in batch:
                (local_id, server_id, local_type, sort_seq, real_sender_id, create_time,
                 status, message_content, packed_info, ct) = row
                self._ingest_seq += 1
                out.append(self._message_row(
                    chat_id, local_id, shard, server_id, local_type, sort_seq,
                    real_sender_id, create_time, status, message_content, packed_info, ct,
                    names) + (self._ingest_seq,))
                if int(create_time or 0) > self._written_max_ts:
                    self._written_max_ts = int(create_time or 0)
                after = local_id
                last_ts = create_time
            conn.executemany(_INSERT_MESSAGE, out)
            conn.execute(
                "INSERT INTO schema_meta(key, value, updated_at) VALUES('ingest_seq', ?, strftime('%s','now')) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(self._ingest_seq),))
            conn.commit()
            self._new_by_chat.setdefault(chat_id, []).extend(
                (r[2], r[1]) for r in out)
            written += len(out)
            seen += len(out)
            self._done_rows += len(out)
            self._upsert_state(source, last_ts, after, len(out), len(out), "running")
            self._progress()
            if self.opts.limit and self._done_rows >= self.opts.limit:
                break
        # counters were already accumulated per batch; this call only records the cursor state
        self._upsert_state(source, last_ts, after, 0, 0,
                           "ok" if not (self.opts.limit and self._done_rows >= self.opts.limit) else "running")
        return written

    def _message_row(self, chat_id, local_id, shard, server_id, local_type, sort_seq,
                     real_sender_id, create_time, status, message_content, packed_info,
                     ct, names) -> tuple:
        pm = wxmsg.parse_message(message_content, ct, local_type, set(names.values()), packed_info)
        bt = wxmsg.base_type(local_type)
        sender_username = names.get(real_sender_id) or pm.pre_sender or None
        if sender_username == "":
            sender_username = None
        is_sender = 1 if sender_username == self._self_wxid else 0
        if is_sender:
            sender_name = "我"
        elif sender_username:
            sender_name = self._display.get(sender_username) or sender_username
        else:
            sender_name = None
        if bt == wxmsg.TYPE_SYSTEM:
            is_sender = 0
            if sender_username == "" or sender_username is None:
                sender_name = sender_name or None
        self._touched_chats.add(chat_id)
        return (
            chat_id, local_id, shard, server_id, local_type, bt,
            wxmsg.sub_type(local_type), pm.appmsg_type, sort_seq, create_time,
            status, real_sender_id, sender_username, sender_name, is_sender,
            pm.content, pm.raw_content, pm.encoding, None,
        )

    def _upsert_state(self, source: str, ts: int, local_id: int, seen: int,
                      written: int, status: str) -> None:
        conn = self.conn
        assert conn is not None
        self._run_written += written
        conn.execute(
            "INSERT INTO sync_state (source,cursor_ts,cursor_local_id,rows_seen,rows_written,"
            "status,updated_at) VALUES (?,?,?,?,?,?,strftime('%s','now')) "
            "ON CONFLICT(source) DO UPDATE SET cursor_ts=excluded.cursor_ts, "
            "cursor_local_id=excluded.cursor_local_id, "
            "rows_seen=sync_state.rows_seen+excluded.rows_seen, "
            "rows_written=sync_state.rows_written+excluded.rows_written, "
            "status=excluded.status, updated_at=excluded.updated_at",
            (source, ts, local_id, seen, written, status),
        )

    def _limit_hit(self) -> bool:
        return bool(self.opts.limit and self._done_rows >= self.opts.limit)

    # ------------------------------------------------------------ aggregates
    def _update_chat_aggregates(self, touched_only: bool = False) -> None:
        conn = self.conn
        assert conn is not None
        t0 = time.time()
        conn.execute("DROP TABLE IF EXISTS temp._msg_agg")
        conn.execute("DROP TABLE IF EXISTS temp._touched")
        if touched_only and not self._touched_chats:
            # Nothing landed: leave the aggregates alone. Falling through to the
            # full branch here would GROUP BY all 2M messages every idle cycle.
            self._log("chat aggregates: no chats touched")
            return
        if touched_only:
            # Only the chats that got new rows this run: a full GROUP BY over
            # 2M messages costs seconds and would stall the realtime loop.
            conn.execute("CREATE TEMP TABLE _touched(chat_id TEXT PRIMARY KEY)")
            conn.executemany("INSERT OR IGNORE INTO _touched(chat_id) VALUES (?)",
                             [(c,) for c in self._touched_chats])
            conn.execute(
                "CREATE TEMP TABLE _msg_agg AS SELECT m.chat_id, count(*) n, "
                "min(m.create_time) f, max(m.create_time) l FROM _touched t "
                "CROSS JOIN messages m WHERE m.chat_id=t.chat_id GROUP BY m.chat_id"
            )
            conn.execute(
                "UPDATE chats SET "
                "msg_count=COALESCE((SELECT n FROM _msg_agg WHERE _msg_agg.chat_id=chats.chat_id),0), "
                "first_ts=(SELECT f FROM _msg_agg WHERE _msg_agg.chat_id=chats.chat_id), "
                "last_ts=(SELECT l FROM _msg_agg WHERE _msg_agg.chat_id=chats.chat_id) "
                "WHERE chat_id IN (SELECT chat_id FROM _touched)"
            )
        else:
            conn.execute(
                "CREATE TEMP TABLE _msg_agg AS SELECT chat_id, count(*) n, "
                "min(create_time) f, max(create_time) l FROM messages GROUP BY chat_id"
            )
            conn.execute(
                "UPDATE chats SET msg_count=COALESCE((SELECT n FROM _msg_agg WHERE _msg_agg.chat_id=chats.chat_id),0), "
                "first_ts=(SELECT f FROM _msg_agg WHERE _msg_agg.chat_id=chats.chat_id), "
                "last_ts=(SELECT l FROM _msg_agg WHERE _msg_agg.chat_id=chats.chat_id)"
            )
        conn.commit()
        self._log(f"chat aggregates updated in {time.time() - t0:.1f}s")

    # ------------------------------------------------------------ fts
    def _sync_fts(self, full: bool = False, all_chats: bool = False) -> None:
        conn = self.conn
        assert conn is not None
        import jieba

        if self._jieba is None:
            self._jieba = jieba
        t0 = time.time()
        cap = 2000
        total = 0
        batch = self.opts.batch_size
        sql = ("INSERT OR REPLACE INTO messages_fts"
               "(rowid,content_tok,chat_id,db_shard,local_id) VALUES (?,?,?,?,?)")
        incremental = not (full or all_chats)
        if incremental:
            # Real-time path: tokenize only the rows this run inserted. Rebuilding
            # a whole busy group chat costs 10s+ and would blow the 30-90s budget.
            keys = [(c, s, l) for c, vals in self._new_by_chat.items() for s, l in vals]
            self._log(f"fts: {len(keys):,} new rows")
            cur: Any = iter(())
            if keys:
                # Only build the temp table when there is something to tokenize:
                # with an empty _new_keys SQLite still scans all of `messages`
                # (2M rows, ~100s) because the temp table has no stats.
                conn.execute("DROP TABLE IF EXISTS temp._new_keys")
                conn.execute("CREATE TEMP TABLE _new_keys(chat_id TEXT, db_shard INTEGER, "
                             "local_id INTEGER, PRIMARY KEY(chat_id,db_shard,local_id))")
                conn.executemany("INSERT OR IGNORE INTO _new_keys VALUES (?,?,?)", keys)
                conn.commit()
                # CROSS JOIN pins the join order: _new_keys first, one PK probe
                # per row. Plain JOIN let SQLite drive from `messages` (2M rows)
                # and an incremental cycle took ~100 s for 26 new rows.
                cur = conn.execute(
                    "SELECT m.chat_id,m.local_id,m.db_shard,m.content FROM _new_keys n "
                    "CROSS JOIN messages m WHERE m.chat_id=n.chat_id AND m.db_shard=n.db_shard "
                    "AND m.local_id=n.local_id"
                )
        else:
            chats = sorted(self._touched_chats)
            if full:
                conn.execute("DELETE FROM messages_fts")
                conn.commit()
                chats = [r[0] for r in conn.execute(
                    "SELECT chat_id FROM chats ORDER BY chat_id")]
            chats = [c for c in chats if c]
            self._log(f"fts: rebuilding {len(chats):,} chats")
            cur = itertools.chain.from_iterable(
                conn.execute("SELECT chat_id,local_id,db_shard,content FROM messages "
                             "WHERE chat_id=? ORDER BY db_shard,local_id", (c,))
                for c in chats)
        chunk = []
        for chat_id, local_id, db_shard, content in cur:
            text = (content or "")[:cap]
            tok = " ".join(jieba.cut(text, HMM=False)) if text else ""
            chunk.append((fts_rowid(chat_id, db_shard, local_id), tok, chat_id,
                          db_shard, local_id))
            if len(chunk) >= batch:
                conn.executemany(sql, chunk)
                conn.commit()
                total += len(chunk)
                chunk = []
                self._progress()
        if chunk:
            conn.executemany(sql, chunk)
            conn.commit()
            total += len(chunk)
        if incremental:
            for chat_id in self._new_by_chat:
                conn.execute(
                    "INSERT INTO sync_state (source,cursor_ts,cursor_local_id,rows_seen,rows_written,status,updated_at) "
                    "VALUES (?,0,0,0,0,'ok',strftime('%s','now')) ON CONFLICT(source) DO UPDATE SET "
                    "status='ok', updated_at=excluded.updated_at", (f"fts/{chat_id}",))
        self.stats["fts_rows"] = total
        self._log(f"fts: {total:,} rows in {time.time() - t0:.1f}s")

    def _repair_fts(self) -> None:
        """Index the messages rows that never made it into messages_fts.

        Incremental FTS only tokenizes what the *current* run wrote, so a
        process killed between the `messages` commit and the FTS commit leaves
        rows no later sync will ever index (356 rows / 26 chats found on the
        real DB). Walk `messages` once, compare the stable fts rowid and
        tokenize only the holes.
        """
        conn = self.conn
        assert conn is not None
        import jieba

        t0 = time.time()
        have = {r[0] for r in conn.execute("SELECT rowid FROM messages_fts")}
        missing: list[tuple[str, int, int, str | None]] = []
        scanned = 0
        for chat_id, shard, lid, content in conn.execute(
                "SELECT chat_id, db_shard, local_id, content FROM messages"):
            scanned += 1
            if fts_rowid(chat_id, shard, lid) not in have:
                missing.append((chat_id, shard, lid, content))
        self._log(f"fts repair: {len(missing):,} missing of {scanned:,} scanned")
        sql = ("INSERT OR REPLACE INTO messages_fts"
               "(rowid,content_tok,chat_id,db_shard,local_id) VALUES (?,?,?,?,?)")
        chunk: list[tuple[Any, ...]] = []
        total = 0
        for chat_id, shard, lid, content in missing:
            text = (content or "")[:2000]
            tok = " ".join(jieba.cut(text, HMM=False)) if text else ""
            chunk.append((fts_rowid(chat_id, shard, lid), tok, chat_id, shard, lid))
            if len(chunk) >= self.opts.batch_size:
                conn.executemany(sql, chunk)
                conn.commit()
                total += len(chunk)
                chunk = []
        if chunk:
            conn.executemany(sql, chunk)
            conn.commit()
            total += len(chunk)
        self.stats["fts_repaired"] = total
        self.stats["fts_scanned"] = scanned
        self._log(f"fts repair: wrote {total:,} rows in {time.time() - t0:.1f}s")

    # ------------------------------------------------------------ stats
    def _refresh_coverage(self) -> None:
        """Keep coverage.json in step with the DB after a sync writes rows.

        Skip idle sync cycles (watch runs every few seconds) when the snapshot
        already exists; otherwise recompute live messages_total/coverage/pending.
        """
        if self.conn is None or self.cfg is None:
            return
        try:
            from .embed import coverage_snapshot_path, refresh_coverage_snapshot
            model = self.cfg.model.embed_model
            if self._run_written <= 0 and coverage_snapshot_path(self.cfg, model).exists():
                return
            refresh_coverage_snapshot(self.conn, self.cfg, model)
        except Exception:  # noqa: BLE001 - stats must never fail a sync
            pass

    def _finish_stats(self, t0: float) -> None:
        conn = self.conn
        assert conn is not None
        seconds = time.time() - t0
        counts = {}
        if self.opts.collect_counts:
            for table in ("chats", "contacts", "messages", "messages_fts", "sync_state"):
                counts[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        written_keys: list[tuple[str, int, int]] = []
        for chat_id, items in self._new_by_chat.items():
            for shard, local_id in items:
                written_keys.append((str(chat_id), int(shard), int(local_id)))
        self.stats.update({
            "seconds": round(seconds, 1),
            "counts": counts,
            "messages_written": self._run_written,
            "written_keys": written_keys,
            "written_max_create_time": int(self._written_max_ts or 0),
            "limit": self.opts.limit,
            "full": self.opts.full,
        })
        if counts:
            self._log(
                f"done in {seconds:.1f}s — messages {counts['messages']:,}, "
                f"chats {counts['chats']:,}, fts {counts['messages_fts']:,}"
            )
        else:
            self._log(f"done in {seconds:.1f}s — written {self._run_written:,}")

    def _merge_written(self) -> int:
        """Cumulative rows ever written (kept for reporting; per-run delta is _run_written)."""
        conn = self.conn
        assert conn is not None
        return conn.execute(
            "SELECT COALESCE(SUM(rows_written),0) FROM sync_state WHERE source LIKE 'message_%'"
        ).fetchone()[0]


def _open_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    return con
