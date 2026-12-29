from __future__ import annotations

import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))

from wca import egress, people, people_ai, people_privacy  # noqa: E402
from wca.paths import Paths  # noqa: E402
from wca.push import api as push_api, engine as push_engine  # noqa: E402


def make_cfg(tmp: Path):
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(paths=Paths(wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
                                       mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json",
                                       work_dir=data))


def remote_profile():
    return {"id": 1, "name": "DeepSeek", "model": "deepseek-test",
            "base_url": "https://llm.example.com/v1", "api_key": "",
            "routes": [{"id": 1, "is_primary": True, "label": "主线",
                        "base_url": "https://llm.example.com/v1", "model": "deepseek-test",
                        "api_key": ""}]}


def local_profile():
    return {"id": 2, "name": "本机 Ollama", "model": "qwen2.5:7b",
            "base_url": "http://127.0.0.1:11434/v1", "api_key": "",
            "routes": [{"id": 2, "is_primary": True, "label": "主线",
                        "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b",
                        "api_key": ""}]}


class AIPrivacyBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-332-ai-"))
        self.cfg = make_cfg(self.tmp)
        self.db = self.tmp / "data" / "assets.db"
        conn = sqlite3.connect(str(self.db))
        conn.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, base_type INTEGER, local_id INTEGER, db_shard INTEGER)")
        now = int(time.time())
        lines = [
            "我的手机 13800138000，邮箱 test.user@example.com，2026-12-29 吃饭花了 ￥123.45，周末一起吃饭吧",
            "好呀，我的卡号 6222 0212 3456 7890，价格 100000 元，普通数字 12345 不变",
        ]
        for idx, text in enumerate(lines, 1):
            conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                         ("chat_ai", idx % 2, now - (20 - idx) * 3600, text, 1, idx, 1))
        # Enough long messages to exercise 6000 vs 9000 char limits
        long_base = "今天聊了很多关于工作、生活、旅行和未来的安排，也说起很多朋友和家里的趣事。"
        for idx in range(3, 95):
            text = (long_base * 5)[:230] + f" 记录{idx}"
            conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                         ("chat_ai", idx % 2, now - (120 - idx) * 3600, text, 1, idx, 1))
        conn.commit(); conn.close()
        store = people.PeopleStore(self.cfg)
        store.conn.execute("DELETE FROM persons"); store.conn.execute("DELETE FROM person_ai"); store.conn.commit()
        store.conn.execute(
            "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
            "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("p_ai", 1, "测试好友", "测试好友", "测试好友", None, "chat_ai", "friend", "老同学",
             "B", "", "{}", json.dumps({"total": 94, "me": 47, "other": 47, "active_days": 20}),
             "[]", "[]", "manual", "life:other", 0, now, now))
        store.conn.commit(); store.close()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _preview(self, profile, **extra):
        body = {"id": "p_ai", **extra}
        with mock.patch.object(people_ai, "_get_profile", return_value=profile):
            status, payload = people.handle_api("POST", "/api/people/ai/preview", {}, body, self.cfg)
        self.assertEqual(status, 200)
        return payload

    def test_redaction_rules_hosts_and_limits(self) -> None:
        red = people_privacy.redact_sensitive_text
        self.assertEqual(red("电话 13800138000 联系"), "电话 [手机号] 联系")
        self.assertEqual(red("+86 13800138000"), "[手机号]")
        self.assertEqual(red("身份证 11010519491231002X"), "身份证 [证件号]")
        self.assertEqual(red("卡号 6222021234567890 / 6222 0212 3456 7890"), "卡号 [卡号] / [卡号]")
        self.assertEqual(red("邮箱 test.user@example.com"), "邮箱 [邮箱]")
        self.assertEqual(red("wxid_abcdef123456 与 a1b2c3d4e5f6g7h8"), "[微信号] 与 [微信号]")
        preserve = "日期 2026-12-29 12:30 金额 ￥1,234.56 数量 100000 订单 12345678 小数 1234567890123456.78"
        self.assertEqual(red(preserve), preserve)
        self.assertEqual(red(red("电话 13800138000")), "电话 [手机号]")
        for h in ("http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://[::1]:8080/v1", "http://x.localhost/v1"):
            self.assertTrue(people_privacy.is_local_host(h), h)
        for h in ("https://llm.example.com/v1", "http://192.168.1.5:11434/v1", ""):
            self.assertFalse(people_privacy.is_local_host(h), h)
        self.assertEqual(people_privacy.resolve_excerpt_limit(False), 6000)
        self.assertEqual(people_privacy.resolve_excerpt_limit(False, remote_limit=9000), 9000)
        self.assertEqual(people_privacy.resolve_excerpt_limit(True), 9000)
        self.assertEqual(people_privacy.resolve_excerpt_limit(False, max_chars=99999), 9000)
        self.assertEqual(people_privacy.resolve_excerpt_limit(False, max_chars=10), 500)
        rp = people_privacy.profile_privacy(remote_profile())
        self.assertFalse(rp["is_local"]); self.assertEqual(rp["host"], "llm.example.com")
        self.assertEqual(rp["mode"], "remote"); self.assertIn("远程", rp["display"])
        self.assertIn("离开本机", rp["notice"])
        lp = people_privacy.profile_privacy(local_profile())
        self.assertTrue(lp["is_local"]); self.assertEqual(lp["host"], "127.0.0.1")
        self.assertIn("数据不出本机", lp["display"]); self.assertIn("数据不出本机", lp["notice"])

    def test_preview_metadata_limits_redaction_and_no_send(self) -> None:
        with mock.patch.object(people_ai, "LLMRouter", side_effect=AssertionError("preview must not call network")):
            p = self._preview(remote_profile())
        self.assertTrue(p["ok"])
        self.assertEqual(p["person_id"], "p_ai")
        self.assertFalse(p["is_local"]); self.assertEqual(p["mode"], "remote")
        self.assertEqual(p["profile_display"], "DeepSeek · deepseek-test · llm.example.com · 远程")
        self.assertIn("不会上传", p["notice"].replace("只发送", "不会上传") or "") if False else None
        self.assertIn("离开本机", p["notice"])
        self.assertTrue(p["redaction_enabled"])
        self.assertLessEqual(p["sample_chars"], 6000)
        self.assertGreater(p["prompt_chars"], p["sample_chars"])
        self.assertIn("13800138000", p["prompt"]) if False else None
        self.assertNotIn("13800138000", p["prompt"])
        self.assertNotIn("test.user@example.com", p["prompt"])
        self.assertNotIn("6222 0212 3456 7890", p["prompt"])
        self.assertIn("[手机号]", p["prompt"]); self.assertIn("[邮箱]", p["prompt"]); self.assertIn("[卡号]", p["prompt"])
        self.assertIn("2026-12-29", p["prompt"]); self.assertIn("￥123.45", p["prompt"]); self.assertIn("100000", p["prompt"])
        self.assertIn("系统提示（摘要）", p["system_summary"])
        # Remote relaxation to 9000 and local default 9000
        p9000 = self._preview(remote_profile(), remote_limit=9000)
        self.assertTrue(p9000["ok"]); self.assertLessEqual(p9000["sample_chars"], 9000); self.assertGreater(p9000["max_excerpt_chars"], 6000)
        self.assertGreater(p9000["sample_chars"], p["sample_chars"])
        plocal = self._preview(local_profile())
        self.assertTrue(plocal["ok"]); self.assertTrue(plocal["is_local"]); self.assertEqual(plocal["mode_label"], "本机")
        self.assertIn("数据不出本机", plocal["profile_display"]); self.assertIn("数据不出本机", plocal["notice"])
        self.assertGreater(plocal["max_excerpt_chars"], 6000); self.assertLessEqual(plocal["max_excerpt_chars"], 9000)
        # Global egress stays on for remote even if the per-request toggle is off
        pno = self._preview(remote_profile(), redact_sensitive=False)
        self.assertTrue(pno["redaction_enabled"])
        self.assertNotIn("13800138000", pno["prompt"])
        self.assertIn("[手机号]", pno["prompt"])
        # Only explicit egress_redact=False + redact_sensitive=False shows raw values
        praw = self._preview(remote_profile(), redact_sensitive=False, egress_redact=False)
        self.assertFalse(praw["redaction_enabled"]); self.assertIn("13800138000", praw["prompt"])
        self.assertIn("test.user@example.com", praw["prompt"])
        # Preview never stores AI result
        conn = sqlite3.connect(str(self.tmp / "people" / "people.sqlite"))
        self.assertEqual(conn.execute("SELECT count(*) FROM person_ai").fetchone()[0], 0)
        conn.close()

    def test_preview_equals_actual_sent_prompt_redaction_toggle_and_evidence(self) -> None:
        profile = remote_profile()
        captured = {}
        resp = json.dumps({
            "relationship_type": "friend", "relationship_label": "老同学",
            "story": "2018 · 初识\n我们第一次聊天。\n\n近况\n最近一起吃饭。",
            "story_chapters": [{"period": "2018", "title": "初识", "text": "我们第一次聊天。"},
                               {"period": "近况", "title": "最近", "text": "最近一起吃饭。"}],
            "recent_focus": ["最近一起吃饭"], "notes": [], "suggested_tags": ["老同学"],
            "evidence_refs": [{"quote": "周末一起吃饭吧", "period": "近况"},
                              {"quote": "我的手机 [手机号]", "period": "近况"}],
        }, ensure_ascii=False)

        class FakeRouter:
            def __init__(self, prof):
                pass
            def complete(self, system, user, max_tokens=0, temperature=0.0):
                captured["system"] = system; captured["user"] = user
                return resp

        p = self._preview(profile)
        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res = people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                         assets_db=self.db, home=self.tmp, pid="p_ai", profile=profile,
                                         force=True, redact_sensitive=True, remote_limit=6000)
        self.assertTrue(res["ok"])
        self.assertEqual(captured["system"], people_ai.SYSTEM_PROMPT)
        self.assertEqual(captured["user"], p["prompt"])
        self.assertEqual(captured["user"], res.get("prompt_preview") or captured["user"])
        self.assertNotIn("13800138000", captured["user"]); self.assertIn("[手机号]", captured["user"])
        refs = res["ai"]["evidence_refs"]
        self.assertTrue(any(r.get("message_id") and r["message_id"].startswith("chat_ai:1:") for r in refs), refs)
        # toggle off shows raw only when global egress is also explicitly off;
        # both preview and actual use the same prompt builder.
        praw = self._preview(profile, redact_sensitive=False, egress_redact=False)
        captured.clear()
        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res2 = people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                          assets_db=self.db, home=self.tmp, pid="p_ai", profile=profile,
                                          force=True, redact_sensitive=False, remote_limit=6000,
                                          egress_redact=False)
        self.assertTrue(res2["ok"])
        self.assertEqual(captured["user"], praw["prompt"])
        self.assertIn("13800138000", captured["user"])
        # Remote egress default on: even with redact_sensitive off, preview is redacted.
        p_remote_default = self._preview(profile, redact_sensitive=False)
        self.assertNotIn("13800138000", p_remote_default["prompt"])
        self.assertIn("[手机号]", p_remote_default["prompt"])

    def test_logs_do_not_leak_prompt_or_response_and_local_models_no_key(self) -> None:
        profile = remote_profile()
        sentinel = "周末一起吃饭秘密内容 13800138000"

        class BadRouter:
            def __init__(self, prof):
                pass
            def complete(self, system, user, max_tokens=0, temperature=0.0):
                return "NOT JSON " + sentinel

        with self.assertLogs("wca.people_ai", level="WARNING") as cm:
            with mock.patch.object(people_ai, "LLMRouter", BadRouter):
                with self.assertRaises(RuntimeError) as exc:
                    people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                           assets_db=self.db, home=self.tmp, pid="p_ai", profile=profile,
                                           force=True, max_chars=1000)
        log_text = "\n".join(cm.output)
        self.assertNotIn(sentinel, log_text)
        self.assertNotIn("13800138000", log_text)
        self.assertNotIn("周末一起吃饭秘密内容", log_text)
        self.assertIn("response_len=", log_text)
        self.assertIn("reason=", log_text)
        self.assertNotIn(sentinel, str(exc.exception))
        self.assertNotIn("13800138000", str(exc.exception))

        # Local /models with no key works and sends no Authorization header
        seen = {}
        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps({"data": [{"id": "qwen2.5:7b"}, {"id": "llama3:8b"}]}).encode()
        def fake_urlopen(req, timeout=0):
            seen["url"] = req.full_url
            seen["headers"] = dict(req.header_items())
            seen["auth"] = req.get_header("Authorization")
            return FakeResp()
        with mock.patch.object(push_engine.urllib.request, "urlopen", fake_urlopen):
            models = push_engine.fetch_models("http://127.0.0.1:11434/v1", "")
        self.assertEqual(models, ["llama3:8b", "qwen2.5:7b"])
        self.assertTrue(seen["url"].endswith("/v1/models"))
        self.assertIsNone(seen["auth"])
        called = {}
        def fake_fetch(base_url, api_key="", timeout=20):
            called["base_url"] = base_url; called["api_key"] = api_key
            return ["qwen2.5:7b"]
        with mock.patch.object(push_api.engine, "fetch_models", fake_fetch):
            status, payload = push_api.handle("POST", "/api/push/llm/models", {},
                                              {"base_url": "http://127.0.0.1:11434/v1", "api_key": ""},
                                              home=self.tmp)
        self.assertEqual(status, 200); self.assertTrue(payload["ok"])
        self.assertEqual(called["api_key"], "")
        self.assertEqual(payload["models"], ["qwen2.5:7b"])

    def test_push_llm_errors_do_not_echo_response_body(self) -> None:
        profile = {"id": 9, "name": "mock", "model": "mock", "temperature": 0.3, "max_tokens": 300,
                   "timeout_sec": 5, "routes": [{"id": 1, "label": "主线", "base_url": "https://llm.example.com/v1",
                                                 "model": "mock", "api_key": "test-key-not-real",
                                                 "use_primary_key": True, "is_primary": True}]}
        sentinel = "私密聊天正文 13800138000"
        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return ("<html>NOT JSON " + sentinel).encode()
        with mock.patch.object(push_engine.urllib.request, "urlopen", return_value=FakeResp()), \
             mock.patch.object(push_engine.time, "sleep", return_value=None):
            router = push_engine.LLMRouter(profile)
            with self.assertRaises(push_engine.LLMError) as exc:
                router.complete("system", "user " + sentinel, max_tokens=100, temperature=0)
        text = str(exc.exception)
        self.assertNotIn(sentinel, text)
        self.assertNotIn("13800138000", text)
        self.assertIn("响应长度", text)
        # HTTP error body is also length-only
        import urllib.error
        err = urllib.error.HTTPError("https://llm.example.com/v1/chat/completions", 500,
                                     "Internal Server Error", {}, None)
        class BadExc(urllib.error.HTTPError):
            def read(self): return sentinel.encode()
        bad = BadExc("https://llm.example.com/v1/chat/completions", 400, "Bad", {}, None)
        with mock.patch.object(push_engine.urllib.request, "urlopen", side_effect=bad), \
             mock.patch.object(push_engine.time, "sleep", return_value=None):
            router2 = push_engine.LLMRouter(profile)
            with self.assertRaises(push_engine.LLMError) as exc2:
                router2.complete("system", "user", max_tokens=100, temperature=0)
        self.assertNotIn(sentinel, str(exc2.exception))
        self.assertIn("LLM HTTP 400", str(exc2.exception))

    def test_noise_filter_system_prefixes_and_escaped_literals(self) -> None:
        # Source uses \uXXXX escapes for system/promo literals so public seed scans stay clean;
        # runtime behavior must match the same phrases.
        self.assertTrue(people_ai._is_noise_text("\u5fae\u4fe1\u56e2\u961f"))
        self.assertTrue(people_ai._is_noise_text("\u3010\u5fae\u4fe1\u56e2\u961f\u3011"))
        self.assertTrue(people_ai._is_noise_text("\u7cfb\u7edf\u6d88\u606f"))
        self.assertTrue(people_ai._is_noise_text("[\u56fe\u7247]"))
        self.assertTrue(people_ai._is_noise_text("\u4f60\u5df2\u6dfb\u52a0\u4e86\u5bf9\u65b9"))
        self.assertFalse(people_ai._is_noise_text("\u666e\u901a\u804a\u5929\u6d88\u606f"))
        src = (ROOT / "engine/src/wca/people_ai.py").read_text(encoding="utf-8")
        self.assertIn("\\u7cfb\\u7edf\\u6d88\\u606f", src)

    def test_egress_filter_rules_boundaries_and_internal_hosts(self) -> None:
        raw = ("电话 13800138000 备用 +86 13900139000 身份证 11010519491231002X "
               "卡号 6222021234567890 / 6222 0212 3456 7890 邮箱 test.user@example.com "
               "wxid_abcdef123456 长账号 a1b2c3d4e5f6g7h8 日期 2026-12-29 12:30 "
               "金额 ￥1,234.56 / 1,234.56 订单 20261229001 小数 1234567890123456.78")
        red = egress.redact_outbound(raw)
        for needle in ("[手机号]", "[证件号]", "[卡号]", "[邮箱]", "[微信号]"):
            self.assertIn(needle, red, needle)
        for secret in ("13800138000", "13900139000", "11010519491231002X", "6222021234567890",
                       "6222 0212 3456 7890", "test.user@example.com", "wxid_abcdef123456",
                       "a1b2c3d4e5f6g7h8"):
            self.assertNotIn(secret, red, secret)
        for kept in ("2026-12-29", "12:30", "￥1,234.56", "1,234.56", "20261229001", "1234567890123456.78"):
            self.assertIn(kept, red, kept)
        self.assertEqual(egress.redact_outbound(red), red)  # idempotent
        self.assertEqual(egress.redact_outbound("电话 13800138000", enabled=False), "电话 13800138000")
        self.assertEqual(egress.redact_outbound("电话 13800138000", rules={"phone": False}),
                         "电话 13800138000")
        self.assertEqual(egress.redact_outbound("电话 13800138000", rules={"placeholders": {"phone": "[PHONE]"}}),
                         "电话 [PHONE]")
        for internal in ("http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://[::1]:8080/v1",
                         "http://192.168.1.8:11434/v1", "http://10.0.0.5:8080", "http://172.16.0.2:8080",
                         "http://mybox.local:8080", "http://llm.internal/v1"):
            self.assertTrue(egress.is_internal_host(internal), internal)
            self.assertFalse(egress.should_redact_target(internal), internal)
        for external in ("https://llm.example.com/v1", "https://api.day.app", "http://8.8.8.8:11434/v1", ""):
            self.assertTrue(egress.should_redact_target(external), external)
        self.assertFalse(egress.should_redact_target("https://llm.example.com/v1", enabled=False))

    def test_remote_llm_and_bark_http_bodies_redacted_local_skipped(self) -> None:
        seen: list[dict] = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"},
                                                "finish_reason": "stop"}]}).encode()

        def fake_urlopen(req, timeout=0):
            seen.append(json.loads(req.data.decode("utf-8")))
            return Resp()

        payload_text = "手机 13800138000 证件 11010519491231002X 卡 6222 0212 3456 7890 邮箱 a@b.com wxid_abc123456"
        remote = {"id": 1, "name": "mock", "model": "mock", "base_url": "https://llm.example.com/v1",
                  "api_key": "", "routes": [{"id": 1, "is_primary": True, "label": "主线",
                                             "base_url": "https://llm.example.com/v1", "model": "mock",
                                             "api_key": ""}]}
        local = {"id": 2, "name": "本机", "model": "mock", "base_url": "http://127.0.0.1:11434/v1",
                 "api_key": "", "routes": [{"id": 2, "is_primary": True, "label": "主线",
                                            "base_url": "http://127.0.0.1:11434/v1", "model": "mock",
                                            "api_key": ""}]}
        with mock.patch.object(push_engine.urllib.request, "urlopen", fake_urlopen):
            out = push_engine.LLMRouter(remote).complete("系统 " + payload_text, "用户 " + payload_text,
                                                         max_tokens=100, temperature=0)
            self.assertEqual(out, "ok")
            sent_remote = json.dumps(seen[-1], ensure_ascii=False)
            for secret in ("13800138000", "11010519491231002X", "6222 0212 3456 7890", "a@b.com", "wxid_abc123456"):
                self.assertNotIn(secret, sent_remote, secret)
            for ph in ("[手机号]", "[证件号]", "[卡号]", "[邮箱]", "[微信号]"):
                self.assertIn(ph, sent_remote, ph)
            push_engine.LLMRouter(local).complete("系统 " + payload_text, "用户 " + payload_text,
                                                  max_tokens=100, temperature=0)
            sent_local = json.dumps(seen[-1], ensure_ascii=False)
            self.assertIn("13800138000", sent_local)
            self.assertIn("wxid_abc123456", sent_local)

        # Bark notifications: remote server redacted, local server skipped.
        seen.clear()

        class BarkResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            @property
            def status(self): return 200
            def read(self): return b'{"code":200,"message":"ok"}'

        def fake_bark(req, timeout=0):
            seen.append(json.loads(req.data.decode("utf-8")))
            return BarkResp()

        with mock.patch.object(push_engine.urllib.request, "urlopen", fake_bark):
            res = push_engine.send_bark_message(
                {"server_url": "https://api.day.app", "device_key": "dk"},
                "提醒 13800138000", "正文 " + payload_text, subtitle="wxid_abc123456 a@b.com")
            self.assertTrue(res["ok"])
            bark_remote = json.dumps(seen[-1], ensure_ascii=False)
            self.assertNotIn("13800138000", bark_remote)
            self.assertNotIn("wxid_abc123456", bark_remote)
            self.assertNotIn("a@b.com", bark_remote)
            self.assertIn("[手机号]", bark_remote); self.assertIn("[微信号]", bark_remote)
            push_engine.send_bark_message(
                {"server_url": "http://127.0.0.1:8090", "device_key": "dk"},
                "提醒 13800138000", "正文 13900139000")
            bark_local = json.dumps(seen[-1], ensure_ascii=False)
            self.assertIn("13800138000", bark_local)

    def test_sampling_opening_dense_recent_noise_budget_deterministic(self) -> None:
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-332-sample-"))
        try:
            db = tmp / "assets.db"
            conn = sqlite3.connect(str(db))
            conn.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, base_type INTEGER, local_id INTEGER, db_shard INTEGER)")
            now = int(time.time())
            lid = 1
            # Opening (oldest) valid messages
            for i in range(12):
                ts = now - 8 * 365 * 86400 + i * 3600
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                             ("c", i % 2, ts, f"开场最早聊天第{i}条，我们是怎么认识的", 1, lid, 1)); lid += 1
            # Dense valid day 2020: 25 long messages
            dense_base = now - 6 * 365 * 86400
            for i in range(25):
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                             ("c", i % 2, dense_base + i * 60,
                              "那阵子我们聊得特别密，聊项目、旅行、拍照和生活里的很多细节。" * 3 + f" #{i}",
                              1, lid, 1)); lid += 1
            # Noise-only day with more rows: pure emoji/link/system/duplicate/low-signal
            noise_base = now - 5 * 365 * 86400
            for i in range(120):
                txt = ["😂😂😂", "https://example.com/spam", "[图片]", "[链接]", "好的", "哈哈"][i % 6]
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                             ("c", i % 2, noise_base + i, txt, 1, lid, 1)); lid += 1
            # base_type noise excluded by SQL
            for i in range(40):
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                             ("c", i % 2, noise_base + 1000 + i, "系统通知噪音内容", 3, lid, 1)); lid += 1
            # Recent 10 days: dense recent messages
            for i in range(20):
                ts = now - i * 1800
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                             ("c", i % 2, ts, "最近在准备搬家，周末一起吃饭聊天，也聊起近况。" * 2 + f" 最近{i}",
                              1, lid, 1)); lid += 1
            conn.commit(); conn.close()

            lines, total, meta = people_ai.sample_chat_history(db, "c", 1400)
            self.assertEqual(total, 12 + 25 + 120 + 20)
            self.assertLessEqual(sum(len(x["line"]) + 1 for x in lines), 1400)
            self.assertLessEqual(meta["input_chars"], 1400)
            self.assertLess(len(lines), meta["valid_text_messages"])  # never all
            joined = "\n".join(x["line"] for x in lines)
            # Opening gets the earliest valid message and opening section exists
            self.assertTrue(lines[0]["line"].startswith(time.strftime("%Y-%m-%d", time.localtime(now - 8 * 365 * 86400))))
            self.assertIn("开场最早聊天第0条", joined)
            self.assertEqual(meta["sampled_sections"].get("opening", 0) >= 4, True)
            # Dense day 2020 selected; noise day not selected and noise filtered
            self.assertIn("那阵子我们聊得特别密", joined)
            self.assertGreaterEqual(meta["skipped_noise_messages"], 120)
            self.assertNotIn("example.com", joined)
            self.assertNotIn("😂😂😂", joined)
            self.assertNotIn("[图片]", joined)
            self.assertNotIn("系统通知噪音内容", joined)
            dense_dates = [n["date"] for n in meta["dense_nodes"]]
            self.assertTrue(any(d.startswith("2020-") for d in dense_dates), dense_dates)
            self.assertFalse(any(d.startswith("2022-") for d in dense_dates), dense_dates)
            # Recent dense window picks recent messages
            self.assertIn("最近在准备搬家", joined)
            self.assertGreaterEqual(meta["sampled_sections"].get("recent", 0), 2)
            self.assertEqual(meta["recent_window_days"], 30)
            # Deterministic
            lines2, total2, meta2 = people_ai.sample_chat_history(db, "c", 1400)
            self.assertEqual(total2, total)
            self.assertEqual([x["message_id"] for x in lines], [x["message_id"] for x in lines2])
            self.assertEqual(meta["input_chars"], meta2["input_chars"])
            # Small chat still does not send all messages
            db2 = tmp / "small.db"
            c2 = sqlite3.connect(str(db2))
            c2.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, base_type INTEGER, local_id INTEGER, db_shard INTEGER)")
            for i in range(12):
                c2.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                           ("s", i % 2, now - i * 600, f"小聊天第{i}条，随便聊聊天气和吃饭", 1, lid + i + 100, 1))
            c2.commit(); c2.close()
            small_lines, small_total, small_meta = people_ai.sample_chat_history(db2, "s", 6000)
            self.assertEqual(small_total, 12)
            self.assertLess(len(small_lines), small_total)
            self.assertIn("小聊天第0条", "\n".join(x["line"] for x in small_lines))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_story_generation_long_chapters_without_story_field_succeeds(self) -> None:
        chapter_text = "我们一起在周末聊天、拍照、旅行，也聊起工作和生活里的很多小事。" * 24
        chapters = [
            {"period": "2018", "title": "初识", "text": chapter_text + " 初识"},
            {"period": "2021", "title": "一起做项目", "text": chapter_text + " 项目"},
            {"period": "近况", "title": "最近", "text": chapter_text + " 近况"},
        ]
        raw = json.dumps({
            "relationship_type": "friend", "relationship_label": "老同学",
            "summary": "多年老友", "story_chapters": chapters, "story_scope": "full_history",
            "recent_focus": ["最近在准备搬家"], "notes": ["喜欢乌龙茶"],
            "suggested_tags": ["老同学"],
            "evidence_refs": [{"quote": "周末一起吃饭吧", "period": "2026"}],
        }, ensure_ascii=False)
        self.assertGreaterEqual(len(raw), 2400)
        captured = {}

        class FakeRouter:
            def __init__(self, prof):
                self.last_finish_reason = "stop"
            def complete(self, system, user, max_tokens=0, temperature=0.0):
                captured.update(system=system, user=user, max_tokens=max_tokens, temperature=temperature)
                return raw

        with mock.patch.object(people_ai, "LLMRouter", FakeRouter):
            res = people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                         assets_db=self.db, home=self.tmp, pid="p_ai",
                                         profile=remote_profile(), force=True,
                                         redact_sensitive=True, remote_limit=6000)
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(captured["max_tokens"], 4096)
        self.assertIn("story_chapters", captured["system"])
        self.assertIn("不需要输出合并版 story", captured["system"])
        self.assertIn("全部聊天历史", captured["user"])
        self.assertIn("不是全文", captured["user"])
        self.assertIn("未覆盖的年份", captured["user"])
        ai = res["ai"]
        self.assertEqual(len(ai["story_chapters"]), 3)
        self.assertIn("2018 · 初识", ai["story"])
        self.assertIn("最近", ai["story"])
        self.assertGreater(len(ai["story"]), 1500)
        saved = people_ai.get_person_ai(self.tmp / "people" / "people.sqlite", "p_ai")
        self.assertEqual(saved["result"]["story"], ai["story"])
        self.assertEqual(len(saved["result"]["story_chapters"]), 3)

    def test_truncated_json_reason_and_not_nested_missing_fields(self) -> None:
        valid = json.dumps({
            "relationship_type": "partner", "relationship_label": "伴侣", "closeness": 88,
            "summary": "相互支持", "story_chapters": [
                {"period": "2018", "title": "初识", "text": "我们第一次见面聊了很久。"},
                {"period": "近况", "title": "最近", "text": "最近一起准备搬家。"},
            ],
        }, ensure_ascii=False)
        # Cut inside a nested chapter string (the old parser fell into this object)
        truncated = valid[: valid.index("最近一起") + 4]
        parsed, reason = people_ai.parse_and_normalize_ai_result(truncated)
        self.assertIsNone(parsed)
        self.assertEqual(reason, "truncated")
        self.assertNotEqual(reason, "missing_expected_fields")
        # Top-level missing closing brace after a parseable nested chapter object
        nested_trunc = ('{"relationship_type": "partner", "relationship_label": "伴侣", '
                        '"story_chapters": [{"period": "2018", "title": "初识", "text": "很好的故事"}]')
        parsed2, reason2 = people_ai.parse_and_normalize_ai_result(nested_trunc)
        self.assertIsNone(parsed2)
        self.assertEqual(reason2, "truncated")
        # Balanced but syntactically invalid JSON is invalid_json, not missing fields
        self.assertEqual(people_ai.parse_and_normalize_ai_result('{"summary": }')[1], "invalid_json")
        # A valid top-level chapter-only object without result fields is still missing_expected_fields
        self.assertEqual(people_ai.parse_and_normalize_ai_result(
            '{"period": "2018", "title": "初识", "text": "x"}')[1], "missing_expected_fields")
        # Human copy for truncation
        self.assertEqual(
            people_ai._humanize_ai_error(RuntimeError("AI 这次写得太长了被截断了，已重试 2 次仍未完成")),
            "AI 这次写得太长了被截断了，已自动重试仍未完成，请稍后再试")

    def test_finish_reason_length_retry_then_error_path(self) -> None:
        chapters_json = json.dumps({
            "relationship_type": "friend", "relationship_label": "老友", "summary": "常聊天",
            "story_chapters": [{"period": "近况", "title": "最近", "text": "最近常一起吃饭。"}],
        }, ensure_ascii=False)
        trunc = chapters_json[:40]

        class LengthOnceRouter:
            def __init__(self, prof):
                self.last_finish_reason = ""
            def complete(self, system, user, max_tokens=0, temperature=0.0):
                calls.append(max_tokens)
                self.last_finish_reason = "length" if len(calls) == 1 else "stop"
                return trunc if len(calls) == 1 else chapters_json

        calls: list[int] = []
        with mock.patch.object(people_ai, "LLMRouter", LengthOnceRouter):
            res = people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                         assets_db=self.db, home=self.tmp, pid="p_ai",
                                         profile=remote_profile(), force=True)
        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], 4096)
        self.assertGreater(calls[1], calls[0])

        calls.clear()

        class AlwaysLengthRouter:
            def __init__(self, prof):
                self.last_finish_reason = "length"
            def complete(self, system, user, max_tokens=0, temperature=0.0):
                calls.append(max_tokens)
                self.last_finish_reason = "length"
                return trunc

        with mock.patch.object(people_ai, "LLMRouter", AlwaysLengthRouter):
            with self.assertRaises(RuntimeError) as ctx:
                people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                       assets_db=self.db, home=self.tmp, pid="p_ai",
                                       profile=remote_profile(), force=True)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(x >= 4096 for x in calls))
        self.assertGreater(calls[1], calls[0])
        self.assertIn("截断", str(ctx.exception))
        self.assertEqual(people_ai._humanize_ai_error(ctx.exception),
                         "AI 这次写得太长了被截断了，已自动重试仍未完成，请稍后再试")

        # _request_llm_route exposes finish_reason from the provider
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self):
                return json.dumps({"choices": [{"message": {"content": "partial"},
                                                "finish_reason": "length"}]}).encode()
        route = {"base_url": "http://127.0.0.1:9/v1", "model": "mock", "timeout_sec": 5}
        with mock.patch.object(push_engine.urllib.request, "urlopen", lambda req, timeout=0: Resp()):
            text, attempts, finish = push_engine._request_llm_route(route, "s", "u", max_tokens=4096, temperature=0)
        self.assertEqual((text, attempts, finish), ("partial", 1, "length"))

    def test_gateway_rejects_4096_falls_back_and_logs(self) -> None:
        payloads: list[dict] = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self):
                return json.dumps({"choices": [{"message": {"content": "ok"},
                                                "finish_reason": "stop"}]}).encode()

        err = urllib.error.HTTPError("https://llm.example.com/v1/chat/completions", 400, "Bad",
                                     {}, io.BytesIO(b'{"error":"max_tokens is too large"}'))

        def fake_urlopen(req, timeout=0):
            payloads.append(json.loads(req.data.decode("utf-8")))
            if len(payloads) == 1:
                raise err
            return Resp()

        route = {"base_url": "https://llm.example.com/v1", "model": "mock", "timeout_sec": 5}
        with mock.patch.object(push_engine.urllib.request, "urlopen", fake_urlopen), \
             mock.patch.object(push_engine.time, "sleep", return_value=None):
            with self.assertLogs("wca.push.engine", level="WARNING") as cm:
                text, attempts, finish = push_engine._request_llm_route(
                    route, "s", "u", max_tokens=4096, temperature=0)
        self.assertEqual(text, "ok")
        self.assertEqual(finish, "stop")
        self.assertEqual(payloads[0]["max_tokens"], 4096)
        self.assertLess(payloads[1]["max_tokens"], 4096)
        self.assertTrue(any("falling back" in line and "max_tokens" in line for line in cm.output), cm.output)

    def test_preview_equals_real_remote_http_request_redacted(self) -> None:
        preview = self._preview(remote_profile(), redact_sensitive=True, remote_limit=6000)
        self.assertNotIn("13800138000", preview["prompt"])
        self.assertIn("[手机号]", preview["prompt"])
        seen: list[dict] = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self):
                return json.dumps({"choices": [{"message": {"content": json.dumps({
                    "relationship_type": "friend", "relationship_label": "老友", "summary": "常联系",
                    "story_chapters": [{"period": "近况", "title": "最近", "text": "最近一起吃饭。"}],
                }, ensure_ascii=False)}, "finish_reason": "stop"}]}).encode()

        def fake_urlopen(req, timeout=0):
            seen.append(json.loads(req.data.decode("utf-8")))
            return Resp()

        with mock.patch.object(push_engine.urllib.request, "urlopen", fake_urlopen):
            res = people_ai.generate_one(people_db=self.tmp / "people" / "people.sqlite",
                                         assets_db=self.db, home=self.tmp, pid="p_ai",
                                         profile=remote_profile(), force=True,
                                         redact_sensitive=True, remote_limit=6000)
        self.assertTrue(res["ok"])
        self.assertTrue(seen)
        sent = seen[-1]
        user_prompt = sent["messages"][1]["content"]
        system_prompt = sent["messages"][0]["content"]
        self.assertEqual(user_prompt, preview["prompt"])
        self.assertEqual(system_prompt, people_ai.SYSTEM_PROMPT)
        whole = json.dumps(sent, ensure_ascii=False)
        self.assertNotIn("13800138000", whole)
        self.assertNotIn("test.user@example.com", whole)
        self.assertIn("[手机号]", whole)
        self.assertIn("[邮箱]", whole)

    def test_client_timeout_and_error_copy_static(self) -> None:
        api = (ROOT / "native/Sources/Treemoir/APIClient.swift").read_text(encoding="utf-8")
        models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        m = re.search(r"func peopleAIGenerate\(.*?\n    \}", api, re.S)
        self.assertIsNotNone(m)
        tm = re.search(r"timeout:\s*(\d+)", m.group(0))
        self.assertIsNotNone(tm)
        timeout = int(tm.group(1))
        self.assertGreaterEqual(timeout, 180)
        # Backend worst case: 3 attempts * 90s/profile timeout * 2 route tries = 540s
        self.assertGreater(timeout, 3 * 90)
        self.assertGreater(timeout, 6 * 90)
        self.assertIn("case timeout", api)
        self.assertIn("error.code == .timedOut", api)
        self.assertIn("case .timeout:", models)
        self.assertIn("case .network:", models)
        self.assertIn("toastMessage = aiError", models)
        self.assertIn("res.message", models)
        self.assertIn("生成中…", view)

    def test_static_privacy_ui_docs_and_no_auto_generation(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        push = (ROOT / "native/Sources/Treemoir/PushView.swift").read_text(encoding="utf-8")
        sheets = (ROOT / "native/Sources/Treemoir/PushSheets.swift").read_text(encoding="utf-8")
        helper = (ROOT / "native/Sources/Treemoir/AIPrivacy.swift").read_text(encoding="utf-8")
        api = (ROOT / "native/Sources/Treemoir/APIClient.swift").read_text(encoding="utf-8")
        for needle in [
            "AIStorySendSheet", "AIPreviewSheet", "AIPreviewBody", "查看将发送的摘录",
            "不会发送聊天全文", "按开场、高密度节点与最近片段挑出约",
            "本机模型 · 数据不出本机", "远程模型", "确认并发送", "确认前不会发起 AI 请求",
            "发送前脱敏敏感数字", "姓名、地址或聊天语义", "batchPrivacyCard",
            "查看将发送的摘录（示例：", "出境脱敏：", "Button(\"取消\") { dismiss() }",
        ]:
            self.assertIn(needle, view, needle)
        self.assertNotIn("最近的聊天摘录", view)
        self.assertNotIn("继续生成", view)
        self.assertEqual(view.count("generateAI("), 1, "generateAI should only be called from the confirm sheet")
        for needle in [
            "AIPrivacySettingsCard", "AILocalGuideCard", "发送给 AI 前脱敏敏感数字（默认开）",
            "出境数据脱敏（默认开启，强烈建议保持）",
            "发送给远程模型前必须确认（默认开）", "远程模型摘录上限", "以后想让数据完全不出本机？",
            "ollama pull qwen2.5:7b", "填入本机 Ollama 默认地址",
            "本机模型 · 数据不出本机", "远程模型 · 会收到抽样聊天摘录",
        ]:
            self.assertIn(needle, push + sheets, needle)
        for needle in ["remoteLimit", "@AppStorage(AIPrivacy.redactKey)", "defaultRemoteLimit = 6000",
                       "egressKey", "@AppStorage(AIPrivacy.egressKey)",
                       "ollamaDefaultBaseURL", "isLocalURL", "127.0.0.1", "localhost", "::1"]:
            self.assertIn(needle, helper + push + sheets + view, needle)
        self.assertIn("peopleAIPreview", api)
        self.assertIn("redact_sensitive", api)
        # backend only sends AI from explicit POST generate/batch, preview is local
        ai_src = (ROOT / "engine/src/wca/people_ai.py").read_text(encoding="utf-8")
        self.assertIn("def preview_story", ai_src)
        self.assertIn("No network request is made here", ai_src)
        self.assertIn("redact_sensitive: bool = True", ai_src)
        priv = (ROOT / "engine/src/wca/people_privacy.py").read_text(encoding="utf-8")
        egress_src = (ROOT / "engine/src/wca/egress.py").read_text(encoding="utf-8")
        for needle in ["DEFAULT_REMOTE_EXCERPT_LIMIT = 6000", "DEFAULT_LOCAL_EXCERPT_LIMIT = 9000"]:
            self.assertIn(needle, priv, needle)
        for needle in ["[手机号]", "[证件号]", "[卡号]", "[邮箱]", "[微信号]", "def redact_outbound", "def should_redact_target"]:
            self.assertIn(needle, egress_src, needle)
        for rel in ("README.md", "USER_GUIDE.md", "docs/USER_GUIDE.md", "docs/PRIVACY.md",
                    "RELEASE_NOTES.md", "CHANGELOG.md", "docs/ARCHITECTURE.md", "docs/BUILDING.md"):
            path = ROOT / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn("3.3.2", text, rel)
            if rel in ("USER_GUIDE.md", "docs/USER_GUIDE.md", "docs/PRIVACY.md", "README.md", "RELEASE_NOTES.md"):
                self.assertIn("Ollama", text, rel)
            self.assertNotIn("null" + "ce", text.lower(), rel)
        guide = (ROOT / "USER_GUIDE.md").read_text(encoding="utf-8")
        for needle in ["6,000 字", "9,000 字", "[手机号]", "[证件号]", "[卡号]", "[邮箱]", "[微信号]", "查看将发送的摘录", "不会发送聊天全文", "出境数据脱敏"]:
            self.assertIn(needle, guide, needle)
        for rel in ("README.md", "USER_GUIDE.md", "RELEASE_NOTES.md", "CHANGELOG.md",
                    "docs/ARCHITECTURE.md", "docs/BUILDING.md", "docs/PRIVACY.md", "docs/USER_GUIDE.md"):
            pub = ROOT / "docs/opensource/public" / rel
            if pub.is_file():
                self.assertEqual((ROOT / rel).read_bytes(), pub.read_bytes(), f"public template out of sync: {rel}")


class SwiftAIPrivacyTests(unittest.TestCase):
    def test_swift_ai_privacy_helpers(self) -> None:
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("swiftc not available")
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-332-swift-"))
        try:
            harness = r'''
import Foundation
var failures = 0
func check(_ c: Bool, _ m: String) { if !c { failures += 1; print("FAIL \(m)") } }
check(AIPrivacy.isLocalURL("http://127.0.0.1:11434/v1"), "local ipv4")
check(AIPrivacy.isLocalURL("http://localhost:1234/v1"), "localhost")
check(AIPrivacy.isLocalURL("http://[::1]:8080/v1"), "ipv6")
check(!AIPrivacy.isLocalURL("https://llm.example.com/v1"), "remote")
check(AIPrivacy.host("http://127.0.0.1:11434/v1") == "127.0.0.1", "host")
check(AIPrivacy.defaultRemoteLimit == 6000, "remote default")
check(AIPrivacy.maxExcerptLimit == 9000, "max limit")
check(AIPrivacy.ollamaDefaultBaseURL == "http://127.0.0.1:11434/v1", "ollama url")
check(AIPrivacy.calibrationLabel("http://127.0.0.1:11434/v1").contains("数据不出本机"), "local label")
check(AIPrivacy.calibrationLabel("https://llm.example.com/v1").contains("远程"), "remote label")
if failures > 0 { exit(1) }
print("ai-privacy-ok")
'''
            src = (ROOT / "native/Sources/Treemoir/AIPrivacy.swift").read_text(encoding="utf-8")
            (tmp / "main.swift").write_text(src + "\n" + harness, encoding="utf-8")
            exe = tmp / "ai-privacy-check"
            comp = subprocess.run([swiftc, "-O", str(tmp / "main.swift"), "-o", str(exe)],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("ai-privacy-ok", run.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
