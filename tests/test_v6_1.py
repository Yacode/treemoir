from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native/Sources/Treemoir"


class V61DateFormattingTests(unittest.TestCase):
    def test_friendly_time_and_range_runtime(self) -> None:
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("swiftc unavailable in this environment")
        tmp = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="treemoir-v61-date-"))
        try:
            harness = tmp / "main.swift"
            harness.write_text(
                r'''
import Foundation
import Darwin

func expect(_ cond: Bool, _ msg: String) {
    if !cond {
        FileHandle.standardError.write(Data(("FAIL: " + msg + "\n").utf8))
        exit(1)
    }
}

var cal = Calendar(identifier: .gregorian)
cal.timeZone = TimeZone(identifier: "Asia/Shanghai")!
cal.locale = Locale(identifier: "zh_CN")
func date(_ y: Int, _ mo: Int, _ d: Int, _ h: Int, _ mi: Int, _ s: Int = 0) -> Date {
    cal.date(from: DateComponents(year: y, month: mo, day: d, hour: h, minute: mi, second: s))!
}
func ts(_ y: Int, _ mo: Int, _ d: Int, _ h: Int, _ mi: Int, _ s: Int = 0) -> Int {
    Int(date(y, mo, d, h, mi, s).timeIntervalSince1970)
}
let now = date(2026, 12, 29, 12, 0)

expect(TreemoirDateFormat.friendlyTime("2026-12-29 18:00", now: now, calendar: cal) == "今天 18:00", "today space")
expect(TreemoirDateFormat.friendlyTime("2026-12-29T18:00", now: now, calendar: cal) == "今天 18:00", "today T")
expect(TreemoirDateFormat.friendlyTime("2026-12-30 18:00", now: now, calendar: cal) == "12 月 30 日 18:00", "same year")
expect(TreemoirDateFormat.friendlyTime("2025-12-29 18:00", now: now, calendar: cal) == "2025 年 12 月 29 日 18:00", "other year")
expect(TreemoirDateFormat.friendlyTime("not a date", now: now, calendar: cal) == "not a date", "fallback")
expect(TreemoirDateFormat.friendlyTime(nil, now: now, calendar: cal) == "—", "nil")

let sameMinuteA = ts(2026, 12, 28, 18, 0, 5)
let sameMinuteB = ts(2026, 12, 28, 18, 0, 45)
expect(TreemoirDateFormat.range(sameMinuteA, sameMinuteB, now: now, calendar: cal) == "12 月 28 日 18:00", "same minute collapse")
let later = ts(2026, 12, 28, 18, 5, 0)
expect(TreemoirDateFormat.range(sameMinuteA, later, now: now, calendar: cal) == "12 月 28 日 18:00 至 18:05", "same day range")
let nextDay = ts(2026, 12, 29, 9, 30, 0)
expect(TreemoirDateFormat.range(sameMinuteA, nextDay, now: now, calendar: cal) == "12 月 28 日 18:00 至 12 月 29 日 09:30", "cross day range")
expect(TreemoirDateFormat.range(sameMinuteA, nil, now: now, calendar: cal) == "—", "nil range")

expect(TreemoirDateFormat.timestamp(sameMinuteA, now: now, calendar: cal) == "12 月 28 日 18:00", "timestamp current year")
expect(TreemoirDateFormat.day(sameMinuteA, now: now, calendar: cal) == "12 月 28 日", "day current year")
let otherYearTs = ts(2025, 1, 2, 3, 4, 0)
expect(TreemoirDateFormat.timestamp(otherYearTs, now: now, calendar: cal) == "2025 年 1 月 2 日 03:04", "timestamp other year")
expect(TreemoirDateFormat.day(otherYearTs, now: now, calendar: cal) == "2025 年 1 月 2 日", "day other year")
print("DATE_SELFTEST_OK")
''',
                encoding="utf-8",
            )
            binary = tmp / "date_selftest"
            comp = subprocess.run(
                [swiftc, "-O", str(NATIVE / "DateFormatting.swift"), str(harness), "-o", str(binary)],
                capture_output=True, text=True, timeout=120,
            )
            if comp.returncode != 0:
                self.fail(f"swiftc date harness failed:\n{comp.stdout}\n{comp.stderr}")
            res = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("DATE_SELFTEST_OK", res.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class V61CopyAndDocsTests(unittest.TestCase):
    def test_ui_copy_static_regressions(self) -> None:
        files = {p.name: p.read_text(encoding="utf-8") for p in NATIVE.glob("*.swift")}
        all_swift = "\n".join(files.values())
        search = files["SearchView.swift"]
        gallery = files["GalleryView.swift"]
        people = files["PeopleView.swift"]
        welcome = files["WelcomeWizardView.swift"]
        push_sheets = files["PushSheets.swift"]
        push_view = files["PushView.swift"]
        app_state = files["AppState.swift"]
        supervisor = files["SupervisorController.swift"]
        api = files["APIClient.swift"]

        # N-1 / N-2: shared date helper, spaced format, same-minute collapse.
        for name in ("DateFormatting.swift", "SearchView.swift", "PushModels.swift", "PeopleView.swift"):
            self.assertIn("TreemoirDateFormat", files[name], name)
        self.assertIn("M 月 d 日 HH:mm", files["DateFormatting.swift"])
        self.assertNotIn("M月d日 HH:mm", all_swift)
        self.assertIn("if ta == tb { return timestamp", files["DateFormatting.swift"])

        # N-3: timing only inside 技术详情, never on the main summary lines.
        self.assertNotIn('Text("· 耗时 \\(model.tookMs) 毫秒")', search)
        self.assertIn("技术详情", search)
        self.assertIn("耗时 \\(model.tookMs) 毫秒", search)
        self.assertNotIn("个附件 · 耗时", gallery)
        self.assertIn("技术详情", gallery)
        self.assertNotIn("ms ·", push_view)
        self.assertNotIn(" · \\($0)ms", push_sheets)

        # N-4: no jargon, no home coverage stat.
        self.assertIn("智能排序会参考意思有多接近", search)
        self.assertNotIn("语义相似度", all_swift)
        self.assertNotIn("智能搜索覆盖", search)
        self.assertNotIn('summaryStat(icon: "sparkles"', search)

        # N-5: humanized people copy (3.3: core metrics + story + groups).
        self.assertIn("彼此的温度", people)
        self.assertIn("关系指数", people)
        self.assertIn("冷淡天数", people)
        self.assertIn("人物故事", people)
        self.assertNotIn("关系速览", people)
        self.assertNotIn("人物印象", people)
        self.assertNotIn("人物观察（实验性）", people)
        self.assertNotIn("连续系数", people)

        # N-6 + permission button wording unified.
        self.assertIn("var displayLabel: String", files["Models.swift"])
        self.assertIn("check.displayLabel", welcome)
        self.assertIn("check.displayLabel", files["StatusView.swift"])
        self.assertIn("去系统设置开启", welcome)
        self.assertNotIn('"去开启"', welcome)
        webui = (ROOT / "engine/src/wca/webui.py").read_text(encoding="utf-8")
        self.assertIn('wv.startswith("微信 ")', webui)

        # N-7 / N-10: plain copy; technical details only in collapsed details/logs; no restart loop.
        self.assertIn("检测到旧版Treemoir还在后台运行，它和 Treemoir 暂时不能同时使用。", app_state)
        self.assertNotIn("检测到正在运行的旧版后台服务（2.1.1）不支持当前鉴权", app_state)
        self.assertIn("内置组件不完整，请重新安装 Treemoir。", supervisor)
        self.assertIn("lastTechnicalDetail", supervisor)
        self.assertIn("native-app.log", supervisor)
        self.assertIn("还没有找到后台服务。稍等几秒，或点“重试”。", api)
        self.assertIn("后台服务可能还在启动，或者刚刚退出了。聊天数据没有丢。", api)
        self.assertIn("var technicalDetail: String?", api)
        self.assertIn("error.technicalDetail", search)
        self.assertNotIn("scheduleSupervisorRestart", app_state + supervisor)
        self.assertNotIn("Timer.scheduledTimer", supervisor)

        # N-8: placeholders humanized.
        self.assertNotIn("API Key", push_sheets)
        self.assertNotIn("图标 URL", push_sheets)
        self.assertIn("粘贴密钥（本地模型可留空）", push_sheets)
        self.assertIn("粘贴备用线路密钥", push_sheets)
        self.assertIn('placeholder: "图标链接"', push_sheets)
        self.assertIn('placeholder: isPrimary ? "主线路"', push_sheets)

        # N-9: Markdown summary rendered via native MarkdownDocumentView.
        self.assertIn("MarkdownDocumentView(text: report)", push_view)
        self.assertIn("MarkdownDocumentView(text: report)", push_sheets)

    def test_docs_v61_fixes_and_sync(self) -> None:
        for rel in ("docs/ARCHITECTURE.md", "docs/BUILDING.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("{{" + "VERSION}}", text, rel)
            self.assertIn("3.3.2", text, rel)
            self.assertIn("14.7+", text, rel)
            self.assertNotIn("macOS 14+", text, rel)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Upgrading from 2.x:", readme)
        self.assertNotIn("Windows for upgrades from 2.x", readme)
        self.assertIn("opens no network sockets; the only socket it uses is a local Unix socket for the shared search service", readme)
        for name in ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md"):
            p = ROOT / name
            self.assertTrue(p.is_file(), name)
            self.assertGreater(p.stat().st_size, 500, name)
        guide = (ROOT / "USER_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("点击可打开 Treemoir、重新打开欢迎向导、运行自检、退出 Treemoir", guide)
        self.assertIn("在终端运行应用包内命令，按提示输入 64 位主密钥（输入不回显）", guide)
        self.assertIn("「更多搜索方式」里还有「综合」", guide)
        self.assertIn("MCP 对外只通过标准输入输出通信，内部只连本机共享搜索服务，不访问外部网络", guide)
        self.assertIn("去系统设置开启", guide)
        self.assertEqual(guide, (ROOT / "docs/USER_GUIDE.md").read_text(encoding="utf-8"))
        privacy = (ROOT / "docs/PRIVACY.md").read_text(encoding="utf-8")
        self.assertIn("Without an AI endpoint, push tasks can still use a simple built-in summary (no AI call); person stories stay off.", privacy)
        self.assertNotIn("where implemented", privacy)
        self.assertIn("local Unix socket for the shared search service", privacy)
        notes = (ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
        self.assertIn("`LICENSE`、`THIRD_PARTY_NOTICES.md`", notes)
        building = (ROOT / "docs/BUILDING.md").read_text(encoding="utf-8")
        self.assertIn("`LICENSE`, `THIRD_PARTY_NOTICES.md`", building)
        self.assertNotIn("when present", building)
        pkg = (ROOT / "scripts/package_dmg_native.sh").read_text(encoding="utf-8")
        self.assertIn("USER_GUIDE.md RELEASE_NOTES.md CHANGELOG.md LICENSE THIRD_PARTY_NOTICES.md", pkg)
        self.assertNotIn("when present", pkg)
        if (ROOT / "docs/opensource/public").is_dir():
            for rel in ("README.md", "USER_GUIDE.md", "RELEASE_NOTES.md", "docs/ARCHITECTURE.md",
                        "docs/BUILDING.md", "docs/PRIVACY.md", "docs/USER_GUIDE.md"):
                src = (ROOT / rel).read_text(encoding="utf-8")
                tpl = (ROOT / "docs/opensource/public" / rel).read_text(encoding="utf-8")
                self.assertEqual(src, tpl, f"public template out of sync: {rel}")
        for rel in ("README.md", "USER_GUIDE.md", "docs/PRIVACY.md", "docs/ARCHITECTURE.md",
                    "docs/BUILDING.md", "SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("/Users/" + "ze" + "yu", text, rel)
            self.assertNotIn("com." + "ze" + "yu", text, rel)


if __name__ == "__main__":
    unittest.main()
