from __future__ import annotations

import json
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))

from wca import webui  # noqa: E402
import common  # noqa: E402

MASTER = "ab" * 32
LEGACY_SERVICE = "legacy.example.wechatindex.keys"
NEW_SERVICE = "com.treemoir.keys"


def _fake_security_find_factory(store):
    def runner(cmd, capture_output=False, text=False, timeout=None):
        if "find-generic-password" in cmd:
            service = cmd[cmd.index("-s") + 1]
            if service in store:
                return SimpleNamespace(returncode=0, stdout=store[service], stderr="")
            return SimpleNamespace(returncode=44, stdout="", stderr="not found")
        if "add-generic-password" in cmd:
            service = cmd[cmd.index("-s") + 1]
            payload = cmd[cmd.index("-w") + 1]
            if store.get("_readonly"):
                return SimpleNamespace(returncode=1, stdout="", stderr="denied")
            store.setdefault("_writes", []).append((service, payload))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return runner


class V6NamingAndMigrationTests(unittest.TestCase):
    def test_native_info_plist_identifier_and_version(self) -> None:
        data = plistlib.loads((ROOT / "native/Info.plist").read_bytes())
        self.assertEqual(data["CFBundleIdentifier"], "com.treemoir.app")
        self.assertEqual(data["CFBundleName"], "Treemoir")
        self.assertEqual(data["CFBundleDisplayName"], "Treemoir")
        self.assertEqual(data["CFBundleShortVersionString"], "3.3.4")
        self.assertEqual(data["CFBundleVersion"], "9")
        self.assertEqual(data["LSMinimumSystemVersion"], "14.7")
        self.assertNotIn("LSUIElement", data)

    def test_new_code_has_no_legacy_personal_identifiers(self) -> None:
        forbidden = ["app." + "treemoir.mac", "com." + "ze" + "yu.", "/Users/" + "ze" + "yu"]
        paths = [
            ROOT / "native/Package.swift",
            ROOT / "native/Info.plist",
            ROOT / "native/Sources/Treemoir",
            ROOT / "scripts/build_native.sh",
            ROOT / "tests/test_native_auth.py",
            ROOT / "tests/test_v6_naming.py",
            ROOT / "tests/test_v6_m2.py",
            ROOT / "tests/test_v6_m4.py",
        ]
        for path in paths:
            files = [path] if path.is_file() else [p for p in path.rglob("*.swift")]
            for file in files:
                text = file.read_text(encoding="utf-8")
                for needle in forbidden:
                    self.assertNotIn(needle, text, f"{needle} found in {file.relative_to(ROOT)}")
                if file.suffix == ".swift":
                    self.assertNotIn("WKWebView", text, f"WKWebView found in {file}")
                    self.assertNotIn("WebView(", text, f"WebView found in {file}")

    def test_new_docs_use_treemoir_identifiers(self) -> None:
        for rel in ["docs/versions/v6/plan.md", "docs/versions/v6/m0/report.md", "docs/versions/v6/m1/report.md", "docs/versions/v6/m2/report.md", "docs/versions/v6/m3/report.md", "docs/versions/v6/report.md"]:
            path = ROOT / rel
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            for needle in ["com." + "ze" + "yu.", "app." + "treemoir.mac"]:
                self.assertNotIn(needle, text, f"{needle} found in {rel}")
            self.assertIn("com.treemoir.app", text)

    def test_people_seed_is_empty_in_v6_tree(self) -> None:
        data = json.loads((ROOT / "engine/src/wca/people_seed.json").read_text(encoding="utf-8"))
        self.assertEqual(data.get("persons"), [])
        self.assertEqual(data.get("relationships", []), [])

    def test_build_script_prunes_web_and_real_seed(self) -> None:
        text = (ROOT / "scripts/build_native.sh").read_text(encoding="utf-8")
        self.assertIn('rm -rf "$RES/engine/src/wca/web"', text)
        self.assertIn('rm -f "$RES/engine/src/wca/clusters.py" "$RES/engine/src/wca/people_seed.json"', text)
        self.assertIn("BAD_ASSET", text)
        self.assertIn('grep -q \'"persons": \\[\\]\'', text)
        self.assertIn("com.treemoir.app", text)
        self.assertNotIn("app." + "treemoir.mac", text)
        self.assertNotIn("/Users/" + "ze" + "yu", text)

    def test_mcp_server_name_treemoir_keeps_tools(self) -> None:
        sys.path.insert(0, str(ROOT / "engine/appsupport"))
        mcp = __import__("mcp_server")
        self.assertEqual(mcp.SERVER_INFO["name"], "treemoir")
        tools = mcp.TOOLS or []
        names = [t.get("name") for t in tools]
        for expected in ("wechat_search", "wechat_chats", "wechat_message", "wechat_attachments", "wechat_index_status"):
            self.assertIn(expected, names)

    def test_default_home_resolution_new_legacy_and_env(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="treemoir-home-"))
        try:
            with mock.patch.dict(os.environ, {"HOME": str(tmp)}, clear=False):
                os.environ.pop("TREEMOIR_HOME", None)
                os.environ.pop("WECHAT_INDEX_HOME", None)
                support = tmp / "Library/Application Support"
                new_home, legacy = common.resolve_app_home()
                self.assertEqual(new_home, support / "Treemoir")
                self.assertFalse(legacy)
                legacy_dir = support / "WeChatIndex"
                legacy_dir.mkdir(parents=True)
                (legacy_dir / "runtime.json").write_text("{}", encoding="utf-8")
                home, legacy = common.resolve_app_home()
                self.assertEqual(home, legacy_dir)
                self.assertTrue(legacy)
                new_dir = support / "Treemoir"
                new_dir.mkdir(parents=True)
                (new_dir / "runtime.json").write_text("{}", encoding="utf-8")
                home, legacy = common.resolve_app_home()
                self.assertEqual(home, new_dir)
                self.assertFalse(legacy)
                with mock.patch.dict(os.environ, {"TREEMOIR_HOME": str(tmp / "custom")}):
                    home, legacy = common.resolve_app_home()
                    self.assertEqual(home, tmp / "custom")
                    self.assertFalse(legacy)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_keychain_default_and_legacy_copy(self) -> None:
        self.assertEqual(common.KEYCHAIN_SERVICE, "com.treemoir.keys")
        self.assertEqual(common.PUSH_KEYCHAIN_SERVICE, "com.treemoir.push")
        store = {LEGACY_SERVICE: json.dumps({"master": MASTER})}
        runner = _fake_security_find_factory(store)
        with mock.patch.dict(os.environ, {"TREEMOIR_LEGACY_KEYCHAIN_SERVICES": LEGACY_SERVICE}, clear=False):
            os.environ.pop("TREEMOIR_KEYCHAIN_SERVICE", None)
            res = common.lookup_keychain_payload("wechat-account:demo", runner=runner)
        self.assertTrue(res["found"])
        self.assertEqual(res["service"], LEGACY_SERVICE)
        self.assertEqual(res["target_service"], NEW_SERVICE)
        self.assertTrue(res["migrated"])
        self.assertEqual(res["payload"], json.dumps({"master": MASTER}))
        writes = store.get("_writes", [])
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][0], NEW_SERVICE)
        self.assertIn(LEGACY_SERVICE, store)  # legacy item is never deleted/moved

    def test_keychain_prefers_new_service_without_writing(self) -> None:
        store = {NEW_SERVICE: json.dumps({"master": MASTER}), LEGACY_SERVICE: json.dumps({"master": MASTER})}
        runner = _fake_security_find_factory(store)
        with mock.patch.dict(os.environ, {"TREEMOIR_LEGACY_KEYCHAIN_SERVICES": LEGACY_SERVICE}, clear=False):
            os.environ.pop("TREEMOIR_KEYCHAIN_SERVICE", None)
            res = common.lookup_keychain_payload("wechat-account:demo", runner=runner)
        self.assertTrue(res["found"])
        self.assertEqual(res["service"], NEW_SERVICE)
        self.assertFalse(res["migrated"])
        self.assertNotIn("_writes", store)

    def test_webui_key_status_falls_back_and_copies_to_new_service(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="treemoir-kc-"))
        try:
            (tmp / "paths.json").write_text(json.dumps({"keychainService": LEGACY_SERVICE}), encoding="utf-8")
            store = {LEGACY_SERVICE: json.dumps({"master": MASTER})}
            runner = _fake_security_find_factory(store)
            with mock.patch.dict(os.environ, {"TREEMOIR_LEGACY_KEYCHAIN_SERVICES": ""}, clear=False):
                os.environ.pop("TREEMOIR_LEGACY_KEYCHAIN_SERVICE", None)
                with mock.patch.object(webui.subprocess, "run", side_effect=runner):
                    info = webui._keychain_key_status(tmp, NEW_SERVICE, "demo")
            self.assertTrue(info["has_key"])
            self.assertEqual(info["service"], LEGACY_SERVICE)
            self.assertEqual(info.get("migrated_to"), NEW_SERVICE)
            self.assertNotIn(MASTER, repr(info))
            self.assertEqual(store.get("_writes", [])[0][0], NEW_SERVICE)
            # old item is kept intact
            self.assertIn(LEGACY_SERVICE, store)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_push_keychain_default(self) -> None:
        from wca.push import store as push_store
        self.assertEqual(push_store.KEYCHAIN_SERVICE, "com.treemoir.push")


if __name__ == "__main__":
    unittest.main()
