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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import people, people_ai  # noqa: E402


BALANCE_HARNESS = r'''
import Foundation
var failures = 0
func eq(_ a: String, _ b: String, _ m: String) { if a != b { failures += 1; print("FAIL \(m): got [\(a)] want [\(b)]") } }
func check(_ c: Bool, _ m: String) { if !c { failures += 1; print("FAIL \(m)") } }
let s50 = BalanceShare.shares(me: 50, ta: 50)
eq("\(s50?.mePct ?? -1)/\(s50?.taPct ?? -1)/\(s50?.balanced ?? false)", "50/50/true", "50-50")
let s52 = BalanceShare.shares(me: 52, ta: 48)
eq("\(s52?.mePct ?? -1)/\(s52?.taPct ?? -1)/\(s52?.balanced ?? false)", "52/48/false", "52-48")
let s51 = BalanceShare.shares(me: 51, ta: 49)
eq("\(s51?.mePct ?? -1)/\(s51?.taPct ?? -1)/\(s51?.balanced ?? false)", "51/49/true", "51-49 threshold")
let s0 = BalanceShare.shares(me: 0, ta: 10)
eq("\(s0?.mePct ?? -1)/\(s0?.taPct ?? -1)", "0/100", "left zero")
let s1 = BalanceShare.shares(me: 10, ta: 0)
eq("\(s1?.mePct ?? -1)/\(s1?.taPct ?? -1)", "100/0", "right zero")
check(BalanceShare.shares(me: 0, ta: 0) == nil, "all zero nil")
check(BalanceShare.shares(me: -3, ta: 0) == nil, "negative nil")
let s12 = BalanceShare.shares(me: 1, ta: 2)!
check(s12.mePct + s12.taPct == 100, "rounding sum 100")
let s7 = BalanceShare.shares(me: 7, ta: 7)!
eq("\(s7.mePct)/\(s7.taPct)", "50/50", "7-7")
eq(BalanceShare.note(mePct: 50, taPct: 50), "大致均衡", "note balanced")
eq(BalanceShare.note(mePct: 54, taPct: 46), "你这边多 8%", "note me")
eq(BalanceShare.note(mePct: 46, taPct: 54), "TA 那边多 8%", "note ta")
if failures > 0 { exit(1) }
print("balance-ok")
'''


