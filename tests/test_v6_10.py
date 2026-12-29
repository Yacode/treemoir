from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))

from wca import dimensions, metrics_precision, people  # noqa: E402
from wca.paths import Paths  # noqa: E402


def make_cfg(tmp: Path):
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(paths=Paths(wechat_root=tmp / "wechat", plain_db=tmp / "plain",
                                       mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json",
                                       work_dir=data))


def build_synthetic_assets(tmp: Path) -> Path:
    """2018-2020 dense + petnames, 2021-22 decline, 2025-26 sparse/no petnames."""
    db = tmp / "data" / "assets.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, "
                 "base_type INTEGER, local_id INTEGER, db_shard INTEGER, sender_username TEXT)")
    conn.execute("CREATE TABLE chats (chat_id TEXT PRIMARY KEY, md5 TEXT, display_name TEXT, kind TEXT, "
                 "msg_count INTEGER, first_ts INTEGER, last_ts INTEGER)")
    conn.execute("CREATE TABLE contacts (username TEXT, remark TEXT, display_name TEXT, nick_name TEXT, alias TEXT)")
    conn.execute("CREATE TABLE chat_members (chat_id TEXT, member_username TEXT, display_name TEXT)")
    conn.execute("CREATE TABLE groups (id TEXT PRIMARY KEY, chat_id TEXT, name TEXT)")
    rows: list[tuple[int, int, str]] = []
    for y in range(2018, 2021):
        for m in range(1, 13):
            base = int(time.mktime((y, m, 8, 12, 0, 0, 0, 0, -1)))
            for i in range(36):
                txt = ("宝贝老公老婆亲爱的，想你了抱抱爱你，我们周末一起吃饭看电影旅行，注意身体，谢谢你。"
                       if i % 2 == 0 else "今天天气不错，一起加油，工作顺利，周末聚餐聊聊最近生活。")
                rows.append((i % 2, base + i * 3600 + (m - 1) * 86400, txt))
    for y in range(2021, 2023):
        for m in range(1, 13):
            base = int(time.mktime((y, m, 8, 12, 0, 0, 0, 0, -1)))
            for i in range(12):
                txt = "最近还好吗，一起吃饭聊聊，注意休息。" if i % 2 == 0 else "工作有点忙，谢谢关心，周末有空再约。"
                rows.append((i % 2, base + i * 3600, txt))
    for ts in (int(time.mktime((2025, 3, 5, 10, 0, 0, 0, 0, -1))),
               int(time.mktime((2026, 6, 5, 10, 0, 0, 0, 0, -1))),
               int(time.time()) - 3600 * 24 * 2):
        rows.append((0, ts, "最近很少联系，收到请回复一下工作事项。"))
        rows.append((1, ts + 600, "好的，谢谢。"))
    rows.sort(key=lambda r: r[1])
    for idx, (sender, ts, txt) in enumerate(rows, 1):
        conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)",
                     ("chat_x", sender, ts, txt, 1, idx, 1, "me" if sender else "other"))
    conn.execute("INSERT INTO chats VALUES('chat_x','md5','合成对象','contact',?,?,?)",
                 (len(rows), rows[0][1], rows[-1][1]))
    conn.commit()
    conn.close()
    return db


