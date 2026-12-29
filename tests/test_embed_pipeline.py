from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca.config import Config, ModelConfig  # noqa: E402
from wca.db import init_db  # noqa: E402
from wca.embed import (  # noqa: E402
    EMBED_SCHEMA,
    Embedder,
    EmbedOptions,
    VectorStore,
    build_hnsw_for_store,
    coverage_from_snapshot,
    coverage_snapshot_path,
    refresh_coverage_snapshot,
)
from wca.paths import Paths  # noqa: E402


class FakeModel:
    """Deterministic 4-dim encoder (no ONNX/model files needed)."""

    def __init__(self, dim: int = 4):
        self.dim = dim
        self.model_name = "test-model"
        self.calls = 0

    def encode(self, texts, batch_size: int = 32, normalize: bool = True):
        self.calls += 1
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            v = np.frombuffer(digest[: self.dim * 4], dtype=np.uint32).astype(np.float32) % 97 + 1
            out[i] = v
        if normalize and len(texts):
            out /= np.linalg.norm(out, axis=1, keepdims=True)
        return out


def make_cfg(tmp: Path, model: str = "test-model", dim: int = 4):
    work = tmp / "work"
    work.mkdir(parents=True, exist_ok=True)
    paths = Paths(wechat_root=tmp / "wx", plain_db=tmp / "plain",
                  mcp_index=tmp / "mcp", mcp_keys=tmp / "keys", work_dir=work)
    cfg = Config(paths=paths, model=ModelConfig(embed_model=model, embed_dim=dim))
    return cfg, work


class EmbedPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxemb-"))
        self.cfg, self.work = make_cfg(self.tmp)
        self.db = self.work / "assets.db"
        init_db(self.db)
        con = sqlite3.connect(self.db)
        con.execute(
            "INSERT INTO chats(chat_id, md5, display_name, kind) VALUES('c1','m1','Chat','contact')")
        for lid, ts, body in [(1, 1000, "你好世界"), (2, 1100, "今天天气不错")]:
            con.execute(
                "INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type,"
                " create_time, is_sender, content, ingest_seq) VALUES(?,?,0,1,1,?,0,?,?)",
                ("c1", lid, ts, body, lid))
        con.commit()
        con.close()
        self.model = FakeModel()
        self._env = mock.patch.dict(os.environ, {
            "WCA_FAISS_SNAPSHOT_DELTA": "100",
            "WCA_COMPACT_ORPHANS": "1000",
        })
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self) -> dict:
        emb = Embedder(self.cfg, EmbedOptions(months=0, quiet=True, batch_size=4))
        emb.model = self.model  # bypass ONNX model loading
        return emb.run()

    def _add_message(self, lid: int, ts: int, body: str, shard: int = 0) -> None:
        con = sqlite3.connect(self.db)
        con.execute(
            "INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type,"
            " create_time, is_sender, content, ingest_seq) VALUES('c1',?,?,1,1,?,0,?,?)",
            (lid, shard, ts, body, lid))
        con.commit()
        con.close()

    def test_incremental_embed_no_snapshot_rewrite_window_replace_and_coverage(self) -> None:
        out1 = self._run()
        self.assertEqual(out1["status"]["chunks"], 1)
        vec_dir = self.work / "vectors" / "test-model"
        idx = vec_dir / "index.faiss"
        self.assertTrue(idx.is_file())
        cov = json.loads(coverage_snapshot_path(self.cfg, "test-model").read_text(encoding="utf-8"))
        self.assertEqual((cov["messages_total"], cov["covered_messages"]), (2, 2))
        self.assertEqual(cov["coverage_pct"], 100.0)
        self.assertEqual(cov["pending"], 0)

        con = sqlite3.connect(self.db)
        chunk1, owner1, text1 = con.execute(
            "SELECT chunk_id, owner_id, text FROM chunks WHERE owner_kind='window'").fetchone()
        self.assertTrue(owner1.startswith("c1:0:1000:1:"), owner1)
        # owner_id includes db_shard: a different shard must not collide.
        self.assertNotEqual(owner1, "c1:1000:1:0")
        con.close()
        stat1 = idx.stat()

        # A new message joins the chat after the existing window was persisted.
        # Windows are append-only: the old chunk stays valid and the new message
        # becomes a fresh chunk, so NO vector row is orphaned and index.faiss is
        # not rewritten.
        self._add_message(3, 1200, "新增消息")
        out2 = self._run()
        stat2 = idx.stat()
        self.assertEqual((stat1.st_mtime_ns, stat1.st_size), (stat2.st_mtime_ns, stat2.st_size),
                         "incremental embed must not rewrite index.faiss below threshold")
        self.assertEqual(out2["status"]["vectors"], 2)
        con = sqlite3.connect(self.db)
        rows = con.execute(
            "SELECT chunk_id, owner_id, text FROM chunks WHERE owner_kind='window' ORDER BY chunk_id").fetchall()
        self.assertEqual(len(rows), 2, "new message must create a new append-only window chunk")
        self.assertEqual(int(rows[0][0]), int(chunk1))
        self.assertEqual(rows[0][1], owner1)
        chunk2, owner2, text2 = rows[1]
        self.assertNotEqual(owner2, owner1)
        self.assertNotEqual(int(chunk2), int(chunk1))
        self.assertIn("新增消息", text2)
        old_members = con.execute(
            "SELECT chat_id, db_shard, local_id FROM chunk_members WHERE chunk_id=? ORDER BY seq",
            (chunk1,)).fetchall()
        self.assertEqual([tuple(m) for m in old_members], [("c1", 0, 1), ("c1", 0, 2)])
        members = con.execute(
            "SELECT chat_id, db_shard, local_id FROM chunk_members WHERE chunk_id=? ORDER BY seq",
            (chunk2,)).fetchall()
        self.assertEqual([tuple(m) for m in members], [("c1", 0, 3)])
        # vectors and ids stay 1:1 with chunks (no orphan vector leaked)
        self.assertEqual(VectorStore(vec_dir, 4, "test-model").count(), 2)
        con.close()
        cov2 = json.loads(coverage_snapshot_path(self.cfg, "test-model").read_text(encoding="utf-8"))
        self.assertEqual((cov2["messages_total"], cov2["covered_messages"], cov2["coverage_pct"]),
                         (3, 3, 100.0))

        # The exact FlatIP snapshot + tail path finds the new chunk without rewrite.
        store = VectorStore(vec_dir, 4, "test-model")
        q = self.model.encode([text2])[0:1]
        scores, ids = store.open_index().search(q, 3)
        self.assertEqual(int(ids[0][0]), int(chunk2))
        self.assertEqual(idx.stat().st_mtime_ns, stat1.st_mtime_ns)

        # Late-arriving old-timestamp message: the per-chat signature must detect it
        # and embed it once as its own fresh window (no rewrite of existing chunks).
        self._add_message(4, 1050, "迟到的旧消息")
        out3 = self._run()
        self.assertEqual(out3["status"]["chunks"], 3)
        con = sqlite3.connect(self.db)
        rows = con.execute(
            "SELECT chunk_id, text FROM chunks WHERE owner_kind='window' ORDER BY chunk_id").fetchall()
        self.assertEqual(len(rows), 3)
        self.assertIn("迟到的旧消息", rows[2][1])
        members = con.execute(
            "SELECT local_id FROM chunk_members WHERE chunk_id=? ORDER BY create_time, local_id",
            (rows[2][0],)).fetchall()
        self.assertEqual([int(m[0]) for m in members], [4])
        con.close()
        cov3 = json.loads(coverage_snapshot_path(self.cfg, "test-model").read_text(encoding="utf-8"))
        self.assertEqual((cov3["messages_total"], cov3["covered_messages"]), (4, 4))

        # Re-running with no new data embeds nothing and leaves the store untouched.
        before = store.count()
        self.assertEqual(before, 3)
        self._run()
        self.assertEqual(VectorStore(vec_dir, 4, "test-model").count(), 3)

        # Simulate a killed run: append 600 orphan vectors (> old default 500)
        # whose ids have no chunk row.
        orphan_store = VectorStore(vec_dir, 4, "test-model")
        orphan_vecs = np.random.default_rng(7).random((600, 4), dtype=np.float32)
        orphan_store.append(np.arange(900001, 900601, dtype=np.int64), orphan_vecs)
        orphan_store.close()
        self.assertEqual(VectorStore(vec_dir, 4, "test-model").count(), 603)
        # Build an HNSW snapshot before compaction so we can verify it is preserved.
        self.assertTrue(build_hnsw_for_store(VectorStore(vec_dir, 4, "test-model"),
                                             progress=False).get("ok"))

        # Default threshold (50000 / 5%) leaves 600 orphans alone even though the
        # old default (500) would have triggered a full rewrite: HNSW stays put.
        with mock.patch.dict(os.environ, {"WCA_COMPACT_ORPHANS_RATIO": "0.05"}):
            os.environ.pop("WCA_COMPACT_ORPHANS", None)
            self._run()
        self.assertEqual(VectorStore(vec_dir, 4, "test-model").count(), 603)
        self.assertTrue((vec_dir / "hnsw.faiss").is_file())

        # Explicit/threshold compaction drops orphans, aligns both files and
        # rebuilds (does not delete) the HNSW snapshot.
        with mock.patch.dict(os.environ, {"WCA_COMPACT_ORPHANS": "1",
                                          "WCA_COMPACT_ORPHANS_RATIO": "0.05",
                                          "WCA_COMPACT_REBUILD_HNSW": "1"}):
            self._run()
        after = VectorStore(vec_dir, 4, "test-model")
        self.assertEqual(after.count(), 3)
        self.assertEqual(after.vec_path.stat().st_size, 3 * 4 * 4)
        self.assertEqual(after.id_path.stat().st_size, 3 * 8)
        self.assertTrue(after.hnsw_path.is_file(), "compact must preserve/rebuild HNSW")
        self.assertIsNotNone(after.open_hnsw())
        meta = json.loads(after.meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta.get("hnsw_count"), 3)
        self.assertEqual(meta.get("faiss_count"), 3)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT count(*) FROM chunks WHERE owner_kind='window'").fetchone()[0], 3)
        con.close()

    def test_pending_queue_processed_and_pending_count_refreshed(self) -> None:
        con = sqlite3.connect(self.db)
        con.executescript(EMBED_SCHEMA)
        con.execute("INSERT INTO embed_pending(owner_kind, owner_id, reason) VALUES('message','c1:0:1','test')")
        con.commit()
        con.close()
        out = self._run()
        self.assertGreaterEqual(out["rows_embedded"], 1)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT count(*) FROM embed_pending").fetchone()[0], 0)
        self.assertEqual(con.execute(
            "SELECT count(*) FROM chunks WHERE owner_kind='message' AND owner_id='c1:0:1'"
        ).fetchone()[0], 1)
        con.close()
        cov = json.loads(coverage_snapshot_path(self.cfg, "test-model").read_text(encoding="utf-8"))
        self.assertEqual(cov["pending"], 0)
        self.assertEqual((cov["messages_total"], cov["covered_messages"]), (2, 2))


class CoverageSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxcov-"))
        self.cfg, self.work = make_cfg(self.tmp)
        self.db = self.work / "assets.db"
        init_db(self.db)
        self.con = sqlite3.connect(self.db)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(EMBED_SCHEMA)
        self.con.execute(
            "INSERT INTO chats(chat_id, md5, display_name, kind) VALUES('c1','m1','Chat','contact')")
        for lid in range(1, 5):
            self.con.execute(
                "INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type,"
                " create_time, is_sender, content, ingest_seq) VALUES('c1',?,0,1,1,?,0,'m',?)",
                (lid, 1000 + lid * 100, lid))

    def tearDown(self) -> None:
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_refresh_recomputes_messages_total_covered_and_pending(self) -> None:
        c = self.con
        # message chunk covers message 1
        c.execute("INSERT INTO chunks(chunk_id,owner_kind,owner_id,seq,chat_id,create_time,text,text_len,model,dim)"
                  " VALUES(1,'message','c1:0:1',0,'c1',1100,'x',1,'test-model',4)")
        # window chunk covers messages 2 and 3
        c.execute("INSERT INTO chunks(chunk_id,owner_kind,owner_id,seq,chat_id,create_time,text,text_len,model,dim)"
                  " VALUES(2,'window','c1:0:1200:2:0',0,'c1',1200,'y',1,'test-model',4)")
        for lid in (2, 3):
            c.execute("INSERT INTO chunk_members(chunk_id,chat_id,db_shard,local_id,seq,create_time)"
                      " VALUES(2,'c1',0,?,?,?)", (lid, lid, 1000 + lid * 100))
        c.execute("INSERT INTO embed_pending(owner_kind,owner_id,reason) VALUES('message','c1:0:4','t')")
        c.execute("INSERT INTO embed_pending(owner_kind,owner_id,reason) VALUES('message','c1:0:2','t')")
        c.commit()
        stats = refresh_coverage_snapshot(c, self.cfg, "test-model")
        self.assertIsNotNone(stats)
        self.assertEqual(stats["messages_total"], 4)
        self.assertEqual(stats["covered_messages"], 3)
        self.assertEqual(stats["coverage_pct"], 75.0)
        self.assertEqual(stats["pending"], 2)
        saved = json.loads(coverage_snapshot_path(self.cfg, "test-model").read_text(encoding="utf-8"))
        self.assertEqual(saved["messages_total"], 4)
        self.assertEqual(saved["covered_messages"], 3)
        self.assertIn("coverage_as_of", saved)
        self.assertIn("updated_at", saved)
        snap = coverage_from_snapshot(c, self.cfg, "test-model")
        self.assertEqual(snap["messages_total"], 4)
        self.assertEqual(snap["coverage_pct"], 75.0)
        self.assertEqual(snap["pending"], 2)

        # New messages and pending changes must be reflected on the next refresh
        # (no sticky messages_total from an old snapshot, no cached stale read).
        c.execute("INSERT INTO messages(chat_id, local_id, db_shard, local_type, base_type,"
                  " create_time, is_sender, content, ingest_seq) VALUES('c1',5,0,1,1,1600,0,'m',5)")
        c.execute("DELETE FROM embed_pending WHERE owner_id='c1:0:4'")
        c.commit()
        stats2 = refresh_coverage_snapshot(c, self.cfg, "test-model")
        self.assertEqual(stats2["messages_total"], 5)
        self.assertEqual(stats2["covered_messages"], 3)
        self.assertEqual(stats2["coverage_pct"], 60.0)
        self.assertEqual(stats2["pending"], 1)
        saved2 = json.loads(coverage_snapshot_path(self.cfg, "test-model").read_text(encoding="utf-8"))
        self.assertEqual(saved2["messages_total"], 5)
        self.assertEqual(saved2["pending"], 1)


if __name__ == "__main__":
    unittest.main()
