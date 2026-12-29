from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca.embed import (  # noqa: E402
    VectorStore,
    _hnsw_store_needs_build,
    build_hnsw_for_store,
)


def _rand(n: int, dim: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.random((n, dim), dtype=np.float32) + 0.05
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return np.ascontiguousarray(v)


class VectorAlignmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxvec-"))
        self.root = self.tmp / "vectors"
        self.dim = 8

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, n: int = 3) -> VectorStore:
        st = VectorStore(self.root, self.dim, "m")
        vecs = _rand(n, self.dim)
        st.append(np.arange(10, 10 + n, dtype=np.int64), vecs)
        st.close()
        return st

    def test_crash_after_vector_fsync_truncates_extra_vectors(self) -> None:
        st = self._make(3)
        vecs = _rand(3, self.dim)
        # Simulate a kill after vectors.f32 was written but before ids.i64 was.
        with open(st.vec_path, "ab") as fh:
            fh.write(vecs[:2].tobytes())
        reopened = VectorStore(self.root, self.dim, "m")
        self.assertEqual(reopened.count(), 3)
        self.assertEqual(reopened.vec_path.stat().st_size, 3 * self.dim * 4)
        self.assertEqual(reopened.id_path.stat().st_size, 3 * 8)

    def test_partial_id_tail_is_truncated_with_vectors(self) -> None:
        st = self._make(3)
        with open(st.id_path, "ab") as fh:
            fh.write(b"\x01\x02\x03\x04\x05")  # torn id row
        with open(st.vec_path, "ab") as fh:
            fh.write(_rand(1, self.dim).tobytes())  # matching extra full vector
        reopened = VectorStore(self.root, self.dim, "m")
        self.assertEqual(reopened.count(), 3)
        self.assertEqual(reopened.vec_path.stat().st_size, 3 * self.dim * 4)
        self.assertEqual(reopened.id_path.stat().st_size, 3 * 8)

    def test_partial_vector_tail_is_removed(self) -> None:
        st = self._make(3)
        with open(st.vec_path, "ab") as fh:
            fh.write(b"\x00\x01\x02")
        reopened = VectorStore(self.root, self.dim, "m")
        self.assertEqual(reopened.count(), 3)
        self.assertEqual(reopened.vec_path.stat().st_size, 3 * self.dim * 4)

    def test_longer_ids_truncate_both_sides(self) -> None:
        st = self._make(3)
        with open(st.id_path, "ab") as fh:
            fh.write(np.array([99, 100], dtype=np.int64).tobytes())
        reopened = VectorStore(self.root, self.dim, "m")
        self.assertEqual(reopened.count(), 3)
        self.assertEqual(reopened.vec_path.stat().st_size, 3 * self.dim * 4)
        self.assertEqual(reopened.id_path.stat().st_size, 3 * 8)

    def test_aligned_vectors_survive_recovery_unchanged(self) -> None:
        st = self._make(3)
        before_vec = st.vec_path.read_bytes()
        before_ids = st.id_path.read_bytes()
        with open(st.vec_path, "ab") as fh:
            fh.write(_rand(2, self.dim).tobytes())
        reopened = VectorStore(self.root, self.dim, "m")
        self.assertEqual(reopened.vec_path.read_bytes(), before_vec)
        self.assertEqual(reopened.id_path.read_bytes(), before_ids)

    def test_hnsw_build_aligns_before_memmap(self) -> None:
        st = self._make(3)
        with open(st.vec_path, "ab") as fh:
            fh.write(_rand(1, self.dim).tobytes())
        # Corrupt after construction; build_hnsw_for_store must re-check alignment.
        res = build_hnsw_for_store(st, progress=False)
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["count"], 3)
        self.assertEqual(st.vec_path.stat().st_size, 3 * self.dim * 4)


class SnapshotTailSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wxvec-tail-"))
        self.root = self.tmp / "vectors"
        self.dim = 6

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_flat_snapshot_plus_tail_exact_without_rewrite(self) -> None:
        st = VectorStore(self.root, self.dim, "m")
        base = _rand(5, self.dim, seed=1)
        st.append(np.arange(1, 6, dtype=np.int64), base)
        st.load_index()
        st.save_faiss()
        st.write_meta()
        idx_path = st.index_path
        before = idx_path.stat()
        tail = _rand(3, self.dim, seed=2)
        st.append(np.arange(6, 9, dtype=np.int64), tail)
        # Fresh store object simulates a query process after the append.
        query_store = VectorStore(self.root, self.dim, "m")
        scores, ids = query_store.open_index().search(tail[1:2], 3)
        self.assertEqual(int(ids[0][0]), 7)
        self.assertAlmostEqual(float(scores[0][0]), 1.0, places=4)
        after = idx_path.stat()
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        self.assertEqual(before.st_size, after.st_size)

    def test_hnsw_base_plus_tail_and_rebuild_threshold(self) -> None:
        st = VectorStore(self.root, self.dim, "m")
        base = _rand(6, self.dim, seed=3)
        st.append(np.arange(1, 7, dtype=np.int64), base)
        res = build_hnsw_for_store(st, progress=False)
        self.assertTrue(res["ok"], res)
        tail = _rand(2, self.dim, seed=4)
        st.append(np.array([7, 8], dtype=np.int64), tail)
        with mock.patch.dict(os.environ, {"WCA_HNSW_REBUILD_DELTA": "10"}):
            self.assertFalse(_hnsw_store_needs_build(st))
        hit = st.search_hnsw(tail[0:1], 3)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit[1][0], 7)
        self.assertAlmostEqual(hit[0][0], 1.0, places=4)
        with mock.patch.dict(os.environ, {"WCA_HNSW_REBUILD_DELTA": "1"}):
            self.assertTrue(_hnsw_store_needs_build(st))

    def test_compaction_invalidates_hnsw_and_leaves_store_usable(self) -> None:
        st = VectorStore(self.root, self.dim, "m")
        st.append(np.arange(1, 4, dtype=np.int64), _rand(3, self.dim))
        build_hnsw_for_store(st, progress=False)
        self.assertIsNotNone(st.open_hnsw())
        kept, dropped = st.compact({1, 3})
        self.assertEqual((kept, dropped), (2, 1))
        self.assertFalse(st.hnsw_path.exists())
        self.assertIsNone(st.open_hnsw())
        self.assertEqual(st.count(), 2)


if __name__ == "__main__":
    unittest.main()