class WindowMetrics333Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-333-"))
        cls.cfg = make_cfg(cls.tmp)
        build_synthetic_assets(cls.tmp)
        cls.store = people.PeopleStore(cls.cfg)
        now = int(time.time())
        cls.store.conn.execute(
            "INSERT INTO persons(id,rank,name,display_name,short_name,chat_id,relation_type,relation_label,confidence,"
            "summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
            "VALUES('p_x',1,'合成对象','合成对象','合成对象','chat_x','partner','伴侣','A','', '{}','{}','[]','[]',"
            "'manual','life:family',0,?,?)", (now, now))
        cls.store.conn.commit()
        cls.refresh = cls.store.refresh_metrics()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_window_ranges_and_previous_equal_length(self) -> None:
        store = self.store
        now = int(time.mktime((2026, 3, 15, 12, 0, 0, 0, 0, -1)))
        today = date(2026, 3, 15)
        r1 = store._window_range_for("1m", 0, now_ts=now)
        p1 = store._window_range_for("1m", 1, now_ts=now)
        self.assertEqual(r1["start_day"], (today - timedelta(days=29)).isoformat())
        self.assertEqual(r1["end_day"], today.isoformat())
        self.assertEqual(p1["end_day"], (today - timedelta(days=30)).isoformat())
        self.assertEqual(p1["start_day"], (today - timedelta(days=59)).isoformat())
        r3 = store._window_range_for("3m", 0, now_ts=now)
        p3 = store._window_range_for("3m", 1, now_ts=now)
        self.assertEqual(r3["start_day"], (today - timedelta(days=89)).isoformat())
        self.assertEqual((date.fromisoformat(p3["end_day"]) - date.fromisoformat(p3["start_day"])).days, 89)
        self.assertEqual((date.fromisoformat(r3["start_day"]) - date.fromisoformat(p3["end_day"])).days, 1)
        # Month windows align to calendar months and previous is the preceding equal month span.
        r12 = store._window_range_for("12m", 0, now_ts=now)
        p12 = store._window_range_for("12m", 1, now_ts=now)
        self.assertEqual(r12["months"][0], "2025-04")
        self.assertEqual(r12["months"][-1], "2026-03")
        self.assertEqual(r12["start_day"], "2025-04-01")
        self.assertEqual(p12["months"][0], "2024-04")
        self.assertEqual(p12["months"][-1], "2025-03")
        self.assertEqual(p12["end_day"], "2025-03-31")
        r5 = store._window_range_for("5y", 0, now_ts=now)
        p5 = store._window_range_for("5y", 1, now_ts=now)
        self.assertEqual(len(r5["months"]), 60)
        self.assertEqual(len(p5["months"]), 60)
        self.assertEqual(p5["end_day"], (date.fromisoformat(r5["start_day"]) - timedelta(days=1)).isoformat())
        # Year boundary / leap February
        feb = int(time.mktime((2024, 3, 1, 9, 0, 0, 0, 0, -1)))
        rfeb = store._window_range_for("1m", 0, now_ts=feb)
        self.assertEqual(rfeb["start_day"], "2024-02-01")
        self.assertEqual(rfeb["end_day"], "2024-03-01")
        # all has no previous window
        self.assertIsNone(store._window_range_for("all", 1, now_ts=now, pid="p_x"))

    def test_all_window_trend_peak_valley_and_no_delta(self) -> None:
        p = self.store.get_person("p_x", "all", include_love=True)
        tr = p["trend"]
        pts = [x for x in tr["months"] if x.get("has_data")]
        self.assertGreaterEqual(len(pts), 7)
        by_year = {str(x.get("key")): x for x in pts}
        high = max(float(x["relation_index"]) for x in [by_year.get(y) for y in ("2018", "2019", "2020")] if x)
        mid = max(float(by_year.get(y, {}).get("relation_index") or 0) for y in ("2021", "2022"))
        low = max(float(by_year.get(y, {}).get("relation_index") or 0) for y in ("2025", "2026"))
        self.assertGreaterEqual(high - low, 30.0, f"peak-valley too flat: {by_year}")
        self.assertGreater(high, mid)
        self.assertGreater(mid, low)
        # unit/labels follow all = year
        self.assertEqual(tr["unit"], "year")
        self.assertEqual(tr["basis"], "calendar_year")
        self.assertEqual(by_year["2018"]["label"], "2018")
        self.assertTrue(all("unit" in x and "label" in x for x in tr["months"]))
        ch = p["changes"]
        self.assertEqual(ch["basis"], "none")
        self.assertIsNone(ch["relation_prev"])
        self.assertIsNone(ch["relation_delta"])
        self.assertIsNone(ch["interaction_delta"])
        self.assertIsNone(ch["emotion_delta"])
        self.assertEqual(tr["summary"]["delta"], ch["relation_delta"])
        self.assertEqual(tr["summary"]["current"], p["relation_index"])
        # dimensions follow all window as yearly series and love is sensitive to petname density
        dims = p["dimensions"]
        self.assertEqual(dims["window"], "all")
        self.assertEqual(dims["unit"], "year")
        dpts = [x for x in dims["trend"] if x.get("has_data")]
        love_by_year = {str(x["period"]): float(x.get("love_total") or 0) for x in dpts}
        self.assertGreater(love_by_year.get("2018", 0), love_by_year.get("2021", 0))
        self.assertGreater(love_by_year.get("2021", 0), love_by_year.get("2026", 0))
        self.assertGreaterEqual(love_by_year.get("2018", 0) - love_by_year.get("2026", 0), 30.0)

    def test_3m_vs_12m_window_local_metrics_and_5y_delta(self) -> None:
        p3 = self.store.get_person("p_x", "3m", include_love=False)
        p12 = self.store.get_person("p_x", "12m", include_love=False)
        keys = ("relation_index", "interaction_index", "contact_index", "negative_index",
                "continuity_factor", "reciprocity", "effective_density", "inactive_days",
                "emotion_index")
        self.assertNotEqual([p3.get(k) for k in keys], [p12.get(k) for k in keys])
        # Explicit density and window-local contact/eff count
        for p in (p3, p12):
            self.assertIn("effective_density", p)
            self.assertIn("effective_density_weekly", p)
            self.assertIn("window_days", p)
            self.assertGreater(p["window_days"], 0)
        self.assertNotEqual(p3["interaction_index"], p12["interaction_index"])
        self.assertNotEqual(p3["effective_density"], p12["effective_density"])
        # 12m has data; 3m is sparse/empty according to synthetic data (no fake 0 deltas).
        self.assertGreater((p12.get("precision") or {}).get("sample_size", 0), 0)
        # 5y delta is current 5y vs previous equal 5y window
        p5 = self.store.get_person("p_x", "5y")
        ch = p5["changes"]
        self.assertEqual(ch["basis"], "previous_equal_window")
        self.assertTrue(ch["previous_start"] and ch["previous_end"])
        self.assertIsNotNone(ch["relation_prev"])
        self.assertIsNotNone(ch["relation_delta"])
        self.assertAlmostEqual(ch["relation_delta"], round(float(ch["relation_current"]) - float(ch["relation_prev"]), 1))
        self.assertLess(ch["relation_delta"], 0)
        # Trend labels/units follow window units
        self.assertEqual(p5["trend"]["unit"], "quarter")
        self.assertTrue(any("Q" in str(x.get("label")) for x in p5["trend"]["months"]))
        self.assertEqual(p12["trend"]["unit"], "month")
        self.assertTrue(all("年" in str(x.get("label")) for x in p12["trend"]["months"] if x.get("label")))
        self.assertEqual(p3["trend"]["unit"], "week")
        self.assertEqual(self.store.get_person("p_x", "1m")["trend"]["unit"], "day")

    def test_metrics_formula_weights_and_dimensions_window_dependence(self) -> None:
        # Pure formula helper is public and deterministic.
        self.assertIn("effective_density", metrics_precision.WINDOW_RELATION_WEIGHTS)
        self.assertIn("affection", metrics_precision.WINDOW_RELATION_WEIGHTS)
        hi = metrics_precision.window_relation_index(effective_density_score=90, contact_index=90,
                                                     continuity_index=90, reciprocity_index=90,
                                                     emotion_index=80, negative_index=0, affection_score=90)
        lo = metrics_precision.window_relation_index(effective_density_score=5, contact_index=5,
                                                     continuity_index=5, reciprocity_index=10,
                                                     emotion_index=10, negative_index=0, affection_score=0)
        self.assertGreater(hi, lo + 30)
        self.assertGreater(hi, metrics_precision.window_relation_index(
            effective_density_score=90, contact_index=90, continuity_index=90,
            reciprocity_index=90, emotion_index=80, negative_index=80, affection_score=90))
        # Dimensions snapshots/trend vary by window and love only appears when enabled.
        p3 = self.store.get_person("p_x", "3m", include_love=False)
        p12 = self.store.get_person("p_x", "12m", include_love=False)
        p5 = self.store.get_person("p_x", "5y", include_love=True)
        self.assertNotIn("love", str(p3["dimensions"]).lower())
        self.assertNotEqual(p3["dimensions"].get("window"), p12["dimensions"].get("window"))
        self.assertEqual(p5["dimensions"].get("unit"), "quarter")
        self.assertIn("love_total", str(p5["dimensions"]).lower())
        # Previous-window delta for a day window uses exact 30-day bounds.
        ch = self.store.get_person("p_x", "1m")["changes"]
        self.assertEqual(ch["basis"], "previous_equal_window")
        self.assertTrue(ch["current_start"] and ch["previous_start"])
        self.assertNotIn("trend_prev_point", str(ch))


class MetricsStatic333Tests(unittest.TestCase):
    def test_static_ui_chart_legend_axis_and_window_copy(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        design = (ROOT / "native/Sources/Treemoir/DesignSystem.swift").read_text(encoding="utf-8")
        for needle in [
            "全部范围不做上期对比", "上一等长窗口", "按所选周期分段", "次/周", "有效互动密度",
            "窗口内活跃天数 / 窗口天数", "无联系=窗口天数", "Palette.love", "Palette.success",
            "legendLine", "DimensionLegendLine", "dash: [4, 3]", "shortLabel", "runIds",
            "按年", "按所选观察周期",
        ]:
            self.assertIn(needle, view, needle)
        self.assertIn("static let love", design)
        self.assertNotIn("滚动近 12 个月数据，每季度更新", view)
        self.assertNotIn("每季度根据近 12 个月的聊天自动评估一次", view)
        self.assertIn("accentColor: Palette.success", view)
        self.assertIn("loveTotal", models)
        self.assertIn("windowLabel", models)
        self.assertIn("effectiveDensity", models)
        self.assertIn("previousStart", models)
        self.assertIn("PersonDimensionPoint", models)

if __name__ == "__main__":
    unittest.main()
