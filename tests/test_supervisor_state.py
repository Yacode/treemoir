from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/appsupport"))
sys.path.insert(0, str(ROOT / "engine/src"))

import supervisor as sup_mod  # noqa: E402


class MediaProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxsup-"))
        (self.tmp / "data").mkdir(parents=True, exist_ok=True)
        (self.tmp / "logs").mkdir(parents=True, exist_ok=True)
        (self.tmp / "config.toml").write_text("# test\n", encoding="utf-8")
        self.db = self.tmp / "data/assets.db"
        con = sqlite3.connect(self.db)
        con.execute(
            "CREATE TABLE attachments (attachment_id INTEGER PRIMARY KEY, kind TEXT,"
            " decrypt_state TEXT, decoded_path TEXT, meta_json TEXT, thumb_path TEXT,"
            " ocr_status TEXT)")
        rows = [
            # decoded + thumb + ocr done
            ("image", "v2_locked", "/d/1.jpg", "{}", "/t/1.jpg", "done"),
            # decoded + thumb + ocr none (pending)
            ("image", "v2_locked", "/d/2.jpg", "{}", "/t/2.jpg", "none"),
            # decode error (failed decode, no thumb)
            ("image", "v2_locked", None, '{"decode_error":"bad"}', None, "none"),
            # pending decode (no thumb)
            ("image", "v2_locked", None, "{}", None, "none"),
            # plain + thumb, ocr failed
            ("image", "plain", None, "{}", "/t/5.jpg", "failed"),
            # non-image ignored
            ("file", "plain", None, "{}", None, "none"),
        ]
        con.executemany(
            "INSERT INTO attachments(kind, decrypt_state, decoded_path, meta_json,"
            " thumb_path, ocr_status) VALUES(?,?,?,?,?,?)", rows)
        con.commit()
        con.close()
        setup = {
            "configPath": str(self.tmp / "config.toml"),
            "wechatApp": "",
            "wechatVersion": {"version": None, "build": None, "status": "ok", "supported": True},
            "configExists": True,
            "assetsExists": True,
            "error": None,
        }
        with mock.patch.object(sup_mod, "ensure_config", return_value=setup), \
                mock.patch.object(sup_mod, "app_home", return_value=self.tmp):
            self.sup = sup_mod.Supervisor()

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_media_progress_single_query_and_cache_file(self) -> None:
        self.assertIsNone(self.sup._load_media_progress())
        prog = self.sup._media_progress_counts(0.0, force=True)
        self.assertIsNotNone(prog)
        assert prog is not None
        self.assertEqual(prog["v2_total"], 4)
        self.assertEqual(prog["v2_decoded"], 2)
        self.assertEqual(prog["v2_failed"], 1)
        self.assertEqual(prog["v2_pending"], 1)
        self.assertEqual(prog["ocr_total"], 3)      # decoded/plain with thumb
        self.assertEqual(prog["ocr_done"], 1)
        self.assertEqual(prog["ocr_failed"], 1)
        self.assertEqual(prog["ocr_pending"], 1)
        self.assertEqual(prog["phase"], "decode")
        saved = json.loads((self.tmp / "data/media_progress.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["v2_total"], 4)
        # Cached load returns the same snapshot without touching SQLite.
        loaded = self.sup._load_media_progress()
        assert loaded is not None
        self.assertEqual(loaded["v2_pending"], 1)

    def test_write_state_never_calls_media_counts_and_keeps_fields(self) -> None:
        self.sup._media_progress = {
            "phase": "done", "v2_total": 10, "v2_decoded": 10, "v2_failed": 0,
            "v2_pending": 0, "ocr_total": 8, "ocr_done": 8, "ocr_failed": 0,
            "ocr_pending": 0, "updatedAt": "2026-01-01T00:00:00+08:00",
        }
        with mock.patch.object(self.sup, "_media_progress_counts",
                               side_effect=AssertionError("hot path must not scan attachments")):
            self.sup.ready = True
            self.sup._write_state(force=True)
        data = json.loads((self.tmp / "runtime.json").read_text(encoding="utf-8"))
        self.assertTrue(data["ready"])
        self.assertTrue(data["token"])
        self.assertEqual(data["media"]["progress"]["phase"], "done")
        self.assertEqual(data["media"]["progress"]["v2_total"], 10)
        self.assertEqual(data["media"]["progress"]["ocr_done"], 8)
        for key in ("status", "pid", "restarts", "lastDoneAt", "error"):
            self.assertIn(key, data["media"])
        self.assertIn("vectorSearch", data)

    def test_write_state_ready_token_does_not_need_media_cache(self) -> None:
        self.sup._media_progress = None
        with mock.patch.object(self.sup, "_media_progress_counts",
                               side_effect=AssertionError("hot path must not scan attachments")):
            self.sup.ready = True
            self.sup._write_state(force=True)
        data = json.loads((self.tmp / "runtime.json").read_text(encoding="utf-8"))
        self.assertTrue(data["ready"])
        self.assertTrue(data["token"])
        self.assertIsNone(data["media"]["progress"])


if __name__ == "__main__":
    unittest.main()
