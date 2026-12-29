from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import people, people_ai  # noqa: E402


FORMAT_HARNESS = r'''
import Foundation

var failures = 0
func eq(_ a: String, _ b: String, _ msg: String) {
    if a != b { failures += 1; print("FAIL \(msg): got [\(a)] want [\(b)]") }
}
var sh = Calendar(identifier: .gregorian)
sh.timeZone = TimeZone(identifier: "Asia/Shanghai")!
var ny = Calendar(identifier: .gregorian)
ny.timeZone = TimeZone(identifier: "America/New_York")!
func ts(_ cal: Calendar, _ y: Int, _ m: Int, _ d: Int, _ h: Int = 0, _ mi: Int = 0) -> Int {
    var c = DateComponents(); c.year = y; c.month = m; c.day = d; c.hour = h; c.minute = mi
    return Int(cal.date(from: c)!.timeIntervalSince1970)
}
let now = Date(timeIntervalSince1970: TimeInterval(ts(sh, 2026, 12, 29, 18, 0)))
eq(TreemoirDateFormat.timestamp(ts(sh, 2026, 12, 29, 18, 0), now: now, calendar: sh), "12 月 29 日 18:00", "shanghai timestamp")
eq(TreemoirDateFormat.timestamp(ts(sh, 2026, 1, 1, 0, 0), now: now, calendar: sh), "1 月 1 日 00:00", "same-year jan 1")
eq(TreemoirDateFormat.timestamp(ts(sh, 2027, 1, 1, 0, 0), now: now, calendar: sh), "2027 年 1 月 1 日 00:00", "next-year jan 1")
eq(TreemoirDateFormat.timestamp(ts(sh, 2026, 12, 29, 18, 0), now: now, calendar: ny), "12 月 29 日 05:00", "new york timezone")
let instant = ts(sh, 2026, 12, 29, 18, 0)
eq(TreemoirDateFormat.minute(Date(timeIntervalSince1970: TimeInterval(instant)), calendar: sh), "18:00", "minute sh")
eq(TreemoirDateFormat.minute(Date(timeIntervalSince1970: TimeInterval(instant)), calendar: ny), "05:00", "minute ny")
eq(TreemoirDateFormat.timestamp(ts(sh, 2024, 2, 29, 8, 5), now: now, calendar: sh), "2024 年 2 月 29 日 08:05", "leap day")
eq(TreemoirDateFormat.isoDay(ts(sh, 2027, 1, 1, 0, 0), calendar: sh), "2027-01-01", "isoDay sh")
eq(TreemoirDateFormat.isoDay(ts(sh, 2027, 1, 1, 0, 0), calendar: ny), "2026-12-31", "isoDay ny")
let before = Date(timeIntervalSince1970: TimeInterval(ts(ny, 2026, 3, 8, 1, 59)))
eq(TreemoirDateFormat.minute(before, calendar: ny), "01:59", "dst before")
eq(TreemoirDateFormat.minute(before.addingTimeInterval(60), calendar: ny), "03:00", "dst after")
eq(TreemoirNumberFormat.decimal(0), "0", "n0")
eq(TreemoirNumberFormat.decimal(999), "999", "n999")
eq(TreemoirNumberFormat.decimal(1000), "1,000", "n1000")
eq(TreemoirNumberFormat.decimal(-1234567), "-1,234,567", "nneg")
eq(TreemoirNumberFormat.decimal(Int.max), "9,223,372,036,854,775,807", "nmax")
eq(TreemoirNumberFormat.decimal(Int.min), "-9,223,372,036,854,775,808", "nmin")
for i in 0..<500 {
    eq(TreemoirDateFormat.timestamp(instant - i * 60, now: now, calendar: sh),
       TreemoirDateFormat.timestamp(instant - i * 60, now: now, calendar: sh), "cached stability")
}
if failures > 0 { exit(1) }
print("formatting-ok")
'''


