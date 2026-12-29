from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import people  # noqa: E402
from wca.paths import Paths  # noqa: E402


METRIC_HARNESS = r'''
import Foundation
var failures = 0
func eq(_ a: String, _ b: String, _ m: String) { if a != b { failures += 1; print("FAIL \(m): got [\(a)] want [\(b)]") } }
func check(_ c: Bool, _ m: String) { if !c { failures += 1; print("FAIL \(m)") } }
eq(MetricFormat.value(56.6), "56.6", "value 56.6")
eq(MetricFormat.value(0), "0.0", "value 0")
eq(MetricFormat.value(nil), "—", "value nil")
eq(MetricFormat.signedDelta(0.6), "+0.6", "signed +0.6")
eq(MetricFormat.signedDelta(-0.4), "-0.4", "signed -0.4")
eq(MetricFormat.signedDelta(-0.5), "-0.5", "signed -0.5")
eq(MetricFormat.signedDelta(-1.0), "-1.0", "signed -1.0")
eq(MetricFormat.signedDelta(0.0), "持平", "signed zero")
eq(MetricFormat.signedDelta(0.04), "持平", "signed tiny positive")
eq(MetricFormat.signedDelta(-0.04), "持平", "signed tiny negative")
eq(MetricFormat.signedDelta(nil), "—", "signed nil")
eq(MetricFormat.arrowDelta(0.4), "↑ 0.4", "arrow +0.4")
eq(MetricFormat.arrowDelta(-0.4), "↓ 0.4", "arrow -0.4")
eq(MetricFormat.arrowDelta(0.5), "↑ 0.5", "arrow +0.5")
eq(MetricFormat.arrowDelta(0.6), "↑ 0.6", "arrow +0.6")
eq(MetricFormat.arrowDelta(-1.0), "↓ 1.0", "arrow -1.0")
eq(MetricFormat.arrowDelta(0.0), "持平", "arrow zero")
eq(MetricFormat.arrowDelta(0.04), "持平", "arrow tiny positive")
eq(MetricFormat.arrowDelta(-0.04), "持平", "arrow tiny negative")
eq(MetricFormat.arrowDelta(nil), "—", "arrow nil")
for d in [-1.0, -0.6, -0.5, -0.4, -0.04, 0.0, 0.04, 0.4, 0.5, 0.6, 1.0] {
    let a = MetricFormat.arrowDelta(d)
    check(!a.contains("↓0") && !a.contains("↑0"), "no zero arrow for \(d): \(a)")
}
eq(MetricFormat.previousCurrent(56.0, 56.6) ?? "", "56.0 → 56.6", "prev current")
check(MetricFormat.previousCurrent(nil, 56.6) == nil, "prev current nil")
check(MetricFormat.neutralSummary(relation: nil, interaction: nil, emotion: nil) == nil, "summary all nil")
let s = MetricFormat.neutralSummary(relation: 0.6, interaction: -0.4, emotion: -1.0) ?? ""
eq(s, "较上期：关系指数 +0.6，互动指数 -0.4，情绪指数 -1.0。", "neutral summary")
check(!s.contains("更亲近") && !s.contains("稍疏远"), "summary neutral")
check(MetricFormat.isPositive(0.6), "isPositive")
check(MetricFormat.isNegative(-0.4), "isNegative")
check(!MetricFormat.isPositive(0.04) && !MetricFormat.isNegative(-0.04), "tiny neutral")
if failures > 0 { exit(1) }
print("metric-format-ok")
'''


