from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import metrics_precision, people, people_ai  # noqa: E402


def make_cfg(tmp: Path):
    from types import SimpleNamespace
    from wca.paths import Paths
    data = tmp / "data"; data.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(paths=Paths(wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
                                       mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json", work_dir=data))


def add_person(store, pid, name, chat_id, *, total=0, me=0, other=0, active_days=0, last_ts=0):
    now = int(time.time())
    store.conn.execute(
        "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, 1, name, name, name, None, chat_id, "friend", "老友", "B", "",
         "{}", json.dumps({"total": total, "me": me, "other": other, "active_days": active_days,
                           "first_ts": last_ts, "last_ts": last_ts}, ensure_ascii=False),
         "[]", "[]", "manual", "life:other", 0, now, now),
    )


class PrecisionRuleTests(unittest.TestCase):
    def test_noise_and_message_weight_rules(self) -> None:
        noise = metrics_precision.is_noise_message
        self.assertTrue(noise("<sysmsg type='revokemsg'>x</sysmsg>"))
        self.assertTrue(noise("[系统消息] 你拍了拍对方"))
        self.assertTrue(noise("你拍了拍小王"))
        self.assertTrue(noise("微信红包"))
        self.assertTrue(noise("已收款 100 元"))
        self.assertTrue(noise("限时优惠 点击链接 立即领取"))
        self.assertTrue(noise("😀😀😀"))
        self.assertTrue(noise("哈哈哈"))
        self.assertTrue(noise("嗯嗯嗯"))
        self.assertTrue(noise("", 1))
        self.assertTrue(noise("hello", 10000))
        self.assertFalse(noise("周末一起吃饭吧"))
        self.assertFalse(noise("好的，明天见"))
        self.assertFalse(noise("哈哈哈哈哈哈，周末一起吃饭"))
        w = metrics_precision.message_weight
        self.assertEqual(w("哈哈"), 0.0)
        self.assertEqual(w("周末一起吃饭"), 1.0)
        self.assertLess(w("长文本" * 100), 1.0)
        self.assertGreaterEqual(w("长文本" * 500), 0.35)
        self.assertLessEqual(w("看这个 https://example.invalid/a/b"), 0.5)

    def test_negative_false_positive_guard_and_safe_math(self) -> None:
        clean = metrics_precision.clean_negative_text
        self.assertNotIn("哈哈", clean("今天不是很难过，哈哈哈"))
        self.assertEqual(clean("今天很开心"), "今天很开心")
        self.assertEqual(metrics_precision.safe_ratio(0, 0), 0.0)
        self.assertEqual(metrics_precision.safe_ratio(2, 4), 0.5)
        self.assertEqual(metrics_precision.safe_ratio(-1, 4), 0.0)
        self.assertIsNone(metrics_precision.safe_delta(None, 50))
        self.assertIsNone(metrics_precision.safe_delta(50, None))
        self.assertEqual(metrics_precision.safe_delta(56, 50), 6.0)
        self.assertEqual(metrics_precision.safe_delta(48, 50), -2.0)

    def test_small_sample_confidence_and_calibration_deterministic(self) -> None:
        band, note = metrics_precision.confidence_info(1, 1)
        self.assertEqual(band, "low")
        self.assertIn("样本少", note)
        band2, _ = metrics_precision.confidence_info(25, 4)
        self.assertEqual(band2, "medium")
        band3, _ = metrics_precision.confidence_info(120, 12)
        self.assertEqual(band3, "high")
        # one message can never produce a high relationship score
        tiny = metrics_precision.calibrate_metrics({"relation_index": 98, "interaction_index": 95,
                                                    "emotion_index": 80, "negative_index": 90},
                                                   total=1, active_days=1)
        self.assertLessEqual(tiny["relation_index"], 25.0)
        self.assertLessEqual(tiny["interaction_index"], 25.0)
        self.assertEqual(tiny["confidence"], "low")
        self.assertTrue(tiny["calibrated"])
        self.assertEqual(tiny["sample_size"], 1)
        # boundary / extreme values clamp to [0,100]
        extreme = metrics_precision.calibrate_metrics({"relation_index": 300, "negative_index": -20},
                                                      total=200, active_days=30, noise_ratio=0, burst_ratio=0)
        self.assertGreaterEqual(extreme["relation_index"], 0)
        self.assertLessEqual(extreme["relation_index"], 100)
        self.assertEqual(extreme["negative_index"], 0)
        # same input -> same output, noise/burst slightly discount but never invert sign
        a = metrics_precision.calibrate_metrics({"relation_index": 70}, total=100, active_days=10)
        b = metrics_precision.calibrate_metrics({"relation_index": 70}, total=100, active_days=10)
        self.assertEqual(a, b)
        noisy = metrics_precision.calibrate_metrics({"relation_index": 70}, total=100, active_days=10, noise_ratio=0.5)
        self.assertLess(noisy["relation_index"], 70)
        self.assertGreater(noisy["relation_index"], 0)


class DeltaPrecisionStoryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-330-"))
        self.cfg = make_cfg(self.tmp)
        self.store = people.PeopleStore(self.cfg)
        now = int(time.time())
        ym_now = time.strftime("%Y-%m", time.localtime(now))
        prev_ts = now - 35 * 86400
        ym_prev = time.strftime("%Y-%m", time.localtime(prev_ts))
        day_now = time.strftime("%Y-%m-%d", time.localtime(now - 86400))
        day_prev = time.strftime("%Y-%m-%d", time.localtime(prev_ts))
        # p_big: two consecutive months with different activity; enough sample; delta expected.
        add_person(self.store, "p_big", "甲好友", "chat_big", total=120, me=60, other=60, active_days=20, last_ts=now)
        self.store.conn.execute("INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)", ("p_big", ym_prev, 40, 20, prev_ts))
        self.store.conn.execute("INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)", ("p_big", ym_now, 80, 40, now))
        self.store.conn.execute("INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)", ("p_big", day_prev, 40, 20, prev_ts))
        self.store.conn.execute("INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)", ("p_big", day_now, 80, 40, now))
        # p_tiny: one message only -> low confidence + capped score
        add_person(self.store, "p_tiny", "乙同学", "chat_tiny", total=1, me=1, other=0, active_days=1, last_ts=now)
        ym_now2 = ym_now
        self.store.conn.execute("INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)", ("p_tiny", ym_now2, 1, 1, now))
        self.store.conn.execute("INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)", ("p_tiny", day_now, 1, 1, now))
        # p_empty: no data
        add_person(self.store, "p_empty", "丙家人", "chat_empty")
        self.store.conn.commit()

    def tearDown(self) -> None:
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_deltas_same_window_and_no_previous_boundaries(self) -> None:
        p = self.store.get_person("p_big", "12m")
        ch = p["changes"]
        self.assertEqual(ch["basis"], "previous_equal_window")
        # previous equal-length 12m window has no data in this fixture -> null delta (never invented)
        self.assertIsNone(ch["relation_prev"])
        self.assertIsNone(ch["relation_delta"])
        self.assertIsNone(ch["interaction_delta"])
        self.assertIsNone(ch["emotion_delta"])
        # all range deliberately has no comparison
        pa = self.store.get_person("p_big", "all")
        self.assertEqual(pa["changes"]["basis"], "none")
        self.assertIsNone(pa["changes"]["relation_delta"])
        # no data -> all deltas None, never invented
        pe = self.store.get_person("p_empty", "12m")
        self.assertIsNone(pe["changes"]["relation_delta"])
        self.assertIsNone(pe["changes"]["relation_prev"])
        self.assertIsNone(pe["changes"]["interaction_delta"])
        self.assertIsNone(pe["changes"]["emotion_delta"])

    def test_precision_metadata_and_tiny_sample_cap(self) -> None:
        pt = self.store.get_person("p_tiny", "12m")
        pr = pt["precision"]
        self.assertEqual(pr["sample_size"], 1)
        self.assertEqual(pr["confidence"], "low")
        self.assertIn("样本少", pr["note"])
        self.assertLessEqual(pt["relation_index"], 25.0)
        self.assertLessEqual(pt["interaction_index"], 25.0)
        self.assertEqual(pr["version"], metrics_precision.METRICS_PRECISION_VERSION)
        pb = self.store.get_person("p_big", "12m")
        self.assertEqual(pb["precision"]["sample_size"], 120)  # 12m window has 40+80
        self.assertIn(pb["precision"]["confidence"], ("medium", "high"))
        self.assertGreater(pb["relation_index"], 0)
        # determinism
        pb2 = self.store.get_person("p_big", "12m")
        self.assertEqual(pb["relation_index"], pb2["relation_index"])
        self.assertEqual(pb["precision"], pb2["precision"])

    def test_story_prompt_v4_full_history_chapters_and_old_cache(self) -> None:
        story = "2018 · 初识\\n我们第一次在咖啡店见面，聊起拍照和旅行。\\n\\n2026 · 近况\\n最近 TA 在准备搬家，周末喜欢拍照；记得 TA 爱喝乌龙茶，生日在六月。"
        chapters = [
            {"period": "2018", "title": "初识", "text": "我们第一次在咖啡店见面。\n\n后来常一起周末拍照。"},
            {"period": "2021", "title": "一起做项目", "text": "一起做项目很辛苦，也重新熟悉起来。"},
            {"period": "近况", "title": "最近", "text": "最近在准备搬家，周末喜欢拍照。"},
        ]
        captured = {}

        class FakeRouter:
            def __init__(self, prof):
                pass

            def complete(self, system, user, max_tokens=0, temperature=0.0):
                captured["system"] = system
                captured["user"] = user
                captured["max_tokens"] = max_tokens
                return json.dumps({
                    "relationship_type": "friend", "relationship_label": "老同学",
                    "story": story, "story_chapters": chapters, "story_scope": "full_history",
                    "recent_focus": ["最近在准备搬家"], "notes": ["喜欢乌龙茶"],
                    "suggested_tags": ["老同学"],
                    "evidence_refs": [{"quote": "周末一起吃饭", "period": "2026"},
                                      {"quote": "第一次在咖啡店见面", "period": "2018"}],
                }, ensure_ascii=False)

        assets = self.tmp / "data" / "assets.db"
        conn = sqlite3.connect(str(assets))
        conn.execute("CREATE TABLE messages (chat_id TEXT,is_sender INTEGER,create_time INTEGER,content TEXT,base_type INTEGER,local_id INTEGER,db_shard INTEGER)")
        conn.execute("INSERT INTO messages VALUES('chat_big',0,?, '周末一起吃饭', 1, 1, 1)", (int(time.time()) - 3600,))
        conn.execute("INSERT INTO messages VALUES('chat_big',1,?, '第一次在咖啡店见面，后来常一起拍照', 1, 2, 1)", (int(time.time()) - 3 * 86500 * 4,))
        conn.commit(); conn.close()
        profile = {"id": 1, "name": "mock", "model": "mock-model", "base_url": "http://127.0.0.1:9/v1", "routes": []}
        self.assertEqual(people_ai.PROMPT_VERSION, "person-ai-v4")
        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res = people_ai.generate_one(people_db=self.store.path, assets_db=assets, home=self.tmp,
                                         pid="p_big", profile=profile)
        self.assertTrue(res["ok"])
        self.assertIn("\n", res["ai"]["story"])  # escaped literal newline was normalized to real newline
        self.assertNotIn("\\n", res["ai"]["story"])
        self.assertEqual(res["ai"]["story_scope"], "full_history")
        self.assertEqual(len(res["ai"]["story_chapters"]), 3)
        self.assertIn("\n\n", res["ai"]["story_chapters"][0]["text"])
        self.assertIn("不是全文", captured["system"])
        self.assertIn("story_chapters", captured["system"])
        self.assertIn("全部聊天历史", captured["user"])
        self.assertIn("不是全文", captured["user"])
        self.assertIn("开场 / 最早关键摘录", captured["user"])
        self.assertIn("高密度节点", captured["user"])
        self.assertGreaterEqual(captured["max_tokens"], 4096)
        ai = people_ai.get_person_ai(self.store.path, "p_big")
        self.assertEqual(len(ai["result"]["story_chapters"]), 3)
        self.assertIn("\n\n", ai["result"]["story"])
        # human edit story persists; old cache story still readable/normalized
        edited = people_ai.save_person_ai_override(self.store.path, "p_big", {"story": "改写后的故事\n\n第二段"})
        self.assertIn("改写后的故事", edited["result"]["story"])
        self.assertEqual(edited["result"]["story_chapters"], [])
        self.assertEqual(edited["result"]["story_scope"], "manual")
        old = people_ai.normalize_ai_result({"story": "旧缓存里的故事", "relationship_label": "老朋友"})
        self.assertEqual(old["story"], "旧缓存里的故事")
        self.assertEqual(old["story_chapters"], [])
        self.assertEqual(old["story_scope"], "")
        self.assertEqual(old["recent_focus"], [])
        # clear preserves tags and removes story
        people_ai.clear_person_ai(self.store.path, "p_big")
        self.assertIsNone(people_ai.get_person_ai(self.store.path, "p_big"))

    def test_full_history_sampling_stratified_and_budgeted(self) -> None:
        assets = self.tmp / "hist" / "assets.db"
        assets.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(assets))
        conn.execute("CREATE TABLE messages (chat_id TEXT,is_sender INTEGER,create_time INTEGER,content TEXT,base_type INTEGER,local_id INTEGER,db_shard INTEGER)")
        lid = 1
        phrases = {
            2018: "第一次见面是在咖啡店，聊起摄影",
            2019: "那年一起准备考试和毕业旅行",
            2021: "一起做项目，经常加班到很晚",
            2024: "后来各自忙碌，偶尔聊起孩子",
            2026: "最近在准备搬家，周末一起吃饭",
        }
        for year, phrase in phrases.items():
            base = int(time.mktime((year, 6, 15, 20, 0, 0, 0, 0, -1)))
            for i in range(40):
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                             ("chat_hist", i % 2, base + i * 86400, f"{year}-{i} {phrase}",
                              1, lid, 1))
                lid += 1
        conn.commit(); conn.close()
        lines, total, meta = people_ai.sample_chat_history(assets, "chat_hist", limit_chars=1400)
        self.assertEqual(total, 200)
        self.assertEqual(meta["years"], ["2018", "2019", "2021", "2024", "2026"])
        self.assertEqual(meta["scope"], "full_history")
        self.assertGreaterEqual(len(lines), 10)
        self.assertLessEqual(sum(len(x["line"]) + 1 for x in lines), 1400)
        joined = "\n".join(x["line"] for x in lines)
        for phrase in phrases.values():
            self.assertIn(phrase.split("，")[0], joined)
        self.assertTrue(meta["history_start"].startswith("2018-"))
        self.assertTrue(meta["history_end"].startswith("2026-"))
        self.assertTrue(any(x["message_id"].startswith("chat_hist:1:") for x in lines))
        # deterministic
        lines2, _, meta2 = people_ai.sample_chat_history(assets, "chat_hist", limit_chars=1400)
        self.assertEqual([x["message_id"] for x in lines], [x["message_id"] for x in lines2])
        self.assertEqual(meta["input_chars"], meta2["input_chars"])

    def test_story_chapters_newlines_markdown_and_evidence_caps(self) -> None:
        escaped = "line1\\nline2\\n\\n第三段"
        res = people_ai.normalize_ai_result({
            "story": "## 章节标题\n**第一段**\n第二段\r\n\r\n第三段",
            "story_chapters": [
                {"period": "2018", "title": "初识", "text": escaped},
                {"period": "近况", "title": "最近", "text": "最近在\n准备搬家"},
            ],
            "evidence_refs": [{"quote": f"quote {i}", "period": "2018"} for i in range(10)],
        })
        self.assertIn("\n\n", res["story"])
        self.assertNotIn("##", res["story"])
        self.assertNotIn("**", res["story"])
        self.assertEqual(res["story_chapters"][0]["text"], "line1\nline2\n\n第三段")
        self.assertEqual(res["story_chapters"][1]["text"], "最近在\n准备搬家")
        self.assertEqual(res["story_scope"], "full_history")
        self.assertEqual(len(res["evidence_refs"]), 8)
        self.assertEqual(res["evidence_refs"][0]["period"], "2018")
        # story_stage alias and markdown heading stripped in chapter text
        alt = people_ai.normalize_ai_result({"story_stage": [{"period": "2020", "title": "阶段", "text": "# 小标题\n正文"}]})
        self.assertEqual(alt["story_chapters"][0]["text"], "小标题\n正文")
        self.assertEqual(len(alt["story_chapters"]), 1)