class BalanceShareTests(unittest.TestCase):
    def test_share_rounding_boundaries_and_notes(self) -> None:
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("swiftc not available")
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-320-bal-"))
        try:
            src = (ROOT / "native/Sources/Treemoir/BalanceFormat.swift").read_text(encoding="utf-8")
            (tmp / "main.swift").write_text(src + "\n" + BALANCE_HARNESS, encoding="utf-8")
            exe = tmp / "bal-check"
            comp = subprocess.run([swiftc, "-O", str(tmp / "main.swift"), "-o", str(exe)],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("balance-ok", run.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def make_fixture(tmp: Path):
    from types import SimpleNamespace
    from wca.paths import Paths
    data = tmp / "data"; data.mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(paths=Paths(wechat_root=tmp / "fake-wechat", plain_db=tmp / "fake-plain",
                                      mcp_index=tmp / "mcp.sqlite", mcp_keys=tmp / "mcp.json", work_dir=data))
    now = int(time.time())
    # p_a: 40 messages in last 20 days, self last 10d ago, other last 1d ago.
    # p_b: 60 messages 60 days ago, self/other both 60d ago.
    rows: list[tuple[str, int, int, str, int, int]] = []
    lid = 0
    for i in range(20):
        lid += 1
        rows.append(("chat_a", 1, now - (10 + i) * 86400, "p_a 我发的合成消息", 1, lid))
    for i in range(20):
        lid += 1
        rows.append(("chat_a", 0, now - (1 + i) * 86400, "p_a TA 发的合成消息", 1, lid))
    for i in range(30):
        lid += 1
        rows.append(("chat_b", 1, now - 60 * 86400 + i * 3600, "p_b 我发的旧消息", 1, lid))
    for i in range(30):
        lid += 1
        rows.append(("chat_b", 0, now - 59 * 86400 + i * 3600, "p_b TA 发的旧消息", 1, lid))
    db = data / "assets.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE messages (chat_id TEXT, is_sender INTEGER, create_time INTEGER, content TEXT, base_type INTEGER, local_id INTEGER, db_shard INTEGER)")
    conn.execute("CREATE TABLE chats (chat_id TEXT PRIMARY KEY, md5 TEXT, display_name TEXT, kind TEXT, msg_count INTEGER, first_ts INTEGER, last_ts INTEGER)")
    for cid in ("chat_a", "chat_b"):
        sub = [r for r in rows if r[0] == cid]
        conn.execute("INSERT INTO chats(chat_id,md5,display_name,kind,msg_count,first_ts,last_ts) VALUES(?,?,?,?,?,?,?)",
                     (cid, "md5" + cid, cid, "contact", len(sub), min(r[2] for r in sub), max(r[2] for r in sub)))
    for r in rows:
        conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,1)", r)
    conn.commit(); conn.close()
    store = people.PeopleStore(cfg)
    def add(pid, rank, name, rel, tags, summary, chat_id, total, me, other, first_ts, last_ts, last_me, last_other):
        store.conn.execute(
            "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, rank, name, name, name, None, chat_id, rel, "", "B", summary, "{}",
             json.dumps({"total": total, "me": me, "other": other, "first_ts": first_ts, "last_ts": last_ts,
                         "last_me_ts": last_me, "last_other_ts": last_other, "active_days": 20 if total else 0,
                         "group_total": 0}, ensure_ascii=False),
             "[]", json.dumps(tags, ensure_ascii=False), "manual", "life:other", 0, now, now),
        )
    add("p_a", 1, "甲同学", "friend", ["摄影"], "住在附近的老同学", "chat_a", 40, 20, 20,
        now - 29 * 86400, now - 86400, now - 10 * 86400, now - 86400)
    add("p_b", 2, "乙同事", "work", ["同事"], "", "chat_b", 60, 30, 30,
        now - 60 * 86400, now - 59 * 86400, now - 60 * 86400, now - 59 * 86400)
    add("p_c", 3, "丙家人", "family", [], "", "chat_c", 0, 0, 0, 0, 0, 0, 0)
    store.conn.execute("INSERT INTO person_groups(person_id,chat_id,group_name,msg_count) VALUES('p_a','g1','合成群',2)")
    # Private daily/monthly data for density & closeness:
    # p_a 40 messages in current month (last 20 days); p_b 60 messages 60 days ago (not in current month).
    def seed_daily_monthly(pid, day, ym, total, me, last_ts):
        store.conn.execute("INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)",
                           (pid, day, total, me, last_ts))
        store.conn.execute("INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)",
                           (pid, ym, total, me, last_ts))
    today = time.strftime("%Y-%m-%d", time.localtime(now - 86400))
    cur_ym = time.strftime("%Y-%m", time.localtime(now))
    seed_daily_monthly("p_a", today, cur_ym, 40, 20, now - 86400)
    old_ts = now - 60 * 86400
    old_day = time.strftime("%Y-%m-%d", time.localtime(old_ts))
    old_ym = time.strftime("%Y-%m", time.localtime(old_ts))
    seed_daily_monthly("p_b", old_day, old_ym, 60, 30, old_ts)
    store.conn.commit()
    # Seed one AI impression row for p_a (for has_ai filter and display in tests).
    pconn = people_ai.connect_people(store.path)
    result = people_ai.normalize_ai_result({"relationship_type": "friend", "relationship_label": "老同学",
                                            "recent_focus": ["最近在搬家"], "notes": ["喜欢乌龙茶"],
                                            "suggested_tags": ["老同学", "摄影"]})
    pconn.execute("INSERT INTO person_ai(person_id,profile_id,model,status,error,fingerprint,result_json,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                  ("p_a", 1, "test-model", "ok", "", "fp", json.dumps(result, ensure_ascii=False), now))
    pconn.commit(); pconn.close()
    store.close()
    return cfg, now


class PeopleSortingAndBalanceApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-320-sort-"))
        self.cfg, self.now = make_fixture(self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _list(self, **params):
        p = {"limit": "10", "brief": "1"}
        p.update({k: str(v) for k, v in params.items()})
        status, payload = people.handle_api("GET", "/api/people/list", p, {}, self.cfg)
        self.assertEqual(status, 200)
        return payload

    def test_all_sort_orders_and_window_dependent_density_closeness(self) -> None:
        # recent any / recent_me / recent_other
        self.assertEqual([x["id"] for x in self._list(sort="recent")["items"]], ["p_a", "p_b", "p_c"])
        self.assertEqual([x["id"] for x in self._list(sort="recent_me")["items"]], ["p_a", "p_b", "p_c"])
        self.assertEqual([x["id"] for x in self._list(sort="recent_other")["items"]], ["p_a", "p_b", "p_c"])
        # density 1m: p_a (40 in last month) before p_b (0); 3m: p_b (60/3=20) before p_a (40/3=13.3)
        self.assertEqual([x["id"] for x in self._list(sort="density", window="1m")["items"]], ["p_a", "p_b", "p_c"])
        self.assertEqual([x["id"] for x in self._list(sort="density", window="3m")["items"]], ["p_b", "p_a", "p_c"])
        # cumulative total / name / rank
        self.assertEqual([x["id"] for x in self._list(sort="total")["items"]], ["p_b", "p_a", "p_c"])
        self.assertEqual([x["id"] for x in self._list(sort="rank")["items"]], ["p_a", "p_b", "p_c"])
        names = [x["id"] for x in self._list(sort="name")["items"]]
        self.assertEqual(len(names), 3)
        # closeness matches the actual window closeness/relation ranking; zero/no-data last.
        store = people.PeopleStore(self.cfg)
        for win in ("1m", "12m"):
            cl = store._closeness_all(win)
            ids = ["p_a", "p_b", "p_c"]
            expected = sorted(ids, key=lambda pid: (
                0 if float((cl.get(pid) or {}).get("closeness") or (cl.get(pid) or {}).get("relation_index") or 0) > 0 else 1,
                -float((cl.get(pid) or {}).get("closeness") or (cl.get(pid) or {}).get("relation_index") or 0)
            ))
            got = [x["id"] for x in self._list(sort="closeness", window=win)["items"]]
            self.assertEqual(got, expected, f"closeness order mismatch for {win}")
            self.assertEqual(got[-1], "p_c")
        store.close()

    def test_sort_pagination_no_dup_no_gap_and_filters_combine(self) -> None:
        full = self._list(sort="density", window="3m")["items"]
        pages = []
        for off in (0, 1, 2):
            pages.extend(x["id"] for x in self._list(sort="density", window="3m", offset=off, limit=1)["items"])
        self.assertEqual(pages, [x["id"] for x in full])
        self.assertEqual(len(pages), len(set(pages)))
        # filters + sorting combination
        self.assertEqual([x["id"] for x in self._list(sort="density", window="3m", relation="family")["items"]], ["p_c"])
        self.assertEqual([x["id"] for x in self._list(sort="rank", has_ai="1")["items"]], ["p_a"])
        self.assertEqual([x["id"] for x in self._list(sort="rank", group_only="1")["items"]], ["p_a"])
        self.assertEqual([x["id"] for x in self._list(sort="rank", has_note="1")["items"]], ["p_a"])
        self.assertEqual([x["id"] for x in self._list(sort="rank", tag="同事")["items"]], ["p_b"])
        self.assertEqual([x["id"] for x in self._list(sort="rank", q="乙")["items"]], ["p_b"])

    def test_person_balance_fields_and_nodata_and_window_change(self) -> None:
        def person(pid: str, window: str):
            status, payload = people.handle_api("GET", "/api/people/person", {"id": pid, "window": window}, {}, self.cfg)
            self.assertEqual(status, 200)
            return payload["person"]
        pa = person("p_a", "12m")
        for k in ("relation_me_to_them", "relation_them_to_me", "interaction_me_to_them", "interaction_them_to_me"):
            self.assertIn(k, pa)
            self.assertGreaterEqual(float(pa[k]), 0)
        pc = person("p_c", "12m")
        self.assertEqual([float(pc[k]) for k in ("relation_me_to_them", "relation_them_to_me",
                                                 "interaction_me_to_them", "interaction_them_to_me")], [0, 0, 0, 0])
        # p_b has data in 3m but not in 1m -> directional values change with global window
        pb1 = person("p_b", "1m")
        pb3 = person("p_b", "3m")
        self.assertEqual(float(pb1["interaction_me_to_them"]), 0)
        self.assertGreater(float(pb3["interaction_me_to_them"]), 0)
        # default person still has no love fields and no love computation
        self.assertNotIn("love", json.dumps(pa["dimensions"], ensure_ascii=False).lower())


class PeopleRedesignExtraStaticTests(unittest.TestCase):
    def test_global_window_sort_header_filter_balance_markers(self) -> None:
        view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        api = (ROOT / "native/Sources/Treemoir/APIClient.swift").read_text(encoding="utf-8")
        # global window in page header + persisted; no window selector in overview card
        self.assertIn("观察周期：", view)
        self.assertIn("globalWindowPopover", view)
        self.assertIn("windowDefaultsKey", models)
        self.assertIn("UserDefaults.standard.set(window, forKey: PeopleModel.windowDefaultsKey)", models)
        self.assertIn('"window": window', api)
        self.assertIn("window: snapshotWindow", models)
        self.assertNotIn("struct RelationshipOverviewCard: View {", view)
        temp_start = view.index("struct TemperaturePanel: View {")
        temp_end = view.index("struct RelationshipChangeCard: View {", temp_start)
        card = view[temp_start:temp_end]
        self.assertNotIn("windowOptions", card)
        self.assertNotIn("let onWindow", card)
        self.assertNotIn("onWindow:", card)
        self.assertIn("彼此的温度", view)
        # sort options/copy
        for needle in ["最近聊天时间", "最近我发的消息", "最近 TA 发的消息", "对话密度（平均每月消息）",
                       "亲密度（\\(win)）", "累计消息量", "默认顺序", "sortPopover"]:
            self.assertIn(needle, view, needle)
        # filter chips wrap with FlowLayout, no horizontal scroll of old category chips
        self.assertIn("private var filterChipsRow: some View {\n        FlowLayout(spacing: 5)", view)
        self.assertNotIn("ScrollView(.horizontal, showsIndicators: false) {\n            HStack(spacing: 5)", view)
        # header buttons: primary chat + light edit + ellipsis menu with low-frequency actions
        self.assertIn('Text("看聊天记录")', view)
        self.assertIn('Button("编辑资料")', view)
        self.assertIn("showHeaderMore", view)
        for needle in ["添加备注", "添加关系备注", "更新人物故事", "生成人物故事", "更新统计"]:
            self.assertIn(needle, view, needle)
        # balance bars component and labels
        for needle in ["BalanceBarsSection", "BalanceBarRow", "来往平衡", "左侧是你 · 右侧是 TA · 中线各 50%",
                       "50% 平衡", "还没法比较", "BalanceShare.shares", "accessibilityLabel(a11y)"]:
            self.assertIn(needle, view, needle)
        self.assertNotIn("temperatureCard", view)
        bal = (ROOT / "native/Sources/Treemoir/BalanceFormat.swift").read_text(encoding="utf-8")
        self.assertIn("taPct = 100 - mePct", bal)
        self.assertIn("abs(mePct - taPct) <= 3", bal)


if __name__ == "__main__":
    unittest.main()