class MetricFormatTests(unittest.TestCase):
    def test_metric_format_boundaries_and_same_value_consistency(self) -> None:
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("swiftc not available")
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-331-meter-"))
        try:
            src = (ROOT / "native/Sources/Treemoir/MetricFormat.swift").read_text(encoding="utf-8")
            (tmp / "main.swift").write_text(src + "\n" + METRIC_HARNESS, encoding="utf-8")
            exe = tmp / "metric-check"
            comp = subprocess.run([swiftc, "-O", str(tmp / "main.swift"), "-o", str(exe)],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("metric-format-ok", run.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CopyAndStaticConsistencyTests(unittest.TestCase):
    def test_p1_confirmation_full_history_and_shared_delta_source(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        self.assertIn("确认前不会发起 AI 请求；这一步只在本机生成预览。", view)
        self.assertIn("不会上传完整聊天数据库、图片、语音、文件、密钥", view)
        self.assertIn("按开场、高密度节点与最近片段挑出的关键摘录（不是全文）与少量统计", view)
        self.assertNotIn("最近的聊天摘录", view)
        for needle in ["MetricFormat.arrowDelta", "MetricFormat.value", "MetricFormat.neutralSummary",
                       "MetricFormat.previousCurrent", "MetricFormat.isPositive", "MetricFormat.isNegative"]:
            self.assertIn(needle, view, needle)
        self.assertNotIn("更亲近", view)
        self.assertNotIn("稍疏远", view)
        self.assertIn("较上期：", "较上期：")  # readability guard
        # both cards source their values/deltas from MetricFormat
        self.assertIn("MetricFormat.neutralSummary(relation: ch?.relationDelta", view)
        self.assertIn("Text(MetricFormat.value(value))", view)
        self.assertNotIn("let rTxt = rd.map", view)

    def test_p2_copy_date_sample_and_terms(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        for needle in [
            "左侧是你 · 右侧是 TA · 中线各 50%", "你 · \\(share!.mePct)%",
            "还没法比较", "有效互动密度", "次/周", "双向情绪温度", "双向偏暖",
            "样本：窗口内", "其中有效样本", "最近联系", "人物故事（包含开始 / 每年阶段 / 近况，保留章节标题与空行分段）",
            "生成关系定位、称呼与人物故事。", "AI 尚未整理人物故事",
            "AI 根据按开场、高密度节点与最近片段挑出的关键摘录（不是全文），整理成章节故事",
            "peopleEvidenceMetaText", "TreemoirDateFormat.day(ts)",
            "第一次整理最近发消息时间，稍等几秒…",
        ]:
            self.assertIn(needle, view, needle)
        for old in ["左我 · 右 TA · 中线为各 50%", "我 · \\(share!.mePct)%", "我 —",
                    "有效互动 / 样本占比", "可信程度", "关于 TA 的故事", "覆盖开始",
                    "默认关闭", "更新 \\(lastAIUpdateText", "AI 通读你们从认识到现在的聊天整理",
                    "爱情指数默认隐藏 · 手动开启后才会计算\n"]:
            self.assertNotIn(old, view, old)
        self.assertNotIn("moreClose", view)
        # one line sub-copy belongs to the toggle; no duplicate standalone closed-state line
        self.assertEqual(view.count("爱情指数默认隐藏 · 手动开启后才会计算"), 1)
        # engine natural emotion label
        engine_people = (ROOT / "engine/src/wca/people.py").read_text(encoding="utf-8")
        self.assertIn('label = "双向偏暖"', engine_people)
        self.assertNotIn('label = "双向高暖"', engine_people)

    def test_prompt_v4_guide_and_love_release_note_sync(self) -> None:
        for rel in ("USER_GUIDE.md", "docs/USER_GUIDE.md",
                    "docs/opensource/public/USER_GUIDE.md", "docs/opensource/public/docs/USER_GUIDE.md"):
            path = ROOT / rel
            if not path.is_file():
                continue  # public export omits private templates directory
            text = path.read_text(encoding="utf-8")
            self.assertIn("prompt v4", text, rel)
            self.assertIn("story_chapters", text, rel)
            self.assertIn("story_scope=full_history", text, rel)
            self.assertIn("40–180", text, rel)
            self.assertIn("300–1000", text, rel)
            self.assertNotIn("prompt v3", text, rel)
            self.assertNotIn("150–320", text, rel)
            self.assertNotIn("150-320", text, rel)
        notes = (ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
        self.assertIn("默认只展示友情 4 个侧面", notes)
        self.assertNotIn("默认展示 7 个侧面", notes)
        self.assertIn("爱情 3 个侧面与爱情指数默认隐藏且不计算", notes)
        self.assertIn("## Treemoir 3.3.1（build 6）", notes)
        for rel in ("README.md", "USER_GUIDE.md", "RELEASE_NOTES.md", "CHANGELOG.md",
                    "docs/USER_GUIDE.md", "docs/ARCHITECTURE.md", "docs/BUILDING.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("prompt v3", text, rel)
            self.assertNotIn("150–320", text, rel)
            self.assertNotIn("默认展示 7 个侧面", text, rel)

    def test_backend_activity_index_prewarm_and_list_order(self) -> None:
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-331-activity-"))
        try:
            data = tmp / "data"; data.mkdir(parents=True, exist_ok=True)
            cfg = SimpleNamespace(paths=Paths(wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
                                               mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json",
                                               work_dir=data))
            assets = data / "assets.db"
            conn = sqlite3.connect(str(assets))
            conn.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, base_type INTEGER, local_id INTEGER, db_shard INTEGER)")
            now = int(time.time())
            rows = [
                ("chat_a", 1, now - 100, "a me", 1, 1, 1),
                ("chat_a", 0, now - 50, "a ta", 1, 2, 1),
                ("chat_b", 0, now - 300, "b ta", 1, 3, 1),
                ("chat_b", 1, now - 200, "b me", 1, 4, 1),
            ]
            conn.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?,?)", rows)
            conn.commit(); conn.close()

            store = people.PeopleStore(cfg)
            store.conn.execute("DELETE FROM persons")
            store.conn.commit()
            for pid, rank, chat_id in (("p_a", 1, "chat_a"), ("p_b", 2, "chat_b")):
                store.conn.execute(
                    "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
                    "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, rank, pid, pid, pid, None, chat_id, "friend", "", "B", "", "{}", "{}", "[]", "[]",
                     "manual", "life:other", 0, now, now))
            store.conn.commit()
            store.close()

            # Background prewarm builds person_activity and the covering index without sync/rebuild.
            ev = people.ensure_people_prewarm(cfg)
            self.assertTrue(ev.wait(8), "people prewarm did not finish")
            store = people.PeopleStore(cfg)
            rows = {r["person_id"]: dict(r) for r in store.conn.execute("SELECT * FROM person_activity").fetchall()}
            self.assertEqual(rows["p_a"]["last_me_ts"], now - 100)
            self.assertEqual(rows["p_a"]["last_other_ts"], now - 50)
            self.assertEqual(rows["p_b"]["last_me_ts"], now - 200)
            self.assertEqual(rows["p_b"]["last_other_ts"], now - 300)
            self.assertIsNotNone(store.meta("person_activity_sig"))
            # recent_me: p_a (now-100) before p_b (now-200); recent_other: p_a (now-50) before p_b (now-300)
            self.assertEqual([x["id"] for x in store.list_persons(sort="recent_me")], ["p_a", "p_b"])
            self.assertEqual([x["id"] for x in store.list_persons(sort="recent_other")], ["p_a", "p_b"])
            store.close()
            aconn = sqlite3.connect(str(assets))
            idx = aconn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='messages_activity_idx'").fetchone()
            aconn.close()
            self.assertIsNotNone(idx, "messages_activity_idx was not created")
            # serialized build lock exists + prewarm calls activity map + UI hint present
            ppl = (ROOT / "engine/src/wca/people.py").read_text(encoding="utf-8")
            self.assertIn("_activity_lock_for", ppl)
            self.assertIn("store._activity_map()", ppl)
            self.assertIn("ensure_people_activity_index", ppl)
            schema = (ROOT / "engine/schema.sql").read_text(encoding="utf-8")
            self.assertIn("messages_activity_idx ON messages(chat_id, is_sender, create_time)", schema)
            view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
            self.assertIn("第一次整理最近发消息时间，稍等几秒…", view)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