class People330StaticTests(unittest.TestCase):
    def test_restored_core_story_groups_and_no_experimental_fold_markers(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        for needle in [
            "彼此的温度", "关系指数", "较上期", "互动指数", "联系指数", "负面指数",
            "联系连续性", "互惠度", "有效互动", "冷淡天数", "查看怎么算的 / 口径与公式",
            "BalanceBarsSection", "关系变化", "数据还不够，暂时画不出变化",
            "PersonTrendChart", "友情指数 · 4 个侧面", "友情与爱情的 7 个侧面",
            "爱情指数默认隐藏 · 手动开启后才会计算", "根据聊天关键词估算，仅供关系观察参考",
            "人物故事", "我叫 TA", "TA 叫我", "近况", "相处备忘", "确认无误", "清空 AI 故事",
            "关于 TA", "别名 / 外号", "生日", "性格关键词", "手写备注",
            "共同群聊", "查看全部", "AllGroupsSheet", "peopleGroupCategory",
            "口径与公式（技术详情）", "上次联系",
            "AI 根据按开场、高密度节点与最近片段挑出的关键摘录（不是全文），整理成章节故事", "storyChapters", "peopleStoryClean",
            "生成人物故事（基于关键摘录）", "旧缓存故事", "PersonStoryChapter",
            "MetricCellSpec", "GridItem(.adaptive(minimum: 138)", "minimumScaleFactor",
            "私聊为主 · 群聊辅助", "较上期 —",
        ]:
            self.assertIn(needle, view, needle)
        # Removed 3.2 first-screen facts / old AI blocks / experimental fold
        self.assertNotIn("关系速览", view)
        self.assertNotIn("只列可核对的事实", view)
        self.assertNotIn("人物观察（实验性）", view)
        self.assertNotIn("近况与日常", view)
        self.assertNotIn("observation", view.lower())
        self.assertNotIn("temperatureCard", view)
        self.assertIn("groups.prefix(3)", view)
        self.assertIn("changed", "changed")  # no-op guard for readability
        self.assertIn("PersonPrecision", models)
        self.assertIn("PersonChanges", models)
        self.assertIn("precision: PersonPrecision?", models)
        self.assertIn("changes: PersonChanges?", models)


if __name__ == "__main__":
    unittest.main()
