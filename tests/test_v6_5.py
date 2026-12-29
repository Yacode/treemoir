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

from wca import dimensions, people, people_ai  # noqa: E402


def add_person_row(store, pid, name, chat_id, *, relation_type="friend", tags=None, summary="",
                   region="life:other") -> None:
    now = int(time.time())
    store.conn.execute(
        "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
        "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, 1, name, name, name, None, chat_id, relation_type, "老友", "B", summary,
         "{}", json.dumps({"total": 12, "me": 7, "other": 5, "first_ts": 1700000000, "last_ts": int(time.time()), "group_total": 2}),
         "[]", json.dumps(tags or [], ensure_ascii=False), "manual", region, 0, now, now),
    )
    store.conn.commit()


class PeopleAiNewSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-320-ai-"))
        self.cfg = people_ai_test_cfg(self.tmp)
        now = int(time.time())
        self.messages = [("chat_ai", i % 2, now - (30 - i) * 3600,
                          "周末一起吃饭，谢谢你，摄影和育儿都聊聊" if i % 3 == 0 else "最近工作有点忙，喜欢喝乌龙茶")
                         for i in range(12)]
        self.assets = make_assets_full(self.tmp, self.messages)
        self.store = people.PeopleStore(self.cfg)
        add_person_row(self.store, "p_ai", "测试好友", "chat_ai", tags=["摄影"], summary="老同学，住得不远")
        self.db = self.store.path
        self.store.close()
        self.profile = {"id": 1, "name": "测试模型", "model": "test-model", "base_url": "http://127.0.0.1:9/v1", "routes": []}

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mock_response(self, label: str = "老同学") -> str:
        return json.dumps({
            "relationship_type": "friend",
            "relationship_label": label,
            "closeness": 88,
            "summary": "常一起吃饭的老同学",
            "how_they_call_me": ["小明", "明明", "明哥", "第四个"],
            "how_i_call_them": ["阿明", "阿明哥"],
            "recent_focus": ["周末常约饭", "最近在忙工作", "喜欢拍照", "第四条"],
            "notes": ["喜欢喝乌龙茶", "生日在 6 月", "不吃辣", "第四条"],
            "story": "旧故事仍然保留",
            "evidence": ["周末一起吃饭", "不存在的依据"],
            "evidence_refs": [{"quote": "周末一起吃饭"}, {"quote": "完全编造的一句话"}],
            "suggested_tags": ["老同学", "摄影", "育儿", "不存在", "运动", "美食"],
        }, ensure_ascii=False)

    def test_normalize_new_fields_controlled_tags_and_old_cache_compat(self) -> None:
        result = people_ai.normalize_ai_result(json.loads(self._mock_response()))
        self.assertEqual(result["closeness"], 88)
        self.assertEqual(result["relationship_label"], "老同学")
        self.assertEqual(len(result["how_they_call_me"]), 3)
        self.assertEqual(result["how_i_call_them"], ["阿明", "阿明哥"])
        self.assertEqual(len(result["recent_focus"]), 3)
        self.assertEqual(len(result["notes"]), 3)
        # controlled vocab only, max 3, order preserved
        self.assertEqual(result["suggested_tags"], ["老同学", "摄影", "育儿"])
        self.assertEqual(len(result["evidence_refs"]), 2)
        self.assertEqual(result["evidence_refs"][0]["quote"], "周末一起吃饭")
        # Old v1 cache (no new fields): story still there, new fields default safely.
        old = people_ai.normalize_ai_result({"relationship_label": "老友", "story": "旧故事", "evidence": ["旧依据"]})
        self.assertEqual(old["story"], "旧故事")
        self.assertEqual(old["recent_focus"], [])
        self.assertEqual(old["notes"], [])
        self.assertEqual(old["suggested_tags"], [])
        self.assertEqual(old["evidence_refs"][0]["quote"], "旧依据")
        self.assertEqual(old["evidence_refs"][0]["message_id"], "")

    def test_evidence_refs_map_to_real_message_ids(self) -> None:
        captured = {}
        response = self._mock_response()

        class FakeRouter:
            def __init__(self, prof):
                self.prof = prof

            def complete(self, system, user, max_tokens=0, temperature=0.0):
                captured["system"] = system
                captured["user"] = user
                return response
        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res = people_ai.generate_one(people_db=self.db, assets_db=self.assets, home=self.tmp,
                                         pid="p_ai", profile=self.profile)
        self.assertTrue(res["ok"])
        refs = res["ai"]["evidence_refs"]
        self.assertEqual(len(refs), 2)
        self.assertTrue(refs[0]["message_id"], "first quote should map to a message")
        self.assertRegex(refs[0]["message_id"], r"^chat_ai:\d+:\d+$")
        self.assertTrue(refs[0]["date"])
        self.assertIn(refs[0]["sender"], ("我", "TA"))
        # unmatched fabricated quote stays quote-only
        self.assertEqual(refs[1].get("message_id", ""), "")
        self.assertIn("recent_focus", captured["system"])
        self.assertIn("老同学", captured["system"])
        self.assertIn("相处备忘", captured["system"])

    def test_user_edit_confirm_clear_and_regeneration_preserves_edit_tags(self) -> None:
        class FakeRouter:
            def __init__(self, prof):
                pass

            def complete(self, system, user, max_tokens=0, temperature=0.0):
                return json.dumps({
                    "relationship_type": "friend", "relationship_label": "新标签",
                    "story": "新故事", "recent_focus": ["新近况"], "notes": ["新备忘"],
                    "evidence": ["周末一起吃饭"], "suggested_tags": ["摄影", "育儿"],
                }, ensure_ascii=False)

        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res = people_ai.generate_one(people_db=self.db, assets_db=self.assets, home=self.tmp,
                                         pid="p_ai", profile=self.profile)
        self.assertTrue(res["ok"])
        ai = people_ai.get_person_ai(self.db, "p_ai")
        self.assertIsNotNone(ai)
        self.assertFalse(ai["confirmed"])
        self.assertFalse(ai["edited"])
        # User edit
        edited = people_ai.save_person_ai_override(self.db, "p_ai", {
            "relationship_label": "老同学", "recent_focus": ["我手动改的近况", "第二条"],
            "notes": ["生日在 6 月"], "how_i_call_them": ["阿明", "明明", "超出", "第四条"],
        })
        self.assertIsNotNone(edited)
        self.assertTrue(edited["edited"])
        self.assertEqual(edited["result"]["relationship_label"], "老同学")
        self.assertEqual(edited["result"]["notes"], ["生日在 6 月"])
        self.assertEqual(len(edited["result"]["how_i_call_them"]), 3)
        # Confirm
        confirmed = people_ai.confirm_person_ai(self.db, "p_ai", True)
        self.assertTrue(confirmed["confirmed"])
        # Formal tags accepted by user persist across regeneration
        people_ai.act_on_suggested_tag(self.db, "p_ai", "摄影", "accept")
        # Regenerate force: override + formal tags survive; confirmation resets because content changed
        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res2 = people_ai.generate_one(people_db=self.db, assets_db=self.assets, home=self.tmp,
                                          pid="p_ai", profile=self.profile, force=True)
        self.assertTrue(res2["ok"])
        ai2 = people_ai.get_person_ai(self.db, "p_ai")
        self.assertTrue(ai2["edited"])
        self.assertEqual(ai2["result"]["relationship_label"], "老同学")
        self.assertEqual(ai2["result"]["recent_focus"], ["我手动改的近况", "第二条"])
        self.assertFalse(ai2["confirmed"])
        conn = sqlite3.connect(str(self.db))
        tags = json.loads(conn.execute("SELECT tags_json FROM persons WHERE id='p_ai'").fetchone()[0])
        conn.close()
        self.assertIn("摄影", tags)
        # Explicit clear clears AI result/override/confirm state but keeps formal tags
        people_ai.clear_person_ai(self.db, "p_ai")
        self.assertIsNone(people_ai.get_person_ai(self.db, "p_ai"))
        conn = sqlite3.connect(str(self.db))
        tags = json.loads(conn.execute("SELECT tags_json FROM persons WHERE id='p_ai'").fetchone()[0])
        conn.close()
        self.assertIn("摄影", tags)

    def test_suggested_tag_accept_ignore_persist_and_invalid_rejected(self) -> None:
        # Seed AI directly through helper (no network): save override requires row, so fake result_json.
        conn = people_ai.connect_people(self.db)
        result = people_ai.normalize_ai_result(json.loads(self._mock_response()))
        conn.execute(
            "INSERT INTO person_ai(person_id,profile_id,model,status,error,fingerprint,result_json,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            ("p_ai", 1, "test-model", "ok", "", "fp", json.dumps(result, ensure_ascii=False), int(time.time())))
        conn.commit(); conn.close()
        ai = people_ai.get_person_ai(self.db, "p_ai")
        self.assertEqual(ai["result"]["suggested_tags"], ["老同学", "育儿"])  # 摄影 already formal tag
        out = people_ai.act_on_suggested_tag(self.db, "p_ai", "老同学", "accept")
        self.assertIn("老同学", out["tags"])
        self.assertEqual(out["ai"]["result"]["suggested_tags"], ["育儿"])
        out2 = people_ai.act_on_suggested_tag(self.db, "p_ai", "育儿", "ignore")
        self.assertEqual(out2["ai"]["result"]["suggested_tags"], [])
        self.assertIn("育儿", out2["ai"]["ignored_tags"])
        # Persisted on next read
        ai2 = people_ai.get_person_ai(self.db, "p_ai")
        self.assertEqual(ai2["result"]["suggested_tags"], [])
        self.assertIn("育儿", ai2["ignored_tags"])
        with self.assertRaises(ValueError):
            people_ai.act_on_suggested_tag(self.db, "p_ai", "不在词表", "accept")
        # Manual tags endpoint helper
        tags = people_ai.save_person_tags(self.db, "p_ai", ["摄影", "手动标签", "手动标签"])
        self.assertEqual(tags, ["摄影", "手动标签"])


    def test_api_routes_edit_confirm_tags_clear_and_list_filters(self) -> None:
        # Seed AI row + groups/daily for p_ai and a second person without AI.
        conn = people_ai.connect_people(self.db)
        result = people_ai.normalize_ai_result(json.loads(self._mock_response()))
        conn.execute(
            "INSERT INTO person_ai(person_id,profile_id,model,status,error,fingerprint,result_json,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            ("p_ai", 1, "test-model", "ok", "", "fp", json.dumps(result, ensure_ascii=False), int(time.time())))
        conn.commit(); conn.close()
        store = people.PeopleStore(self.cfg)
        add_person_row(store, "p_none", "没有印象的人", "chat_none", relation_type="family", tags=[])
        store.conn.execute("INSERT INTO person_groups(person_id,chat_id,group_name,msg_count) VALUES('p_ai','g1','测试群',3)")
        now = int(time.time())
        ym = time.strftime("%Y-%m", time.localtime(now))
        store.conn.execute("INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES('p_ai',?,?,?,?)", (ym, 20, 8, now))
        store.conn.commit(); store.close()

        # Edit via HTTP-like handle_api
        status, payload = people.handle_api("POST", "/api/people/ai/edit", {}, {
            "id": "p_ai", "window": "12m", "fields": {"relationship_label": "老同学", "notes": ["喜欢乌龙茶"]}
        }, self.cfg)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["ai"]["edited"])
        self.assertEqual(payload["person"]["ai"]["result"]["relationship_label"], "老同学")
        status, payload = people.handle_api("POST", "/api/people/ai/confirm", {}, {"id": "p_ai"}, self.cfg)
        self.assertEqual(status, 200)
        self.assertTrue(payload["person"]["ai"]["confirmed"])
        status, payload = people.handle_api("POST", "/api/people/ai/tag", {}, {"id": "p_ai", "tag": "老同学", "action": "accept"}, self.cfg)
        self.assertEqual(status, 200)
        self.assertIn("老同学", payload["person"]["tags"])
        status, payload = people.handle_api("POST", "/api/people/tags", {}, {"id": "p_ai", "tags": ["摄影", "手动标签"]}, self.cfg)
        self.assertEqual(status, 200)
        self.assertEqual(payload["tags"], ["摄影", "手动标签"])

        # List filters
        status, payload = people.handle_api("GET", "/api/people/list", {"relation": "family"}, {}, self.cfg)
        self.assertEqual([x["id"] for x in payload["items"]], ["p_none"])
        status, payload = people.handle_api("GET", "/api/people/list", {"has_ai": "1"}, {}, self.cfg)
        self.assertIn("p_ai", [x["id"] for x in payload["items"]])
        self.assertNotIn("p_none", [x["id"] for x in payload["items"]])
        status, payload = people.handle_api("GET", "/api/people/list", {"group_only": "1"}, {}, self.cfg)
        self.assertEqual([x["id"] for x in payload["items"]], ["p_ai"])
        status, payload = people.handle_api("GET", "/api/people/list", {"has_note": "1"}, {}, self.cfg)
        self.assertIn("p_ai", [x["id"] for x in payload["items"]])
        status, payload = people.handle_api("GET", "/api/people/list", {"tag": "手动标签", "brief": "1"}, {}, self.cfg)
        self.assertEqual([x["id"] for x in payload["items"]], ["p_ai"])
        # Brief item includes lastTs for recent sorting/row display
        self.assertIn("lastTs", payload["items"][0].get("stats", {}))

        # Person default: new AI fields + facts + basic stats; no love fields
        status, payload = people.handle_api("GET", "/api/people/person", {"id": "p_ai", "window": "12m"}, {}, self.cfg)
        self.assertEqual(status, 200)
        p = payload["person"]
        self.assertIn("facts", p)
        self.assertEqual(p["facts"]["interactions"], 20)
        self.assertEqual(p["facts"]["me"], 8)
        self.assertEqual(p["facts"]["group_count"], 1)
        self.assertIn("basic_stats", p)
        self.assertIn("recent_focus", p["ai"]["result"])
        self.assertIn("evidence_refs", p["ai"]["result"])
        self.assertNotIn("love", json.dumps(p["dimensions"], ensure_ascii=False).lower())
        # Clear AI via API
        status, payload = people.handle_api("POST", "/api/people/ai/clear", {}, {"id": "p_ai"}, self.cfg)
        self.assertEqual(status, 200)
        self.assertIsNone(payload["person"].get("ai"))


class PeopleRedesignStaticTests(unittest.TestCase):
    def test_native_people_redesign_markers(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        for needle in [
            "彼此的温度", "关系指数", "较上期", "互动指数", "联系指数", "负面指数",
            "联系连续性", "互惠度", "有效互动", "冷淡天数", "查看怎么算的 / 口径与公式",
            "BalanceBarsSection", "关系变化", "数据还不够，暂时画不出变化", "PersonTrendChart",
            "友情指数 · 4 个侧面", "友情与爱情的 7 个侧面", "爱情指数 未达门槛",
            "爱情指数默认隐藏 · 手动开启后才会计算", "根据聊天关键词估算，仅供关系观察参考",
            "人物故事", "AI 根据按开场、高密度节点与最近片段挑出的关键摘录（不是全文），整理成章节故事", "仅供记忆参考，可修改", "关系定位", "我叫 TA", "TA 叫我",
            "近况", "相处备忘", "依据", "看原消息", "确认无误", "清空 AI 故事", "你改过",
            "关于 TA", "别名 / 外号", "生日", "性格关键词", "手写备注", "共同群聊", "查看全部",
            "口径与公式（技术详情）", "上次联系", "搜姓名、备注、别名、群名…", "筛选",
            "编辑资料", "添加备注", "添加关系备注", "看聊天记录", "生成人物故事", "更新人物故事",
        ]:
            self.assertIn(needle, view, needle)
        for old in ["关系速览", "只列可核对的事实", "人物印象", "近况与日常",
                    "人物观察（实验性）", "评分与公式（技术详情）", "清空 AI 印象"]:
            self.assertNotIn(old, view, old)
        self.assertNotIn('techRow("closeness"', view)
        self.assertIn("groups.prefix(3)", view)
        models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        for needle in ["recentFocus", "evidenceRefs", "suggestedTags", "ignoredTags", "relationFilter", "hasAI", "respondSuggestedTag", "story"]:
            self.assertIn(needle, models, needle)


def people_ai_test_cfg(tmp: Path):
    from types import SimpleNamespace
    from wca.paths import Paths
    data = tmp / "data"; data.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(paths=Paths(wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
                                       mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json", work_dir=data))


def make_assets_full(tmp: Path, messages):
    db = tmp / "data" / "assets.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, "
                 "base_type INTEGER, local_id INTEGER, db_shard INTEGER)")
    conn.execute("CREATE TABLE chats (chat_id TEXT PRIMARY KEY, md5 TEXT, display_name TEXT, kind TEXT, msg_count INTEGER, first_ts INTEGER, last_ts INTEGER)")
    for cid in {m[0] for m in messages}:
        conn.execute("INSERT INTO chats(chat_id,md5,display_name,kind,msg_count,first_ts,last_ts) VALUES(?,?,?,?,?,?,?)",
                     (cid, "md5" + cid, "测试会话", "contact", len(messages), min(m[2] for m in messages), max(m[2] for m in messages)))
    for i, (chat_id, is_sender, ts, content) in enumerate(messages, 1):
        conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)", (chat_id, is_sender, ts, content, 1, i, 1))
    conn.commit(); conn.close()
    return db


if __name__ == "__main__":
    unittest.main()
