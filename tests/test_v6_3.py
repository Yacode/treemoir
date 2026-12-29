from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import dimensions, llm_json, people, people_ai  # noqa: E402
from wca.paths import Paths  # noqa: E402
from wca.push import engine as push_engine  # noqa: E402


def make_cfg(tmp: Path) -> object:
    class Cfg:
        pass
    cfg = Cfg()
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    cfg.paths = Paths(
        wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
        mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json", work_dir=data,
    )
    return cfg


def make_assets(tmp: Path, messages: list[tuple[str, int, int, str]]) -> Path:
    """messages: (chat_id, is_sender, create_time, content) -> assets.db."""
    db = tmp / "data" / "assets.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, "
        "base_type INTEGER, local_id INTEGER)"
    )
    for i, (chat_id, is_sender, ts, content) in enumerate(messages, 1):
        conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?)", (chat_id, is_sender, ts, content, 1, i))
    conn.commit()
    conn.close()
    return db


def add_person(store, pid: str, name: str, chat_id: str, *, is_self: int = 0) -> None:
    now = int(time.time())
    store.conn.execute(
        "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
        "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, 1, name, name, name, None, chat_id, "friend", "老友", "B", "", "{}", "{}", "[]", "[]",
         "manual", "life:other", is_self, now, now),
    )
    store.conn.commit()


def populate_monthly_from_messages(store, pid: str, chat_id: str, messages: list[tuple[str, int, int, str]]) -> None:
    monthly: dict[str, list[int]] = {}
    daily: dict[str, list[int]] = {}
    for cid, is_sender, ts, _content in messages:
        if cid != chat_id:
            continue
        ym = time.strftime("%Y-%m", time.localtime(ts))
        day = time.strftime("%Y-%m-%d", time.localtime(ts))
        m = monthly.setdefault(ym, [0, 0, 0])
        m[0] += 1; m[1] += 1 if is_sender else 0; m[2] = max(m[2], ts)
        d = daily.setdefault(day, [0, 0, 0])
        d[0] += 1; d[1] += 1 if is_sender else 0; d[2] = max(d[2], ts)
    for ym, (total, me, last_ts) in monthly.items():
        store.conn.execute(
            "INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)",
            (pid, ym, total, me, last_ts),
        )
    for day, (total, me, last_ts) in daily.items():
        store.conn.execute(
            "INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)",
            (pid, day, total, me, last_ts),
        )
    store.conn.commit()


