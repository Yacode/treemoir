from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import people, webui  # noqa: E402


class PhaseBWebTests(unittest.TestCase):
    def test_accepts_gzip(self) -> None:
        self.assertTrue(webui._accepts_gzip("gzip, deflate"))
        self.assertTrue(webui._accepts_gzip("br, gzip;q=0.5"))
        self.assertFalse(webui._accepts_gzip("gzip;q=0"))
        self.assertFalse(webui._accepts_gzip("br"))
        self.assertFalse(webui._accepts_gzip(""))

    def test_static_asset_gzip_etag_and_invalidation(self) -> None:
        d = Path(tempfile.mkdtemp(prefix="w3static-"))
        try:
            f = d / "app.js"
            f.write_text("console.log('hello');" * 200, encoding="utf-8")
            raw, gz, etag = webui._load_static_asset(f)
            self.assertEqual(len(raw), len("console.log('hello');" * 200))
            self.assertIsNotNone(gz)
            self.assertLess(len(gz), len(raw))
            self.assertTrue(etag.startswith('"') and etag.endswith('"'))
            raw2, gz2, etag2 = webui._load_static_asset(f)
            self.assertEqual(etag, etag2)
            self.assertIs(raw2, raw)
            f.write_text("console.log('changed');" * 200, encoding="utf-8")
            raw3, _, etag3 = webui._load_static_asset(f)
            self.assertNotEqual(etag, etag3)
            self.assertNotEqual(raw3, raw)
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_brief_person_trimmed(self) -> None:
        item = {
            "id": "p1", "name": "张三", "display_name": "张三", "total": 12,
            "summary": "x" * 300, "stats": {"total": 12, "last": "2026-12-01", "me": 5},
            "tags": ["朋友"],
        }
        b = people._brief_person(item)
        self.assertNotIn("total", b["stats"])
        self.assertEqual(b["stats"]["last"], "2026-12-01")
        self.assertEqual(len(b["summary"]), 160)
        self.assertEqual(item["summary"], "x" * 300)

    def test_people_cache_sig_ignores_empty_wal(self) -> None:
        d = Path(tempfile.mkdtemp(prefix="w3sig-"))
        try:
            db = d / "people.sqlite"
            db.write_bytes(b"x")
            wal = d / "people.sqlite-wal"
            wal.write_bytes(b"")
            s1 = people._people_cache_sig(db)
            time.sleep(0.01)
            wal.write_bytes(b"")
            s2 = people._people_cache_sig(db)
            self.assertEqual(s1, s2)
            # 3.3.4: WAL/mtime writes must not invalidate the stable DB fingerprint.
            wal.write_bytes(b"changes")
            db.write_bytes(b"updated-same-inode")
            s3 = people._people_cache_sig(db)
            self.assertEqual(s1, s3)
            # Explicit cache clear still resets cached entries.
            people._people_cache_put(("k",), 1)
            self.assertIsNotNone(people._people_cache_get(("k",)))
            people._clear_people_cache()
            self.assertIsNone(people._people_cache_get(("k",)))
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
