from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))

from wca import cli  # noqa: E402
from wca.db import init_db  # noqa: E402
from wca.embed import EMBED_SCHEMA  # noqa: E402


class McpStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxmcp-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.work = self.home / "data"
        self.work.mkdir()
        self.db = self.work / "assets.db"
        init_db(self.db)
        con = sqlite3.connect(self.db)
        con.executescript(EMBED_SCHEMA)
        con.execute("INSERT INTO chats(chat_id, md5, display_name, kind) VALUES('c1','m1','Chat','contact')")
        for lid in (1, 2):
            con.execute(
                "INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type,"
                " create_time, is_sender, content, ingest_seq) VALUES('c1',?,0,1,1,?,0,'hi',?)",
                (lid, 1000 + lid, lid))
        con.execute(
            "INSERT INTO chunks(chunk_id,owner_kind,owner_id,seq,chat_id,create_time,text,text_len,model,dim)"
            " VALUES(1,'message','c1:0:1',0,'c1',1001,'hi',2,'BAAI/bge-small-zh-v1.5',4)")
        con.execute(
            "INSERT INTO chunks(chunk_id,owner_kind,owner_id,seq,chat_id,create_time,text,text_len,model,dim)"
            " VALUES(2,'window','c1:0:1000:1:0',0,'c1',1000,'win',3,'BAAI/bge-small-zh-v1.5',4)")
        con.execute("INSERT INTO chunk_members(chunk_id,chat_id,db_shard,local_id,seq,create_time)"
                    " VALUES(2,'c1',0,1,0,1001)")
        con.execute("INSERT INTO chunk_members(chunk_id,chat_id,db_shard,local_id,seq,create_time)"
                    " VALUES(2,'c1',0,2,1,1002)")
        con.execute("INSERT INTO embed_pending(owner_kind,owner_id,reason) VALUES('message','c1:0:2','t')")
        con.commit()
        con.close()
        mdl = self.work / "vectors" / "BAAI__bge-small-zh-v1.5"
        mdl.mkdir(parents=True)
        (mdl / "coverage.json").write_text(json.dumps({
            "messages_total": 1,
            "covered_messages": 0,
            "coverage_pct": 0.0,
            "pending": 0,
            "coverage_as_of": 1700000000,
            "updated_at": "2023-11-14T22:13:20",
        }), encoding="utf-8")
        (self.home / "config.toml").write_text(
            f'[paths]\nwork_dir = "{self.work}"\n', encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {
            "WECHAT_INDEX_HOME": str(self.home),
            "WCA_CONFIG": str(self.home / "config.toml"),
        })
        self._env.start()
        self.mcp = __import__("mcp_server")

    def tearDown(self) -> None:
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_status_returns_snapshot_time_and_live_counts(self) -> None:
        data, text = self.mcp.tool_status({})
        vec = data["vectors"]
        self.assertEqual(vec["snapshot_at"], 1700000000)
        self.assertEqual(vec["snapshot_messages_total"], 1)
        self.assertEqual(vec["snapshot_covered_messages"], 0)
        self.assertEqual(vec["coverage_pct"], 0.0)
        self.assertEqual(vec["messages_total"] if "messages_total" in vec else data["messages"], 2)
        live = vec["live"]
        self.assertEqual(live["messages"], 2)
        self.assertEqual(live["chunks"], 2)
        self.assertEqual(live["pending"], 1)
        self.assertEqual(live["covered_messages"], 2)
        self.assertEqual(live["coverage_pct"], 100.0)
        self.assertIn("实时待嵌入 1", text)
        self.assertIn("快照时间", text)


class KeyImportTests(unittest.TestCase):
    MASTER = "ab" * 32

    def test_normalize_master_key(self) -> None:
        self.assertEqual(cli.normalize_master_key(self.MASTER), self.MASTER)
        self.assertEqual(cli.normalize_master_key("0x" + self.MASTER.upper()), self.MASTER)
        import base64
        b64 = base64.b64encode(bytes.fromhex(self.MASTER)).decode()
        self.assertEqual(cli.normalize_master_key(b64), self.MASTER)
        for bad in ("", "xyz", "ab" * 31, "gg" * 32):
            self.assertIsNone(cli.normalize_master_key(bad))

    def test_keychain_write_and_verify_with_fake_runner(self) -> None:
        calls = []

        def runner(cmd, capture_output=False, text=False):
            calls.append(cmd)
            if "add-generic-password" in cmd:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0,
                                   stdout=json.dumps({"master": self.MASTER}), stderr="")

        payload = cli.import_key_payload("wxid_x_104c", self.MASTER)
        ok, detail = cli.keychain_write_key("svc", "wxid_x_104c", payload, runner=runner)
        self.assertTrue(ok, detail)
        self.assertEqual(detail, "wechat-account:wxid_x_104c")
        self.assertIn("add-generic-password", calls[0])
        self.assertIn("wechat-account:wxid_x_104c", calls[0])
        self.assertEqual(json.loads(calls[0][-1])["master"], self.MASTER)

        def bad_runner(cmd, capture_output=False, text=False):
            if "add-generic-password" in cmd:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=json.dumps({"master": "00" * 32}), stderr="")

        ok2, detail2 = cli.keychain_write_key("svc", "wxid_x_104c", payload, runner=bad_runner)
        self.assertFalse(ok2)
        self.assertIn("verification", detail2)

    def test_cmd_key_import_reads_stdin_and_writes_keychain(self) -> None:
        calls = []

        def runner(cmd, capture_output=False, text=False):
            calls.append(cmd)
            if "add-generic-password" in cmd:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0,
                                   stdout=json.dumps({"master": self.MASTER}), stderr="")

        args = SimpleNamespace(
            config=None, app=None, account="wxid_x_104c", service="svc",
            stdin=True, json=True, home=None, runner=runner,
        )
        fake_cfg = SimpleNamespace(raw={})
        with mock.patch.object(cli, "_cfg", return_value=fake_cfg), \
                mock.patch.object(cli, "detect_wechat_version",
                                  return_value={"supported": True, "status": "supported",
                                                "version": "4.2.0"}), \
                mock.patch("sys.stdin", io.StringIO(self.MASTER + "\n")), \
                mock.patch("builtins.print") as printed:
            rc = cli.cmd_key_import(args)
        self.assertEqual(rc, 0)
        self.assertTrue(calls)
        self.assertIn("wechat-account:wxid_x_104c", calls[0])
        out = " ".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn('"ok": true', out)

    def test_parser_has_key_import(self) -> None:
        ap = cli.build_parser()
        args = ap.parse_args(["key-import", "--account", "wxid_x", "--stdin"])
        self.assertIs(args.func, cli.cmd_key_import)
        self.assertEqual(args.account, "wxid_x")


if __name__ == "__main__":
    unittest.main()