class FormattingTests(unittest.TestCase):
    def test_cached_date_and_number_formatting_timezone_boundaries(self) -> None:
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("swiftc not available")
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-310-fmt-"))
        try:
            src = (ROOT / "native/Sources/Treemoir/DateFormatting.swift").read_text(encoding="utf-8")
            (tmp / "main.swift").write_text(src + "\n" + FORMAT_HARNESS, encoding="utf-8")
            exe = tmp / "fmt-check"
            comp = subprocess.run([swiftc, "-O", str(tmp / "main.swift"), "-o", str(exe)],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("formatting-ok", run.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class P2CopyAndFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-310-p2-"))
        self._old_home = None

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cfg_store(self):
        from tests.test_v6_3 import add_person, make_assets, make_cfg
        cfg = make_cfg(self.tmp)
        make_assets(self.tmp, [("chat_p2", 1, 1798500000, "合成测试消息一"), ("chat_p2", 0, 1798500060, "合成测试消息二")])
        store = people.PeopleStore(cfg)
        add_person(store, "p_p2", "测试好友", "chat_p2")
        self.people_db = str(store.path)
        store.close()
        return cfg

    def test_humanize_error_exact_copy(self) -> None:
        self.assertEqual(people_ai._humanize_ai_error(RuntimeError("AI 返回的内容格式不对，已重试 2 次仍未成功")),
                         "AI 返回的格式不对（已重试 2 次），这次没有保存结果")
        self.assertEqual(people_ai._humanize_ai_error(RuntimeError("未配置可用的 LLM")),
                         "还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")
        self.assertEqual(people_ai._humanize_ai_error(RuntimeError("boom")), "生成失败，请稍后再试")

    def test_single_generate_route_returns_message_not_raw_exception(self) -> None:
        cfg = self._cfg_store()
        with mock.patch.object(people_ai, "generate_one",
                               side_effect=RuntimeError("未配置可用的 LLM（旧文案）")):
            status, payload = people.handle_api("POST", "/api/people/ai/generate", {}, {"id": "p_p2"}, cfg)
        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["message"], "还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")
        with mock.patch.object(people_ai, "generate_one", side_effect=RuntimeError("Traceback: raw secret")):
            status, payload = people.handle_api("POST", "/api/people/ai/generate", {}, {"id": "p_p2"}, cfg)
        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["message"], "生成失败，请稍后再试")
        self.assertNotIn("服务端异常", payload["message"])
        self.assertNotIn("Traceback", payload["message"])

    def test_unconfigured_batch_and_single_raise_unified_copy(self) -> None:
        cfg = self._cfg_store()
        with mock.patch.object(people_ai, "_get_profile", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                people_ai.generate_one(people_db=self.people_db,
                                       assets_db=str(self.tmp / "data" / "assets.db"), home=str(self.tmp), pid="p_p2")
            self.assertEqual(str(ctx.exception), "还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")
            with self.assertRaises(RuntimeError) as ctx2:
                people_ai.start_batch(people_db=self.people_db,
                                      assets_db=str(self.tmp / "data" / "assets.db"), home=str(self.tmp))
            self.assertEqual(str(ctx2.exception), "还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")

    def test_backend_old_llm_wording_removed(self) -> None:
        for rel in ["engine/src/wca/people_ai.py", "engine/src/wca/push/store.py", "engine/src/wca/push/engine.py"]:
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("LLM 配置", text, rel)
            self.assertNotIn("LLM 配置", text, rel)
        self.assertIn("AI 模型", (ROOT / "engine/src/wca/people_ai.py").read_text(encoding="utf-8"))

    def test_ui_and_docs_p2_are_fixed(self) -> None:
        search = (ROOT / "native/Sources/Treemoir/SearchView.swift").read_text(encoding="utf-8")
        self.assertNotIn("加载更早的消息没成功：\\(err)", search)
        self.assertNotIn("加载更晚的消息没成功：\\(err)", search)
        self.assertIn("加载更早的消息没成功，请稍后重试", search)
        self.assertIn("加载更晚的消息没成功，请稍后重试", search)
        self.assertNotIn("Text(err)", search)
        people_view = (ROOT / "native/Sources/Treemoir/PeopleView.swift").read_text(encoding="utf-8")
        self.assertNotIn("爱情指数 没有", people_view)
        self.assertIn("爱情指数 未达门槛", people_view)
        people_models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        self.assertIn("res.message", people_models)
        notes = (ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
        self.assertNotIn("尚未自动安装到", notes)
        self.assertIn("安装包不会自动覆盖旧版本，也不会自动安装到“应用程序”文件夹。", notes)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("This repository/release process does not publish to GitHub", readme)
        self.assertIn("The installer does not overwrite an existing app or install into /Applications automatically.", readme)
        guide = (ROOT / "USER_GUIDE.md").read_text(encoding="utf-8")
        self.assertEqual(guide, (ROOT / "docs/USER_GUIDE.md").read_text(encoding="utf-8"))
        self.assertIn("3.3.2", guide)
        self.assertIn("150 毫秒", guide)
        template_root = ROOT / "docs/opensource/public"
        if template_root.is_dir():
            for rel in ["README.md", "USER_GUIDE.md", "RELEASE_NOTES.md", "CHANGELOG.md",
                        "docs/ARCHITECTURE.md", "docs/BUILDING.md", "docs/PRIVACY.md", "docs/USER_GUIDE.md"]:
                self.assertEqual((ROOT / rel).read_bytes(), (template_root / rel).read_bytes(), rel)


class SmoothStaticTests(unittest.TestCase):
    def test_formatter_hover_lazy_state_and_perf_markers(self) -> None:
        df = (ROOT / "native/Sources/Treemoir/DateFormatting.swift").read_text(encoding="utf-8")
        self.assertIn("NSLock()", df)
        self.assertIn("TreemoirNumberFormat", df)
        self.assertNotIn("NumberFormatter()", df)
        search = (ROOT / "native/Sources/Treemoir/SearchView.swift").read_text(encoding="utf-8")
        self.assertIn("TreemoirNumberFormat.decimal(n)", search)
        self.assertNotIn("NumberFormatter()", search)
        self.assertIn("LazyVStack(alignment: .leading, spacing: 0)", search)
        self.assertIn("ForEach(before, id: \\.id)", search)
        self.assertIn("ForEach(after, id: \\.id)", search)
        self.assertIn("struct ContextRowView: View, Equatable", search)
        self.assertIn("static func == (lhs: ContextRowView", search)
        self.assertNotIn(".transition(.move(edge: .trailing)", search)
        self.assertNotIn("radius: hovering", search)
        self.assertIn("DelayedLoadingView", search)
        self.assertIn("150_000_000", search)
        self.assertIn("Perf.count(\"hover.resultCard\")", search)
        gallery = (ROOT / "native/Sources/Treemoir/GalleryView.swift").read_text(encoding="utf-8")
        self.assertNotIn("radius: hovering", gallery)
        design = (ROOT / "native/Sources/Treemoir/DesignSystem.swift").read_text(encoding="utf-8")
        self.assertNotIn("value: hovering", design)
        self.assertIn("hover.focusableCard", design)
        app_state = (ROOT / "native/Sources/Treemoir/AppState.swift").read_text(encoding="utf-8")
        self.assertIn("final class ToastCenter", app_state)
        self.assertIn("let toastCenter = ToastCenter()", app_state)
        self.assertIn("refiningSemantic", app_state)
        self.assertIn("Perf.begin(\"search.submit\")", app_state)
        self.assertIn("Perf.end(\"search.submit\")", app_state)
        self.assertNotIn("apply(first)\n                semanticPending = true", app_state)
        people_models = (ROOT / "native/Sources/Treemoir/PeopleModels.swift").read_text(encoding="utf-8")
        self.assertIn("detailCache", people_models)
        self.assertIn("detailSlowLoading", people_models)
        self.assertIn("Perf.begin(\"people.window\")", people_models)
        self.assertNotIn("clearDetail || changedPerson", people_models)
        app = (ROOT / "native/Sources/Treemoir/TreemoirApp.swift").read_text(encoding="utf-8")
        self.assertIn("ToastHost(center: app.toastCenter)", app)
        self.assertIn("AttachmentOverlayHost", app)
        self.assertIn("Perf.begin(\"page.switch\")", app)
        self.assertIn(".offset(y: 4)", app)
        perf = (ROOT / "native/Sources/Treemoir/Performance.swift").read_text(encoding="utf-8")
        self.assertIn("OSSignposter", perf)
        self.assertIn("PerfCounterStore", perf)
        batch = (ROOT / "native/Sources/Treemoir/DebugBatch.swift").read_text(encoding="utf-8")
        self.assertIn("\"m310\"", batch)
        self.assertIn("310-light-people-periods.png", batch)
        self.assertIn("310-light-context-older-boundary.png", batch)
        self.assertIn("310-light-context-newer-boundary.png", batch)
        start = batch.index("private func run310()")
        end = batch.index("private func runM3()", start)
        run310 = batch[start:end]
        self.assertNotIn("guardCount < 8", run310)
        self.assertIn("olderPages < 500", run310)
        self.assertIn("newerPages < 500", run310)


if __name__ == "__main__":
    unittest.main()