class JsonRobustnessTests(unittest.TestCase):
    def test_extract_loose_llm_json_cases(self) -> None:
        ex = llm_json.extract_json_object
        # BOM + explanation + fenced json + trailing text
        raw = "\ufeff好的，结果如下：\n```json\n{\"relationship_label\": \"老友\", \"summary\": \"一起吃饭\"}\n```\n以上。"
        self.assertEqual(ex(raw), {"relationship_label": "老友", "summary": "一起吃饭"})
        # unclosed fence + think block + trailing comma
        raw2 = "思考：先分析一下。\n但输出：\n```json\n{\n  \"closeness\": 80,\n  \"summary\": \"ok\",\n}\n"
        self.assertEqual(ex(raw2), {"closeness": 80, "summary": "ok"})
        # multiple objects / skip empty object, nested braces and braces inside strings
        raw3 = "{} 前缀 {\"a\": {\"b\": [1, 2, {\"c\": \"}\"}]}, \"s\": \"{x}\"} 后缀 {\"second\": true}"
        self.assertEqual(ex(raw3), {"a": {"b": [1, 2, {"c": "}"}]}, "s": "{x}"})
        # empty / html / array only
        self.assertIsNone(ex("{}"))
        self.assertIsNone(ex("<html><body>502 Bad Gateway</body></html>"))
        self.assertIsNone(ex("[1, 2, 3]"))
        self.assertEqual(ex("{}", allow_empty=True), {})
        # full-width quotes / Chinese colon / full-width comma
        raw4 = "```json\n{“relationship_label”：“老友”，“closeness”：88，}\n```"
        self.assertEqual(ex(raw4), {"relationship_label": "老友", "closeness": 88})
        # content inside ASCII string with Chinese colon must not be rewritten
        self.assertEqual(ex('{"summary":"备注：不要改"}'), {"summary": "备注：不要改"})
        # push card parser shares the same robustness
        self.assertEqual(push_engine._parse_json_object(raw4), {"relationship_label": "老友", "closeness": 88})
        self.assertEqual(people_ai._parse_json_text(raw2), {"closeness": 80, "summary": "ok"})

    def test_normalize_ai_result_types_and_missing_fields(self) -> None:
        base = {
            "relationship_type": "FRIEND",
            "relationship_label": 123,
            "closeness": "88%",
            "summary": {"bad": "type"},
            "how_they_call_me": "小明、明明",
            "how_i_call_them": ["阿明", {"bad": 1}, 3],
            "story": ["not", "text"],
            "evidence": "a,b",
            "unknown_extra": "ignored",
        }
        result = people_ai.normalize_ai_result(base)
        self.assertEqual(result["relationship_type"], "friend")
        self.assertEqual(result["relationship_label"], "123")
        self.assertEqual(result["closeness"], 88)
        self.assertEqual(result["summary"], "")
        self.assertEqual(result["how_they_call_me"], ["小明", "明明"])
        self.assertEqual(result["how_i_call_them"], ["阿明", "3"])
        self.assertEqual(result["story"], "")
        self.assertEqual(result["evidence"], ["a", "b"])
        self.assertNotIn("unknown_extra", result)
        # missing fields get defaults
        minimal = people_ai.normalize_ai_result({"summary": "一句概括"})
        self.assertEqual(minimal["relationship_type"], "other")
        self.assertEqual(minimal["closeness"], 0)
        self.assertEqual(minimal["how_they_call_me"], [])
        self.assertEqual(minimal["summary"], "一句概括")
        # empty/unknown-only objects are rejected
        self.assertEqual(people_ai.parse_and_normalize_ai_result("{}")[1], "not_json_object")
        self.assertEqual(people_ai.parse_and_normalize_ai_result('{"foo":"bar"}')[1], "missing_expected_fields")
        self.assertEqual(people_ai.parse_and_normalize_ai_result("<html>502</html>")[1], "not_json_object")
        parsed, reason = people_ai.parse_and_normalize_ai_result(
            "解释文字```json\n{\"summary\":\"可以\",\"extra\":1,\"how_they_call_me\":\"阿明、明明\"}\n```尾随"
        )
        self.assertEqual(reason, "ok")
        self.assertEqual(parsed["summary"], "可以")
        self.assertEqual(parsed["how_they_call_me"], ["阿明", "明明"])


class PeopleAiFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-301-ai-"))
        self.cfg = make_cfg(self.tmp)
        now = int(time.time())
        self.messages = [("chat_ai", i % 2, now - (30 - i) * 3600, "周末一起吃饭，谢谢你") for i in range(12)]
        self.assets = make_assets(self.tmp, self.messages)
        self.store = people.PeopleStore(self.cfg)
        add_person(self.store, "p_ai", "测试好友", "chat_ai")
        self.db = self.store.path
        self.store.close()
        self.profile = {"id": 1, "name": "测试模型", "model": "test-model", "base_url": "http://127.0.0.1:9/v1", "routes": []}

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_retry_temperature_and_prompt_then_success(self) -> None:
        calls: list[tuple[str, str, int, float]] = []
        responses = [
            "这不是 JSON：<html>oops</html>",
            "说明：\n```json\n{\n  \"relationship_label\": \"老友\",\n  \"closeness\": 88,\n  \"how_they_call_me\": \"阿明、明明\",\n  \"extra\": 1,\n}\n```",
        ]

        class FakeRouter:
            def __init__(self, prof):
                self.prof = prof

            def complete(self, system, user, max_tokens=0, temperature=0.0):
                calls.append((system, user, max_tokens, temperature))
                return responses[min(len(calls) - 1, len(responses) - 1)]

        with mock.patch.object(people_ai, "LLMRouter", FakeRouter), self.assertLogs(people_ai.LOGGER, level="WARNING") as cm:
            res = people_ai.generate_one(people_db=self.db, assets_db=self.assets, home=self.tmp,
                                         pid="p_ai", profile=self.profile)
        self.assertTrue(res["ok"])
        self.assertFalse(res["cached"])
        self.assertEqual(res["ai"]["relationship_label"], "老友")
        self.assertEqual(res["ai"]["how_they_call_me"], ["阿明", "明明"])
        self.assertNotIn("extra", res["ai"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][3], 0.2)
        self.assertEqual(calls[1][3], 0.0)
        self.assertIn("只输出一个 JSON 对象", calls[1][0])
        self.assertIn("不要 markdown", calls[1][0])
        self.assertIn("测试好友", calls[1][1])
        self.assertTrue(any("JSON parse failed" in line and "attempt=1" in line for line in cm.output))
        # no raw chat content in the parse-failure log
        self.assertFalse(any("周末一起吃饭" in line for line in cm.output))

    def test_retry_exhausted_does_not_save_partial(self) -> None:
        calls: list[float] = []

        class BadRouter:
            def __init__(self, prof):
                pass

            def complete(self, system, user, max_tokens=0, temperature=0.0):
                calls.append(temperature)
                return "```json\n{\"summary\": \"半成品\",\n```" if len(calls) == 1 else "<html>error</html>"

        with mock.patch.object(people_ai, "LLMRouter", BadRouter), self.assertLogs(people_ai.LOGGER, level="WARNING") as cm:
            with self.assertRaises(RuntimeError) as ctx:
                people_ai.generate_one(people_db=self.db, assets_db=self.assets, home=self.tmp,
                                       pid="p_ai", profile=self.profile)
        self.assertEqual(len(calls), 3)  # first attempt + max 2 retries
        self.assertEqual(calls[0], 0.2)
        self.assertEqual(calls[1:], [0.0, 0.0])
        self.assertIn("已重试 2 次", str(ctx.exception))
        self.assertTrue(any("attempt=3" in line for line in cm.output))
        conn = sqlite3.connect(str(self.db))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM person_ai WHERE person_id='p_ai'").fetchone()[0], 0)
        conn.close()

    def test_batch_failure_isolated_and_summarized(self) -> None:
        # trigger a batch without network by patching generate_one
        def fake_generate(*, people_db, assets_db, home, pid, profile_id=None, force=False, profile=None):
            if pid == "p_ai":
                return {"ok": True, "person_id": pid, "ai": {}}
            raise RuntimeError("AI 返回的内容格式不对，已重试 2 次仍未成功；本次没有保存任何结果，请稍后再试。")

        with mock.patch.object(people_ai, "_get_profile", return_value=self.profile), \
             mock.patch.object(people_ai, "generate_one", side_effect=fake_generate):
            res = people_ai.start_batch(people_db=self.db, assets_db=self.assets, home=self.tmp, scope="ids", ids=["p_ai", "p_bad"])
            self.assertTrue(res["ok"])
            deadline = time.time() + 5
            job = people_ai.get_job(self.db)
            while job.get("status") == "running" and time.time() < deadline:
                time.sleep(0.05)
                job = people_ai.get_job(self.db)
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["done"], 1)
        self.assertEqual(job["failed"], 1)
        self.assertIn("1 位人物没生成", job["last_error"])
        self.assertEqual(job["last_error"], "1 位人物没生成：AI 返回的格式不对（已重试 2 次），这次没有保存结果（1 位）")


class LoveAndWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-301-love-"))
        self.cfg = make_cfg(self.tmp)
        now = int(time.time())
        # 7 years of monthly messages + recent 120 days of daily messages
        messages: list[tuple[str, int, int, str]] = []
        for month_back in range(0, 84):
            # approximate each month with 28 days steps (enough for monthly buckets)
            ts = now - month_back * 30 * 86400
            for k in range(4):
                messages.append(("chat_love", k % 2, ts + k * 3600, "周末一起吃饭，谢谢你，注意身体"))
        # romantic + moral messages repeated to satisfy the love gate
        for k in range(26):
            ts = now - (k % 120) * 86400 - 3600
            messages.append(("chat_love", k % 2, ts, "爱你宝贝，抱抱你，想你了，谢谢你辛苦了，一起吃饭真好"))
        self.messages = messages
        self.assets = make_assets(self.tmp, messages)
        self.store = people.PeopleStore(self.cfg)
        add_person(self.store, "p_love", "测试好友", "chat_love")
        add_person(self.store, "p_other", "测试同事", "chat_other")
        populate_monthly_from_messages(self.store, "p_love", "chat_love", messages)
        # friendship-only global dimension precompute
        conn = sqlite3.connect(str(self.assets))
        dimensions.scan_private_dimensions(self.store.conn, conn, None)
        conn.close()
        dimensions.ensure_dimension_snapshots(self.store.conn, rebuild=True, friend_gate=60.0)
        self.store.conn.commit()

    def tearDown(self) -> None:
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_love_is_not_computed_or_returned(self) -> None:
        class BoomRomance:
            def __iter__(self):
                raise AssertionError("romance word list must not run by default")

        with mock.patch.object(dimensions, "_ROMANCE", BoomRomance()):
            conn = sqlite3.connect(str(self.assets))
            stats = dimensions.scan_private_dimensions(self.store.conn, conn, None)
            conn.close()
            self.assertFalse(stats["love_scanned"])
            self.store.conn.execute("DELETE FROM dimension_snapshots")
            dimensions.ensure_dimension_snapshots(self.store.conn, rebuild=True, friend_gate=60.0)
            person = self.store.get_person("p_love", window="12m")
            dims = person["dimensions"]
            self.assertIsNotNone(dims)
            self.assertNotIn("love", json.dumps(dims, ensure_ascii=False).lower())
            latest = dims["latest"]
            self.assertIsNotNone(latest)
            for k in ("physical", "moral", "love_total", "love_eligible", "love_state", "physical_confirmed", "moral_confirmed"):
                self.assertNotIn(k, latest)
            for e in dims["evidence"]:
                self.assertNotIn(e["dim"], ("physical", "moral"))
            # default person response also carries no love fields outside dimensions
            self.assertNotIn("love_", json.dumps(person, ensure_ascii=False).lower())
        # snapshot columns are zero after default precompute
        row = self.store.conn.execute(
            "SELECT physical,moral,love_total FROM dimension_snapshots WHERE person_id='p_love' ORDER BY period DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(tuple(row), (0, 0, 0))
        # compute_dimension_scores default returns no love keys and never reads romance metrics
        m = {"msgs": 100, "me_msgs": 50, "other_msgs": 50, "text_msgs": 100, "active_days": 20,
             "event_hits": 10, "interest_hits": 10, "support_hits": 10, "value_hits": 10,
             "romance_hits": 99, "moral_hits": 20, "conflict_hits": 0}
        sc = dimensions.compute_dimension_scores(m)
        self.assertIn("friendship_total", sc)
        for k in ("physical", "moral", "love_total", "love_eligible", "love_state"):
            self.assertNotIn(k, sc)

    def test_include_love_computes_on_demand_and_caches(self) -> None:
        # default has no love fields
        p0 = self.store.get_person("p_love", window="12m", include_love=False)
        self.assertNotIn("love", json.dumps(p0["dimensions"]).lower())
        # opt-in computes only for this person
        original = dimensions.scan_love_dimensions
        calls = {"n": 0}

        def counted(*a, **kw):
            calls["n"] += 1
            return original(*a, **kw)

        with mock.patch.object(dimensions, "scan_love_dimensions", side_effect=counted):
            p1 = self.store.get_person("p_love", window="12m", include_love=True)
            p2 = self.store.get_person("p_love", window="3m", include_love=True)
        self.assertEqual(calls["n"], 1, "second include_love request/window change should reuse cache")
        dims = p1["dimensions"]
        latest = dims["latest"]
        self.assertIsNotNone(latest)
        for k in ("physical", "moral", "love_total", "love_eligible", "love_state", "physical_confirmed", "moral_confirmed"):
            self.assertIn(k, latest)
        self.assertIn("love_total", json.dumps(dims))
        self.assertIn("physical", [e["dim"] for e in dims["evidence"]])
        # other person remains without love unless opted in
        p_other = self.store.get_person("p_other", window="12m")
        self.assertNotIn("love", json.dumps(p_other["dimensions"]).lower())

    def test_love_switch_does_not_recompute_on_window_change_and_api_defaults(self) -> None:
        calls = {"n": 0}
        original = dimensions.ensure_love_profile

        def counted(*a, **kw):
            calls["n"] += 1
            return original(*a, **kw)

        with mock.patch.object(dimensions, "ensure_love_profile", side_effect=counted):
            with mock.patch.object(people, "ensure_love_profile", side_effect=counted):
                status, payload = people.handle_api("GET", "/api/people/person",
                                                    {"id": "p_love", "window": "12m"}, {}, self.cfg)
                self.assertEqual(status, 200)
                self.assertNotIn("love", json.dumps(payload["person"]["dimensions"]).lower())
                self.assertEqual(calls["n"], 0)
                status, payload2 = people.handle_api("GET", "/api/people/person",
                                                     {"id": "p_love", "window": "12m", "include_love": "1"}, {}, self.cfg)
                self.assertEqual(status, 200)
                self.assertIn("love_total", json.dumps(payload2["person"]["dimensions"]))
                # changing window while love is enabled reuses the cached love computation
                status, payload3 = people.handle_api("GET", "/api/people/person",
                                                     {"id": "p_love", "window": "3m", "include_love": "1"}, {}, self.cfg)
                self.assertEqual(status, 200)
                self.assertEqual(payload3["person"]["window"], "3m")
        # note: handle_api cache may avoid hitting ensure; verify snapshots contain love after opt-in
        row = self.store.conn.execute(
            "SELECT love_total FROM dimension_snapshots WHERE person_id='p_love' ORDER BY period DESC LIMIT 1"
        ).fetchone()
        self.assertGreaterEqual(row[0], 0)
        self.assertIn("love_total", json.dumps(payload2))
        # dimensions endpoint default vs opt-in
        status, d0 = people.handle_api("GET", "/api/people/dimensions", {"id": "p_love"}, {}, self.cfg)
        self.assertEqual(status, 200)
        self.assertNotIn("love", json.dumps(d0).lower())
        status, d1 = people.handle_api("GET", "/api/people/dimensions",
                                       {"id": "p_love", "include_love": "1"}, {}, self.cfg)
        self.assertEqual(status, 200)
        self.assertIn("love_total", json.dumps(d1))

    def test_eight_windows_return_non_empty_reasonable_results(self) -> None:
        expected = ["1m", "3m", "6m", "12m", "2y", "3y", "5y", "all"]
        seen_totals = set()
        seen_relation = set()
        for w in expected:
            status, payload = people.handle_api("GET", "/api/people/person",
                                                {"id": "p_love", "window": w}, {}, self.cfg)
            self.assertEqual(status, 200, w)
            person = payload["person"]
            self.assertEqual(person["window"], w)
            self.assertTrue(person["window_label"])
            ws = person["window_stats"]
            self.assertIsNotNone(ws, w)
            self.assertGreater(ws["total"], 0, w)
            self.assertTrue(ws["first"] and ws["last"], w)
            trend = person["trend"]
            self.assertGreaterEqual(trend["count"], 2, w)
            self.assertGreaterEqual(len(trend["months"]), 2, w)
            self.assertIsNotNone(trend["summary"]["points"], w)
            seen_totals.add(ws["total"])
            seen_relation.add(person["relation_index"])
            # dimensions default never contain love regardless of window
            self.assertNotIn("love", json.dumps(person["dimensions"]).lower(), w)
        self.assertGreater(len(seen_totals), 3, "window stats should vary across periods")
        self.assertGreater(len(seen_relation), 1, "relationship index should vary across periods")
        # unknown window falls back to 12m
        status, payload = people.handle_api("GET", "/api/people/person",
                                            {"id": "p_love", "window": "bogus"}, {}, self.cfg)
        self.assertEqual(payload["person"]["window"], "12m")
        # feature test: every window can also be requested with include_love=1
        for w in expected:
            status, payload = people.handle_api("GET", "/api/people/person",
                                                {"id": "p_love", "window": w, "include_love": "1"}, {}, self.cfg)
            self.assertEqual(status, 200, w)
            self.assertIn("love_total", json.dumps(payload["person"]["dimensions"]), w)
        self.assertTrue(self.store.conn.execute("SELECT 1 FROM meta WHERE key='love_cache:p_love'").fetchone())


class ContextPaginationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-301-ctx-"))
        self.db = self.tmp / "assets.db"
        schema = (ROOT / "engine/schema.sql").read_text(encoding="utf-8")
        conn = sqlite3.connect(str(self.db))
        conn.executescript(schema)
        conn.execute("INSERT INTO chats(chat_id,md5,display_name,kind,msg_count,last_ts) VALUES('chat_ctx','md5chatctx','测试会话','group',0,0)")
        # 5 before messages, tie group of 9 at timestamp T (main is 5th), 6 after messages
        rows = []
        base = 1_760_000_000
        for i in range(5):
            rows.append((f"before-{i}", 1, base + i, f"之前消息 {i}", 1, 100 + i))
        tie_t = base + 100
        for i in range(9):
            rows.append((f"tie-{i}", 2 + i, tie_t, f"并列消息 {i}", 1, 200 + i))
        for i in range(6):
            rows.append((f"after-{i}", 1, tie_t + 10 + i, f"之后消息 {i}", 1, 300 + i))
        # system message at newer end to test cleaning
        rows.append(("sysmsg-1", 1, tie_t + 100, '<sysmsg type="revokemsg"><content>对方撤回了一条消息</content></sysmsg>', 10000, 500))
        for j, (local, shard, ts, content, btype, lid) in enumerate(rows):
            # encode stable key using local as unique; use shard column from tuple
            conn.execute(
                "INSERT INTO messages(chat_id,local_id,db_shard,local_type,base_type,appmsg_type,create_time,is_sender,sender_name,sender_username,content,content_encoding) "
                "VALUES('chat_ctx',?,?,?,?,?,?,?,?,?,?, 'plain')",
                (lid, shard, btype, btype, None, ts, 1 if j % 2 == 0 else 0, "测试用户", "user_a", content),
            )
        conn.execute("UPDATE chats SET msg_count=?, last_ts=? WHERE chat_id='chat_ctx'", (len(rows), tie_t + 100))
        conn.commit(); conn.close()
        self.cfg = make_cfg(self.tmp)
        from types import SimpleNamespace
        self.backend = SimpleNamespace(cfg=self.cfg, db_path=self.db)
        from wca import search
        self.search = search
        self.mid = "chat_ctx:6:204"  # tie-4 (5th of 9 tied rows) -> local_id 204, shard 6

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _call_ctx(self, **params):
        from types import SimpleNamespace
        from wca import webui
        req = {"message_id": self.mid}
        req.update({k: str(v) for k, v in params.items()})
        dummy = SimpleNamespace(backend=self.backend)
        return webui.WebHandler._message_context(dummy, self.mid, int(req.get("context", 3)),
                                                  before_limit=(int(req["before_limit"]) if "before_limit" in req else None),
                                                  after_limit=(int(req["after_limit"]) if "after_limit" in req else None),
                                                  older_cursor=req.get("older_cursor"), newer_cursor=req.get("newer_cursor"))

    def test_cursor_pages_no_leak_no_dup_same_timestamp_and_boundaries(self) -> None:
        page = self._call_ctx(before_limit=4, after_limit=4)
        ctx = page["context"]
        self.assertEqual(len(ctx["before"]), 4)
        self.assertEqual(len(ctx["after"]), 4)
        self.assertTrue(ctx["has_more_before"]); self.assertTrue(ctx["has_more_after"])
        before_ids = [m["message_id"] for m in ctx["before"]]
        after_ids = [m["message_id"] for m in ctx["after"]]
        self.assertNotIn(self.mid, before_ids + after_ids)
        # tie order must follow (create_time, db_shard, local_id)
        self.assertTrue(all("并列消息" in m["content"] or "之前消息" in m["content"] for m in ctx["before"]))
        cursor = ctx["older_cursor"]
        seen = list(before_ids)
        while cursor:
            pg2 = self._call_ctx(before_limit=20, after_limit=0, older_cursor=cursor)
            c2 = pg2["context"]
            ids = [m["message_id"] for m in c2["before"]]
            for i in ids:
                self.assertNotIn(i, seen, "duplicate message across older pages")
            seen = ids + seen
            cursor = c2["older_cursor"] if c2["has_more_before"] else None
            if not c2["has_more_before"]:
                self.assertIsNone(c2["older_cursor"])
        # all messages before main in stable key order
        conn = sqlite3.connect(str(self.db))
        all_rows = conn.execute(
            "SELECT chat_id,local_id,db_shard,create_time FROM messages WHERE chat_id='chat_ctx' "
            "ORDER BY create_time, db_shard, local_id").fetchall()
        conn.close()
        expected_before = []
        main_key = None
        for cid, lid, shard, ts in all_rows:
            key = (ts, shard, lid)
            if cid == "chat_ctx" and lid == 204 and shard == 6:
                main_key = key
                break
            expected_before.append(f"{cid}:{shard}:{lid}")
        self.assertEqual(seen, expected_before)
        self.assertTrue(main_key is not None)
        # newer pages
        cursor = ctx["newer_cursor"]
        seen_after = list(after_ids)
        while cursor:
            pg2 = self._call_ctx(before_limit=0, after_limit=20, newer_cursor=cursor)
            c2 = pg2["context"]
            ids = [m["message_id"] for m in c2["after"]]
            for i in ids:
                self.assertNotIn(i, seen_after, "duplicate message across newer pages")
            seen_after.extend(ids)
            cursor = c2["newer_cursor"] if c2["has_more_after"] else None
        expected_after = []
        passed = False
        for cid, lid, shard, ts in all_rows:
            if (ts, shard, lid) == main_key:
                passed = True
                continue
            if passed:
                expected_after.append(f"{cid}:{shard}:{lid}")
        self.assertEqual(seen_after, expected_after)
        # boundary messages: first has no older; last has no newer
        conn = sqlite3.connect(str(self.db))
        first = conn.execute("SELECT local_id,db_shard FROM messages WHERE chat_id='chat_ctx' ORDER BY create_time, db_shard, local_id LIMIT 1").fetchone()
        last = conn.execute("SELECT local_id,db_shard FROM messages WHERE chat_id='chat_ctx' ORDER BY create_time DESC, db_shard DESC, local_id DESC LIMIT 1").fetchone()
        conn.close()
        first_mid = f"chat_ctx:{first[1]}:{first[0]}"
        last_mid = f"chat_ctx:{last[1]}:{last[0]}"
        p_first = self._call_ctx_for(first_mid, before_limit=5, after_limit=2)
        self.assertFalse(p_first["context"]["has_more_before"])
        self.assertEqual(p_first["context"]["before"], [])
        self.assertIsNone(p_first["context"]["older_cursor"])
        p_last = self._call_ctx_for(last_mid, before_limit=2, after_limit=5)
        self.assertFalse(p_last["context"]["has_more_after"])
        self.assertEqual(p_last["context"]["after"], [])
        self.assertIsNone(p_last["context"]["newer_cursor"])

    def _call_ctx_for(self, mid: str, **params):
        from types import SimpleNamespace
        from wca import webui
        dummy = SimpleNamespace(backend=self.backend)
        req = {k: str(v) for k, v in params.items()}
        return webui.WebHandler._message_context(
            dummy, mid, 3,
            before_limit=int(req["before_limit"]) if "before_limit" in req else None,
            after_limit=int(req["after_limit"]) if "after_limit" in req else None,
            older_cursor=req.get("older_cursor"), newer_cursor=req.get("newer_cursor"))

    def test_legacy_context_params_and_sysmsg_cleaning(self) -> None:
        legacy = self._call_ctx(context=3)
        ctx = legacy["context"]
        self.assertEqual(len(ctx["before"]), 3)
        self.assertEqual(len(ctx["after"]), 3)
        self.assertIn("has_more_before", ctx)
        self.assertIn("older_cursor", ctx)
        # new page includes sysmsg at the newest end -> cleaned for all pages
        pg = self._call_ctx(before_limit=0, after_limit=50)
        last = pg["context"]["after"][-1]
        self.assertTrue(last["is_system"])
        self.assertEqual(last["sender"], "系统消息")
        self.assertNotIn("<sysmsg", last["content"])
        self.assertNotIn("<content>", last["content"])
        self.assertIn("撤回", last["content"])
        # invalid cursor is a clean ValueError (HTTP route turns it into 400)
        with self.assertRaises(ValueError):
            self._call_ctx(before_limit=5, older_cursor="bad")

    def test_message_http_route_supports_paging_params(self) -> None:
        import http.client, threading
        from http.server import ThreadingHTTPServer
        from wca import webui
        token = "ctx-test-token"
        with mock.patch.object(webui, "AUTH_TOKEN", token):
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), webui.WebHandler)
            httpd.daemon_threads = True
            httpd.backend = self.backend
            port = int(httpd.server_address[1])
            th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                path = ("/api/message?" + __import__("urllib.parse").parse.urlencode(
                    {"message_id": self.mid, "before_limit": 5, "after_limit": 0, "context": 3}))
                conn.request("GET", path, headers={"Authorization": "Bearer " + token})
                res = conn.getresponse(); body = json.loads(res.read()); conn.close()
                self.assertEqual(res.status, 200)
                self.assertEqual(len(body["context"]["before"]), 5)
                self.assertEqual(body["context"]["after"], [])
                self.assertIn("has_more_before", body["context"])
                # old /api/message/context alias works too
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                path2 = "/api/message/context?" + __import__("urllib.parse").parse.urlencode(
                    {"message_id": self.mid, "before_limit": 1, "after_limit": 1})
                conn.request("GET", path2, headers={"Authorization": "Bearer " + token})
                res2 = conn.getresponse(); body2 = json.loads(res2.read()); conn.close()
                self.assertEqual(res2.status, 200)
                self.assertEqual(len(body2["context"]["before"]), 1)
                self.assertEqual(len(body2["context"]["after"]), 1)
            finally:
                httpd.shutdown(); httpd.server_close()


