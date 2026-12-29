from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import webui  # noqa: E402

NATIVE = ROOT / "native/Sources/Treemoir"


class V6M2StaticAndWelcomeTests(unittest.TestCase):
    """M2 checks that do not launch the GUI or call any AI/push/relation write path."""

    def test_people_library_scope_and_controls(self) -> None:
        text = (NATIVE / "PeopleView.swift").read_text(encoding="utf-8") + (NATIVE / "PeopleModels.swift").read_text(encoding="utf-8")
        for needle in [
            "peopleList", "person(id:", "trend", "dimensions", "看聊天记录",
            "人物印象", "重新生成人物印象", "加载更多", "关系备注", "更新统计",
            "添加人物", "搜索人物", "sort",
        ]:
            self.assertIn(needle, text, f"missing People M2 marker: {needle}")
        # Only the people library is shipped; no graph/cluster/scatter views.
        for banned in ["cytoscape", "关系网", "散点图", "圈子"]:
            self.assertNotIn(banned, text, f"out-of-scope People UI marker: {banned}")
        self.assertIn("import Charts", text)

    def test_push_tabs_confirmation_and_wizard(self) -> None:
        text = (NATIVE / "PushView.swift").read_text(encoding="utf-8")
        sheets = (NATIVE / "PushSheets.swift").read_text(encoding="utf-8")
        models = (NATIVE / "PushModels.swift").read_text(encoding="utf-8")
        self.assertIn("case tasks, llm, bark, history", models)
        for marker in ["现在推送一次", "删除这个推送任务", "生成摘要预览", "再发送一次"]:
            self.assertIn(marker, text)
        for marker in ["沿用主线路", "读取可用模型", "服务地址", "测试此线路", "解析链接", "保存任务", "还差一点"]:
            self.assertIn(marker, sheets, f"missing Push M2 marker: {marker}")
        for marker in ["选择", "搜索会话", "推送时间", "免打扰", "watch_keywords", '"since_last"', '"hours"', '"days"']:
            self.assertIn(marker, sheets + text, f"missing wizard marker: {marker}")
        self.assertNotIn('"recent"', sheets, "wizard window mode must use backend modes since_last/hours/days")

    def test_settings_full_sections_and_mcp_config(self) -> None:
        view = (NATIVE / "StatusView.swift").read_text(encoding="utf-8")
        model = (NATIVE / "StatusModels.swift").read_text(encoding="utf-8")
        for marker in [
            "运行状态", "重新检查", "复制诊断信息", "查看运行日志", "打开数据文件夹",
            "图片与文件", "最近错误", "外观", "搜索与隐私", "最近回看", "清空",
            "给 AI 助手用（MCP）", "复制 MCP 配置", "日志与关于", "重新打开欢迎向导",
            "关于 Treemoir", "技术详情",
        ]:
            self.assertIn(marker, view, f"missing Settings marker: {marker}")
        self.assertIn("configJson", model)
        self.assertIn("diagnosticsText", model)

    def test_welcome_blocked_and_no_data_copy(self) -> None:
        view = (NATIVE / "WelcomeWizardView.swift").read_text(encoding="utf-8")
        for marker in [
            "stageCode != \"organizing\" && stageCode != \"ready\"",
            "整理还没开始。按上面的提示处理好后，再回到这里；也可以先去看看界面。",
            "先看看界面，准备好再回来",
            "整理好了，开始找吧",
            "开始搜索",
            "先看看界面",
            "没有密钥也可以先用已有索引",
        ]:
            self.assertIn(marker, view, f"missing Welcome marker: {marker}")
        app_state = (NATIVE / "AppState.swift").read_text(encoding="utf-8")
        self.assertIn('skipped ? "native-skip" : "native"', app_state)

    def test_native_and_native_skip_write_onboarding_json(self) -> None:
        for skipped, via, expected in [
            (False, "native", False),
            (True, "native-skip", True),
        ]:
            home = Path(tempfile.mkdtemp(prefix="treemoir-m2-onboarding-"))
            try:
                state = webui._write_onboarding({"skipped": skipped, "via": via}, home)
                self.assertTrue(state["done"])
                self.assertEqual(state["skipped"], expected)
                self.assertEqual(state["via"], via)
                path = home / "onboarding.json"
                self.assertTrue(path.is_file())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                got = webui._read_onboarding(home)
                self.assertTrue(got["done"])
                self.assertEqual(got["via"], via)
            finally:
                shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
