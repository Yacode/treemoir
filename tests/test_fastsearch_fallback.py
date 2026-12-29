from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca.config import Config, ModelConfig  # noqa: E402
from wca.db import init_db  # noqa: E402
from wca.paths import Paths  # noqa: E402
from wca.search import SearchOptions, Searcher  # noqa: E402

BINARY = ROOT / "engine" / "bin" / "wxidx-search"


def make_cfg(tmp: Path):
    work = tmp / "work"
    work.mkdir(parents=True, exist_ok=True)
    paths = Paths(wechat_root=tmp / "wx", plain_db=tmp / "plain",
                  mcp_index=tmp / "mcp", mcp_keys=tmp / "keys", work_dir=work)
    return Config(paths=paths, model=ModelConfig(embed_model="test-model", embed_dim=4)), work


class SearchFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxfs-"))
        self.cfg, self.work = make_cfg(self.tmp)
        self.db = self.work / "assets.db"
        init_db(self.db)
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO chats(chat_id, md5, display_name, kind) VALUES('c1','m1','Chat','contact')")
        con.execute(
            "INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type, create_time,"
            " is_sender, content, ingest_seq) VALUES('c1',1,0,1,1,1000,0,'hello world',1)")
        con.execute(
            "INSERT INTO messages_fts(rowid, content_tok, chat_id, db_shard, local_id)"
            " VALUES(101,'hello world','c1',0,1)")
        con.commit()
        con.close()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _search(self) -> dict:
        s = Searcher(self.cfg, SearchOptions(query="hello", mode="fts", limit=5), db_path=self.db)
        return s.run()

    def test_empty_fast_result_falls_back_to_sqlite_fts(self) -> None:
        with mock.patch("wca.fastsearch.search", return_value={
            "rows": [], "operator": "and", "total": 0, "capped": False,
            "engine": "fast", "stale": False,
        }):
            res = self._search()
        self.assertEqual(len(res["hits"]), 1)
        self.assertEqual(res["hits"][0]["local_id"], 1)
        self.assertIsNone(res["info"]["fts"].get("engine"))
        self.assertEqual(res["info"]["fts"]["fast_fallback"], "empty")
        self.assertEqual(res["info"]["fts"]["rows"], 1)

    def test_stale_fast_result_falls_back_to_sqlite_fts(self) -> None:
        stale_row = {
            "chat_id": "c1", "db_shard": 0, "local_id": 1, "create_time": 1000,
            "base_type": 1, "appmsg_type": None, "sender_name": "", "sender_username": "",
            "is_sender": 0, "content": "hello world", "rank": -1.0, "chat_name": "Chat",
            "who": "?",
        }
        with mock.patch("wca.fastsearch.search", return_value={
            "rows": [stale_row], "operator": "and", "total": 1, "capped": False,
            "engine": "fast", "stale": True,
        }):
            res = self._search()
        self.assertEqual(len(res["hits"]), 1)
        self.assertEqual(res["info"]["fts"]["fast_fallback"], "stale")
        self.assertEqual(res["info"]["fts"]["rows"], 1)

    def test_fresh_non_empty_fast_result_is_used(self) -> None:
        fresh_row = {
            "chat_id": "c1", "db_shard": 0, "local_id": 1, "create_time": 1000,
            "base_type": 1, "appmsg_type": None, "sender_name": "", "sender_username": "",
            "is_sender": 0, "content": "hello world", "rank": -1.0, "chat_name": "Chat",
            "who": "?",
        }
        with mock.patch("wca.fastsearch.search", return_value={
            "rows": [fresh_row], "operator": "and", "total": 1, "capped": False,
            "engine": "fast", "stale": False,
        }):
            res = self._search()
        self.assertEqual(len(res["hits"]), 1)
        self.assertEqual(res["info"]["fts"]["engine"], "fast")
        self.assertNotIn("fast_fallback", res["info"]["fts"])


@unittest.skipUnless(BINARY.is_file() and os.access(BINARY, os.X_OK),
                     "wxidx-search binary not built")
class FastsearchDaemonWatermarkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxfsd-"))
        self.db = self.tmp / "assets.db"
        self.dir = self.tmp / "fast"
        self.dir.mkdir()
        init_db(self.db)
        self._insert_chat()
        self._insert_msg(1, 1000, "first message", 1)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _insert_chat(self) -> None:
        con = sqlite3.connect(self.db)
        con.execute("INSERT OR IGNORE INTO chats(chat_id, md5, display_name, kind)"
                    " VALUES('c1','m1','Chat','contact')")
        con.commit()
        con.close()

    def _insert_msg(self, local_id: int, ts: int, content: str, seq: int) -> None:
        con = sqlite3.connect(self.db)
        con.execute(
            "INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type, create_time,"
            " is_sender, content, ingest_seq) VALUES('c1',?,0,1,1,?,0,?,?)",
            (local_id, ts, content, seq))
        con.commit()
        con.close()

    def _info(self) -> dict:
        out = subprocess.run(
            [str(BINARY), "info", "--dir", str(self.dir)], capture_output=True, text=True, timeout=10)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def _wait_socket(self, path: Path, proc: subprocess.Popen, timeout: float = 6.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read().decode("utf-8", "replace") if proc.stdout else ""
                self.fail(f"searchd exited early rc={proc.returncode}: {out}")
            if path.exists():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.2)
                        s.connect(str(path))
                        s.sendall(b"PING\n")
                        if s.recv(16).startswith(b"PONG"):
                            return
                except OSError:
                    pass
            time.sleep(0.05)
        self.fail("searchd socket did not become ready")

    def _query(self, sock: Path, token: str, want: int = 10) -> tuple[list[str], dict]:
        hex_tok = token.encode("utf-8").hex()
        line = f"Q\t\t\t\t\t\t\t0\t{want}\t{hex_tok}\n".encode("utf-8")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(3.0)
            s.connect(str(sock))
            s.sendall(line)
            fh = s.makefile("rb")
            head = fh.readline().decode("utf-8", "replace").split("\t")
            if not head or head[0] != "OK":
                self.fail(f"bad daemon reply: {head}")
            n = int(head[4])
            lines = [fh.readline().decode("utf-8", "replace").rstrip("\r\n") for _ in range(n)]
        stale = len(head) > 5 and head[5].strip() == "1"
        return lines, {"head": head, "stale": stale}

    def test_delta_uses_ingest_watermark_and_catches_old_timestamp(self) -> None:
        out = subprocess.run(
            [str(BINARY), "build", "--db", str(self.db), "--dir", str(self.dir)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        info = self._info()
        self.assertEqual((info["docs"], info["build_seq"]), (1, 1))
        # A late-arriving message whose create_time is OLDER than the index build
        # timestamp still gets a higher ingest_seq and must appear via delta.
        self._insert_msg(2, 500, "lateword arrives now", 2)
        sock = self.dir / "search.sock"
        proc = subprocess.Popen(
            [str(BINARY), "serve", "--db", str(self.db), "--dir", str(self.dir),
             "--socket", str(sock)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            self._wait_socket(sock, proc)
            # Give the initial delta load/refresh a moment to read the new row.
            deadline = time.time() + 3.0
            hits: list[str] = []
            meta: dict = {}
            while time.time() < deadline:
                hits, meta = self._query(sock, "lateword")
                if hits:
                    break
                time.sleep(0.1)
            self.assertEqual(len(hits), 1, meta)
            fields = hits[0].split("\t")
            self.assertEqual(int(fields[3]), 2)
            self.assertEqual(bytes.fromhex(fields[10]).decode("utf-8"), "lateword arrives now")
            self.assertFalse(meta["stale"])
            self.assertEqual(info["build_seq"], 1)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def test_delta_over_threshold_triggers_background_rebuild(self) -> None:
        out = subprocess.run(
            [str(BINARY), "build", "--db", str(self.db), "--dir", str(self.dir)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self._info()["build_seq"], 1)
        self._insert_msg(2, 500, "rebuild me", 2)
        self._insert_msg(3, 600, "rebuild me too", 3)
        sock = self.dir / "search.sock"
        env = dict(os.environ, WXIDX_REBUILD_DELTA="1")
        proc = subprocess.Popen(
            [str(BINARY), "serve", "--db", str(self.db), "--dir", str(self.dir),
             "--socket", str(sock)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        try:
            self._wait_socket(sock, proc)
            deadline = time.time() + 10.0
            seq = 1
            while time.time() < deadline:
                try:
                    seq = int(self._info().get("build_seq", 1))
                except Exception:
                    seq = 1
                if seq >= 3:
                    break
                time.sleep(0.15)
            self.assertGreaterEqual(seq, 3, "daemon did not rebuild index after delta threshold")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