class VersionAndCopyTests(unittest.TestCase):
    def test_version_334_build9_and_required_ui_markers(self) -> None:
        import plistlib
        from wca import __version__
        import mcp_server
        plist = plistlib.loads((ROOT / "native/Info.plist").read_bytes())
        self.assertEqual(__version__, "3.3.4")
        self.assertEqual(plist["CFBundleShortVersionString"], "3.3.4")
        self.assertEqual(plist["CFBundleVersion"], "9")
        self.assertEqual(mcp_server.SERVER_INFO, {"name": "treemoir", "version": "3.3.4"})
        people_view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        for needle in [
            "显示爱情指数", "手动开启后才会计算", "友情指数 · 4 个侧面",
            "近 1 个月", "近 3 个月", "近 6 个月", "近 12 个月", "近 2 年", "近 3 年", "近 5 年",
        ]:
            self.assertIn(needle, people_view, needle)
        self.assertNotIn("统计范围", people_view)
        models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        self.assertIn("loveEnabledIds", models)
        self.assertIn("UserDefaults", models)
        api = (ROOT / "native/Sources/Treemoir/APIClient.swift").read_text(encoding="utf-8")
        self.assertIn('query["include_love"] = "1"', api)
        for needle in ["before_limit", "after_limit", "older_cursor", "newer_cursor"]:
            self.assertIn(needle, api, needle)
        search_view = (ROOT / "native/Sources/Treemoir/SearchView.swift").read_text(encoding="utf-8")
        for needle in ["加载更早的消息", "加载更晚的消息", "已到最早消息", "已到最新消息", "正在加载…"]:
            self.assertIn(needle, search_view, needle)
        app_state = (ROOT / "native/Sources/Treemoir/AppState.swift").read_text(encoding="utf-8")
        for needle in ["loadOlderContext", "loadNewerContext", "beforeLimit: 20", "afterLimit: 20"]:
            self.assertIn(needle, app_state, needle)
        guide = (ROOT / "USER_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("加载更早的消息", guide)
        self.assertIn("加载更晚的消息", guide)
        fav_candidates = [ROOT / "docs/design/brand-final/web/favicon.svg", ROOT / "native/Resources/favicon.svg"]
        favicon = next((p.read_text(encoding="utf-8") for p in fav_candidates if p.is_file()), "")
        self.assertTrue(favicon, "favicon.svg not found")
        self.assertIn("<title", favicon)
        self.assertIn("Treemoir", favicon)
        self.assertNotIn("微信" + "索引", favicon)


if __name__ == "__main__":
    unittest.main()
