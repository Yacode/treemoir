from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca.config import Config, ModelConfig  # noqa: E402
from wca.db import init_db  # noqa: E402
from wca.paths import Paths  # noqa: E402
from wca.sync import Sync, SyncOptions  # noqa: E402
from wca.watch import Watch, WatchOptions  # noqa: E402


def build_mirror(tmp: Path):
    wx = tmp / "wechat" / "wxid_test_104c"
    wx.mkdir(parents=True)
    plain = tmp / "plain"
    (plain / "contact").mkdir(parents=True)
    (plain / "session").mkdir(parents=True)
    (plain / "message").mkdir(parents=True)
    con = sqlite3.connect(plain / "contact" / "contact.db.sqlite")
    con.execute(
        "CREATE TABLE contact(id INTEGER PRIMARY KEY, username TEXT, local_type INTEGER,"
        " alias TEXT, remark TEXT, nick_name TEXT, delete_flag INTEGER,"
        " description TEXT, head_img_md5 TEXT)")
    con.execute("INSERT INTO contact VALUES(1,'wxid_test','1','','','Me',0,'','')")
    con.execute("INSERT INTO contact VALUES(2,'wxid_friend','1','','','Friend',0,'','')")
    con.execute("CREATE TABLE chatroom_member(room_id INTEGER, member_id INTEGER)")
    con.commit()
    con.close()
    con = sqlite3.connect(plain / "session" / "session.db.sqlite")
    con.execute(
        "CREATE TABLE SessionTable(username TEXT, is_hidden INTEGER, summary TEXT,"
        " last_timestamp INTEGER, last_msg_type INTEGER, last_msg_sender INTEGER,"
        " last_sender_display_name TEXT)")
    con.execute("INSERT INTO SessionTable VALUES('wxid_friend',0,'',100,1,0,'')")
    con.commit()
    con.close()
    md5 = hashlib.md5(b"wxid_friend").hexdigest()
    con = sqlite3.connect(plain / "message" / "message_0.db.sqlite")
    con.execute("CREATE TABLE Name2Id(rowid INTEGER PRIMARY KEY, user_name TEXT)")
    con.execute("INSERT INTO Name2Id VALUES(1,'wxid_friend')")
    table = f"Msg_{md5}"
    con.execute(
        f'CREATE TABLE "{table}"(local_id INTEGER PRIMARY KEY, server_id INTEGER,'
        " local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER,"
        " status INTEGER, message_content TEXT, packed_info_data BLOB,"
        " WCDB_CT_message_content INTEGER)")
    con.execute(
        f'INSERT INTO "{table}" VALUES(1,1,1,0,1,1000,0,"hello world",NULL,NULL)')
    con.commit()
    con.close()
    work = tmp / "work"
    work.mkdir()
    paths = Paths(wechat_root=wx, plain_db=plain, mcp_index=tmp / "mcp",
                  mcp_keys=tmp / "keys", work_dir=work)
    cfg = Config(paths=paths, model=ModelConfig(embed_model="test-model", embed_dim=4))
    return cfg, table, plain


class SyncIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxsync-"))
        self.cfg, self.table, self.plain = build_mirror(self.tmp)
        self.work = self.cfg.paths.work_dir
        self.db = self.work / "assets.db"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add_source_row(self, local_id: int, create_time: int, content: str) -> None:
        con = sqlite3.connect(self.plain / "message" / "message_0.db.sqlite")
        con.execute(
            f'INSERT INTO "{self.table}" VALUES(?,?,1,0,1,?,0,?,NULL,NULL)',
            (local_id, local_id, create_time, content))
        con.commit()
        con.close()

    def _sync(self) -> dict:
        opts = SyncOptions(quiet=True, fts=True, count_rows=False, collect_counts=False)
        return Sync(self.cfg, opts, echo=lambda _m: None).run()

    def test_sync_returns_written_keys_and_bumps_ingest_seq(self) -> None:
        stats = self._sync()
        self.assertEqual(stats["written_keys"], [("wxid_friend", 0, 1)])
        self.assertEqual(stats["written_max_create_time"], 1000)
        con = sqlite3.connect(self.db)
        row = con.execute(
            "SELECT local_id, create_time, ingest_seq FROM messages").fetchone()
        self.assertEqual(row, (1, 1000, 1))
        con.close()
        cov_path = self.work / "vectors" / "test-model" / "coverage.json"
        self.assertTrue(cov_path.is_file())
        cov = json.loads(cov_path.read_text(encoding="utf-8"))
        self.assertEqual((cov["messages_total"], cov["covered_messages"], cov["pending"]), (1, 0, 0))

        # A late-arriving row with an OLD create_time still gets a higher ingest seq
        # and is reported by Sync so pending is driven by identity, not timestamps.
        self._add_source_row(2, 500, "late old message")
        stats2 = self._sync()
        self.assertEqual(stats2["written_keys"], [("wxid_friend", 0, 2)])
        self.assertEqual(stats2["written_max_create_time"], 500)
        con = sqlite3.connect(self.db)
        rows = con.execute(
            "SELECT local_id, create_time, ingest_seq FROM messages ORDER BY ingest_seq").fetchall()
        self.assertEqual(rows, [(1, 1000, 1), (2, 500, 2)])
        con.close()
        cov2 = json.loads(cov_path.read_text(encoding="utf-8"))
        self.assertEqual(cov2["messages_total"], 2)

    def test_watch_enqueues_pending_from_written_keys_including_late_rows(self) -> None:
        watch = Watch(self.cfg, WatchOptions(refresh=False, sources=()))
        res = watch._cycle_messages("test")
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res["new"], 1)
        con = sqlite3.connect(self.db)
        pending = con.execute(
            "SELECT owner_kind, owner_id FROM embed_pending").fetchall()
        self.assertEqual(pending, [("message", "wxid_friend:0:1")])
        con.close()

        self._add_source_row(2, 50, "late 1970 message")
        res2 = watch._cycle_messages("test")
        assert res2 is not None
        self.assertEqual(res2["new"], 1)
        con = sqlite3.connect(self.db)
        pending2 = sorted(con.execute(
            "SELECT owner_kind, owner_id FROM embed_pending").fetchall())
        self.assertEqual(pending2, [("message", "wxid_friend:0:1"),
                                    ("message", "wxid_friend:0:2")])
        con.close()
        # Watcher latency for a late row is measured from its real create_time
        # (stored in written_max_create_time), not from a _now_ fallback.
        self.assertIn("latency_max_seconds", watch.state)

    def test_init_db_migrates_old_messages_table_with_ingest_seq(self) -> None:
        legacy = self.tmp / "legacy.db"
        schema = (ROOT / "engine" / "schema.sql").read_text(encoding="utf-8")
        # Drop the ingest_seq column and the 3-line index comment/DDL block.
        cleaned = []
        skip = False
        for ln in schema.splitlines():
            if ln.startswith("-- Ingest watermark"):
                skip = True
                continue
            if skip:
                if ln.strip().startswith("ON messages(ingest_seq);"):
                    skip = False
                continue
            if "ingest_seq" in ln:
                continue
            cleaned.append(ln)
        con = sqlite3.connect(legacy)
        con.executescript("\n".join(cleaned))
        con.commit()
        con.close()
        init_db(legacy)
        con = sqlite3.connect(legacy)
        cols = {r[1] for r in con.execute("PRAGMA table_info(messages)")}
        idx = [r[1] for r in con.execute("PRAGMA index_list(messages)")]
        con.close()
        self.assertIn("ingest_seq", cols)
        self.assertIn("messages_ingest_idx", idx)


if __name__ == "__main__":
    unittest.main()
