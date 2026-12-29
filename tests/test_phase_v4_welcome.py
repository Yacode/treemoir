from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import __version__, webui  # noqa: E402


class PhaseV4WelcomeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="w4welcome-"))
        self._old_home = os.environ.get("WECHAT_INDEX_HOME")
        os.environ["WECHAT_INDEX_HOME"] = str(self.home)

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("WECHAT_INDEX_HOME", None)
        else:
            os.environ["WECHAT_INDEX_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    def _runtime(self, **overrides) -> None:
        rt = {
            "ready": True,
            "port": 12345,
            "setup": {
                "error": "NO_ACCOUNTS", "tccDenied": False, "dataRootExists": True,
                "assetsExists": False, "accounts": [], "accountId": "",
            },
            "wechatVersion": {"detected": True, "version": "4.2.0", "build": "270416",
                              "status": "supported", "supported": True},
            "index": {"messagesTotal": 0, "coveragePct": None, "chunks": 0, "pending": 0},
            "web": {"status": "running"}, "watch": {"status": "disabled"},
            "search": {"status": "running"}, "vectorSearch": {"status": "running"},
            "push": {"status": "running"}, "media": {"status": "idle"},
        }
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(rt.get(key), dict):
                rt[key].update(value)
            else:
                rt[key] = value
        (self.home / "runtime.json").write_text(json.dumps(rt), encoding="utf-8")

    def test_version_and_legacy_web_removed(self) -> None:
        self.assertEqual(__version__, "3.0.1")
        self.assertEqual(webui.STATIC_ROUTES, {})
        self.assertFalse((ROOT / "engine/src/wca/web").exists())

    def test_onboarding_write_and_read(self) -> None:
        self.assertFalse(webui._read_onboarding(self.home)["done"])
        state = webui._write_onboarding({"skipped": True, "via": "test"}, self.home)
        self.assertTrue(state["done"])
        self.assertTrue(state["skipped"])
        path = self.home / "onboarding.json"
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        got = webui._read_onboarding(self.home)
        self.assertTrue(got["done"])
        self.assertEqual(got["via"], "test")
        self.assertEqual(got["version"], "3.0.1")

    def test_clean_home_checks_and_stage(self) -> None:
        self._runtime(wechatVersion={"detected": False, "version": "", "build": "",
                                     "status": "not_installed", "supported": False})
        with mock.patch.object(webui, "_find_component", return_value="/dummy"):
            w = webui._welcome_status()
        self.assertEqual(w["version"], "3.0.1")
        by_id = {c["id"]: c for c in w["checks"]}
        self.assertEqual(by_id["wechat"]["status"], "action")
        self.assertEqual(by_id["wechat"]["label"], "未检测到微信")
        self.assertEqual(by_id["permission"]["status"], "skip")
        self.assertEqual(by_id["permission"]["label"], "装好微信并登录后再检查")
        self.assertEqual(by_id["key"]["status"], "skip")
        self.assertEqual(by_id["components"]["status"], "ok")
        self.assertEqual(by_id["components"]["label"], "搜索、图片文字识别、本机模型与同步组件都已就绪")
        self.assertEqual(by_id["index"]["status"], "skip")
        self.assertEqual(w["stage"]["code"], "blocked")
        self.assertEqual(w["key"]["status"], "skip")

    def test_permission_denied_check_and_stage(self) -> None:
        self._runtime(setup={"tccDenied": True, "error": "DATA_ACCESS_DENIED"})
        w = webui._welcome_status()
        by_id = {c["id"]: c for c in w["checks"]}
        self.assertEqual(by_id["permission"]["status"], "action")
        self.assertEqual(by_id["permission"]["action"], "open_permission")
        self.assertTrue(w["permission"]["tcc_denied"])
        self.assertEqual(w["stage"]["code"], "blocked")
        self.assertEqual(w["stage"]["action"], "open_permission")

    def test_missing_and_present_key(self) -> None:
        self._runtime(setup={"accounts": ["wxid_demo"], "accountId": "wxid_demo"})
        with mock.patch.object(webui, "_keychain_key_status", return_value={"has_key": False, "service": "svc", "account": "wxid_demo"}):
            w = webui._welcome_status()
            key = {c["id"]: c for c in w["checks"]}["key"]
            self.assertEqual(key["status"], "action")
            self.assertEqual(key["action"], "import_key")
            self.assertEqual(w["key"]["status"], "missing")
        with mock.patch.object(webui, "_keychain_key_status", return_value={"has_key": True, "service": "svc", "account": "wxid_demo"}):
            w = webui._welcome_status()
            key = {c["id"]: c for c in w["checks"]}["key"]
            self.assertEqual(key["status"], "ok")
            self.assertEqual(w["key"]["status"], "ready")

    def test_existing_index_is_ready_even_with_no_accounts(self) -> None:
        self._runtime(
            setup={"error": "NO_ACCOUNTS", "assetsExists": True},
            index={"messagesTotal": 2067915, "coveragePct": 80.59, "chunks": 460271, "pending": 0},
        )
        w = webui._welcome_status()
        by_id = {c["id"]: c for c in w["checks"]}
        self.assertEqual(by_id["permission"]["status"], "ok")
        self.assertEqual(by_id["index"]["status"], "ok")
        self.assertEqual(w["stage"]["code"], "ready")
        self.assertEqual(w["index"]["messages_total"], 2067915)
        with mock.patch.object(webui, "_keychain_key_status", return_value={"has_key": False, "service": "svc", "account": "a"}):
            self._runtime(setup={"error": "NO_ACCOUNTS", "assetsExists": True, "accounts": ["a"], "accountId": "a"},
                          index={"messagesTotal": 10, "coveragePct": 50, "chunks": 2, "pending": 1})
            w2 = webui._welcome_status()
            self.assertEqual(w2["stage"]["code"], "organizing")

    def test_trigger_supervisor_flag(self) -> None:
        def consume() -> None:
            time.sleep(0.15)
            try:
                (self.home / ".recheck").unlink()
            except OSError:
                pass
        t = threading.Thread(target=consume)
        t.start()
        self.assertTrue(webui._trigger_supervisor_flag(self.home, ".recheck", wait_s=1.0))
        t.join()
        self.assertFalse(webui._trigger_supervisor_flag(self.home, ".recheck", wait_s=0.25))
        (self.home / ".recheck").unlink(missing_ok=True)

    def test_complete_api_persists_onboarding(self) -> None:
        self._runtime()
        # Call the handler-level write through the same helper used by the API.
        state = webui._write_onboarding({"skipped": False, "via": "wizard"}, self.home)
        self.assertFalse(state["skipped"])
        w = webui._welcome_status()
        self.assertTrue(w["onboarding"]["done"])


if __name__ == "__main__":
    unittest.main()
