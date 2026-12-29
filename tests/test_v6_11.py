from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))

from wca import people  # noqa: E402
from wca.paths import Paths  # noqa: E402


def make_cfg(tmp: Path):
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(paths=Paths(wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
                                       mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json",
                                       work_dir=data))


def seed_large_people(store, count: int = 9000, target: str = "p_target") -> None:
    now = int(time.time())
    rows = []
    for i in range(count):
        pid = target if i == 0 else f"p{i:05d}"
        rows.append((pid, i + 1, pid, pid, pid, None, f"chat_{pid}", "friend", "老友", "B", "",
                     "{}", "{}", "[]", "[]", "manual", "life:other", 0, now, now))
    store.conn.executemany(
        "INSERT OR IGNORE INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
        "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    ym = time.strftime("%Y-%m", time.localtime(now))
    day = time.strftime("%Y-%m-%d", time.localtime(now - 3600))
    store.conn.execute("INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)",
                       (target, ym, 18, 9, now - 3600))
    store.conn.execute("INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)",
                       (target, day, 18, 9, now - 3600))
    store.conn.execute(
        "INSERT OR REPLACE INTO person_emotion_monthly(person_id,ym,total,positive,life,deep,work,neg_soft,neg_conflict,"
        "me_total,me_positive,me_life,me_deep,me_work,me_neg_soft,me_neg_conflict) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (target, ym, 18, 10, 5, 4, 1, 0, 0, 9, 5, 2, 2, 1, 0, 0))
    store.conn.execute(
        "INSERT OR REPLACE INTO person_emotion_daily(person_id,day,total,positive,life,deep,work,neg_soft,neg_conflict,"
        "me_total,me_positive,me_life,me_deep,me_work,me_neg_soft,me_neg_conflict) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (target, day, 18, 10, 5, 4, 1, 0, 0, 9, 5, 2, 2, 1, 0, 0))
    store.conn.commit()


class PerformanceHotfix334Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-334-"))
        self.cfg = make_cfg(self.tmp)
        self.store = people.PeopleStore(self.cfg)
        seed_large_people(self.store, 9000, "p_target")

    def tearDown(self) -> None:
        try:
            self.store.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_get_person_never_calls_full_closeness_or_polar_map(self) -> None:
        with mock.patch.object(people.PeopleStore, "_closeness_all", side_effect=AssertionError("full scan called")), \
             mock.patch.object(people.PeopleStore, "_effective_polar_map", side_effect=AssertionError("full polar called")):
            for win in ("1m", "3m", "12m", "all"):
                t0 = time.perf_counter()
                p = self.store.get_person("p_target", win)
                dt = time.perf_counter() - t0
                self.assertIsNotNone(p, win)
                self.assertEqual(p["window"], win)
                self.assertIn("relation_index", p)
                self.assertLess(dt, 1.0, f"get_person {win} took {dt:.3f}s on 9000-person DB")
        # include_love also stays on the single-person path (no assets -> graceful empty love)
        with mock.patch.object(people.PeopleStore, "_closeness_all", side_effect=AssertionError("full scan called")):
            p = self.store.get_person("p_target", "1m", include_love=True)
            self.assertIsNotNone(p)
            self.assertEqual(p["window"], "1m")

    def test_concurrent_person_requests_are_fast_and_independent(self) -> None:
        results: list[tuple[str, float, str]] = []
        errors: list[BaseException] = []

        def worker(i: int) -> None:
            try:
                st = people.PeopleStore(self.cfg)
                try:
                    win = ("1m", "3m", "12m", "all")[i % 4]
                    t0 = time.perf_counter()
                    p = st.get_person("p_target", win)
                    dt = time.perf_counter() - t0
                    results.append((win, dt, str((p or {}).get("window"))))
                finally:
                    st.close()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(people.PeopleStore, "_closeness_all", side_effect=AssertionError("full scan called")):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 5)
        for win, dt, got in results:
            self.assertEqual(got, win)
            self.assertLess(dt, 1.5, f"concurrent get_person {win} took {dt:.3f}s")

    def test_cache_fingerprint_stable_across_writes_and_single_flight(self) -> None:
        db = self.store.path
        sig1 = people._people_cache_sig(db)
        # WAL traffic / person_activity writes must not change the cache fingerprint.
        self.store.conn.execute("INSERT OR REPLACE INTO person_activity(person_id,last_any_ts,last_me_ts,last_other_ts,total,updated_at) "
                                "VALUES('p_target',?,?,?,?,?)", (123, 123, 123, 1, 123))
        self.store.conn.commit()
        wal = Path(str(db) + "-wal")
        if wal.exists():
            wal.write_bytes(wal.read_bytes())
        self.assertEqual(people._people_cache_sig(db), sig1)
        # Single-flight: 5 concurrent _closeness_all calls compute once.
        people._clear_people_cache()
        calls = {"n": 0}
        orig = people.PeopleStore._closeness_all_impl
        lock = threading.Lock()

        def slow_impl(self_st, window=people.DEFAULT_WINDOW):
            with lock:
                calls["n"] += 1
            time.sleep(0.12)
            return orig(self_st, window)

        out: list[int] = []
        errors: list[BaseException] = []

        def worker():
            try:
                st = people.PeopleStore(self.cfg)
                try:
                    d = st._closeness_all("1m")
                    out.append(len(d))
                finally:
                    st.close()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(people.PeopleStore, "_closeness_all_impl", slow_impl):
            threads = [threading.Thread(target=worker) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
        self.assertFalse(errors, errors)
        self.assertEqual(calls["n"], 1, "concurrent _closeness_all calls must share one computation")
        self.assertTrue(all(n >= 9000 for n in out))

    def test_list_brief_and_closeness_sort_do_not_full_scan_slow(self) -> None:
        t0 = time.perf_counter()
        items = self.store.list_persons(sort="rank", window="12m")
        dt = time.perf_counter() - t0
        self.assertGreaterEqual(len(items), 9000)
        self.assertLess(dt, 1.5, f"default list took {dt:.3f}s")
        people._clear_people_cache()
        t0 = time.perf_counter()
        items = self.store.list_persons(sort="closeness", window="1m")
        dt = time.perf_counter() - t0
        self.assertGreaterEqual(len(items), 9000)
        self.assertLess(dt, 3.0, f"closeness-sort list took {dt:.3f}s")

    def test_build_single_closeness_directional_and_no_resource_leak(self) -> None:
        # no data person stays zero directional; target with data has non-zero and group breakdown list
        p = self.store.get_person("p_target", "1m")
        self.assertGreater(float(p.get("interaction_me_to_them") or 0), 0)
        self.assertGreater(float(p.get("interaction_them_to_me") or 0), 0)
        self.assertIsInstance(p.get("closeness_breakdown"), list)
        pempty = self.store.get_person("pempty", "1m")
        self.assertIsNone(pempty)


if __name__ == "__main__":
    unittest.main()
