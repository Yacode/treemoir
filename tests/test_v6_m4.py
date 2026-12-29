from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))


class V6M4ReleaseTests(unittest.TestCase):
    def test_unified_version_334(self) -> None:
        from wca import __version__

        self.assertEqual(__version__, "3.3.4")
        import mcp_server

        self.assertEqual(mcp_server.SERVER_INFO, {"name": "treemoir", "version": "3.3.4"})
        names = [t.get("name") for t in (mcp_server.TOOLS or [])]
        for expected in ("wechat_search", "wechat_chats", "wechat_message", "wechat_attachments", "wechat_index_status"):
            self.assertIn(expected, names)
        plist = plistlib.loads((ROOT / "native/Info.plist").read_bytes())
        self.assertEqual(plist["CFBundleIdentifier"], "com.treemoir.app")
        self.assertEqual(plist["CFBundleShortVersionString"], "3.3.4")
        self.assertEqual(plist["CFBundleVersion"], "9")

    def test_public_docs_exist_and_cover_release_requirements(self) -> None:
        required = ["README.md", "USER_GUIDE.md", "RELEASE_NOTES.md", "CHANGELOG.md", "LICENSE"]
        if (ROOT / "docs/versions").is_dir():
            required.append("docs/versions/v6/report.md")
        for rel in required:
            path = ROOT / rel
            self.assertTrue(path.is_file(), f"missing {rel}")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Treemoir", readme)
        self.assertIn("Every chat leaves a ring.", readme)
        self.assertIn("package_dmg_native.sh", readme)
        self.assertIn("MIT", readme)
        self.assertIn("native/", readme)
        self.assertIn("engine/", readme)
        self.assertIn("scripts/", readme)
        guide = (ROOT / "USER_GUIDE.md").read_text(encoding="utf-8")
        for needle in [
            "3.3.4", "3.3.3", "3.3.2", "macOS 14.7", "Apple Silicon", "右键", "完全磁盘访问权限",
            "com.treemoir.keys", "com.treemoir.push", "~/Library/Application Support/Treemoir/",
            "WeChatIndex", "Quick Look", "Markdown", "关系网", "圈子",
            "不提供关系网", "无自动更新", "pypdf", "卸载",
        ]:
            self.assertIn(needle, guide, f"USER_GUIDE missing {needle}")
        notes = (ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
        self.assertIn("Treemoir 3.3.4", notes)
        self.assertIn("Treemoir 3.3.3", notes)
        self.assertIn("Treemoir 3.3.2", notes)
        self.assertIn("Treemoir 3.3.1", notes)
        self.assertIn("Treemoir 3.3.0", notes)
        self.assertIn("Treemoir 3.2.0", notes)
        self.assertIn("Treemoir 3.1.0", notes)
        self.assertIn("Treemoir 3.0.1", notes)
        self.assertIn("ad-hoc", notes)
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("[3.3.4] - 2026-12-29", changelog)
        self.assertIn("[3.3.3] - 2026-12-29", changelog)
        self.assertIn("[3.3.2] - 2026-12-29", changelog)
        self.assertIn("[3.3.1] - 2026-12-29", changelog)
        self.assertIn("[3.3.0] - 2026-12-29", changelog)
        self.assertIn("[3.2.0] - 2026-12-29", changelog)
        self.assertIn("[3.1.0] - 2026-12-29", changelog)
        self.assertIn("[3.0.1] - 2026-12-29", changelog)
        self.assertIn("[3.0.0] - 2026-12-29", changelog)
        self.assertIn("Keep a Changelog", changelog)
        self.assertIn("MIT", changelog)
        license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("Treemoir Contributors", license_text)
        report_path = ROOT / "docs/versions/v6/report.md"
        if report_path.is_file():
            report = report_path.read_text(encoding="utf-8")
            self.assertIn("com.treemoir.app", report)
        feedback_path = ROOT / "docs/versions/v6/feedback-3.3-core.md"
        if feedback_path.is_file():
            feedback = feedback_path.read_text(encoding="utf-8")
            self.assertIn("3.3.0", feedback)
            dmg330 = ROOT / "dist/Treemoir-3.3.0.dmg"
            if dmg330.is_file():
                self.assertIn(f"{dmg330.stat().st_size:,}", feedback)
        fix_path = ROOT / "docs/versions/v6/fix-3.3.1.md"
        if fix_path.is_file():
            fix = fix_path.read_text(encoding="utf-8")
            self.assertIn("3.3.1", fix)
            dmg331 = ROOT / "dist/Treemoir-3.3.1.dmg"
            if dmg331.is_file():
                self.assertIn(f"{dmg331.stat().st_size:,}", fix)
        fix332 = ROOT / "docs/versions/v6/feedback-3.3.2-ai-privacy.md"
        if fix332.is_file():
            text332 = fix332.read_text(encoding="utf-8")
            self.assertIn("3.3.2", text332)
            dmg332 = ROOT / "dist/Treemoir-3.3.2.dmg"
            if dmg332.is_file():
                self.assertIn(f"{dmg332.stat().st_size:,}", text332)
        fix333 = ROOT / "docs/versions/v6/feedback-3.3.3-metrics.md"
        if fix333.is_file():
            text333 = fix333.read_text(encoding="utf-8")
            self.assertIn("3.3.3", text333)
            dmg333 = ROOT / "dist/Treemoir-3.3.3.dmg"
            if dmg333.is_file():
                self.assertIn(f"{dmg333.stat().st_size:,}", text333)
        fix334 = ROOT / "docs/versions/v6/feedback-3.3.4-perf.md"
        if fix334.is_file():
            text334 = fix334.read_text(encoding="utf-8")
            self.assertIn("3.3.4", text334)
        for rel in ("README.md", "USER_GUIDE.md", "RELEASE_NOTES.md", "CHANGELOG.md", "LICENSE"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("/Users/" + "ze" + "yu", text)
            self.assertNotIn("com." + "ze" + "yu", text)

    def test_package_dmg_native_script_requirements(self) -> None:
        script = ROOT / "scripts/package_dmg_native.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(os.access(script, os.X_OK))
        text = script.read_text(encoding="utf-8")
        for needle in [
            "Treemoir-${VERSION}.dmg", "SHA=\"$DMG.sha256\"",
            "-format UDZO", "hdiutil verify", "hdiutil attach",
            "安装与使用说明.txt", "USER_GUIDE.md", "RELEASE_NOTES.md", "CHANGELOG.md",
            "com.treemoir.app", "shasum -a 256 -c", "ln -s /Applications",
            "macOS 14.7", "Apple Silicon", "右键", "com.treemoir.keys", "com.treemoir.push",
            "WeChatIndex", "卸载", "已知限制",
        ]:
            self.assertIn(needle, text, f"package_dmg_native missing {needle}")
        res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_dmg_artifact_if_present(self) -> None:
        dmg = ROOT / "dist/Treemoir-3.3.4.dmg"
        sha = ROOT / "dist/Treemoir-3.3.4.dmg.sha256"
        if not dmg.is_file():
            self.skipTest("DMG not built in this tree (public export ships no build artifacts)")
        self.assertTrue(sha.is_file())
        res = subprocess.run(["shasum", "-a", "256", "-c", sha.name], cwd=str(dmg.parent),
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        line = sha.read_text(encoding="utf-8").strip().split()
        self.assertTrue(line[0].startswith("OK") or len(line[0]) == 64)


if __name__ == "__main__":
    unittest.main()
