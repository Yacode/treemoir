from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
sys.path.insert(0, str(ROOT / "engine/appsupport"))

from wca import wechat_version as wv  # noqa: E402

APP_ENV_KEYS = (
    "WECHAT_INDEX_WECHAT_APP",
    "WCA_WECHAT_APP",
    "WECHAT_INDEX_WECHAT_DATA_ROOT",
    "WECHAT_INDEX_HOME",
)


def make_app(root: Path, version: object = "4.1.15", build: object = "270416", *,
             raw_plist: bytes | None = None, write_version: bool = True,
             write_build: bool = True) -> Path:
    app = root / "WeChat.app"
    contents = app / "Contents"
    contents.mkdir(parents=True, exist_ok=True)
    plist_path = contents / "Info.plist"
    if raw_plist is not None:
        plist_path.write_bytes(raw_plist)
        return app
    data: dict[str, object] = {"CFBundleName": "WeChat"}
    if write_version:
        data["CFBundleShortVersionString"] = version
    if write_build:
        data["CFBundleVersion"] = build
    with plist_path.open("wb") as fh:
        plistlib.dump(data, fh)
    return app


class WeChatVersionPolicyTests(unittest.TestCase):
    def test_parse_version_numeric(self) -> None:
        self.assertEqual(wv.parse_version("4.1.11"), (4, 1, 11))
        self.assertEqual(wv.parse_version("4.2.0"), (4, 2, 0))
        self.assertEqual(wv.parse_version(" 4.1.15.1 "), (4, 1, 15, 1))
        self.assertEqual(wv.parse_version("4.2"), (4, 2))

    def test_parse_version_rejects_non_numeric_and_garbage(self) -> None:
        for bad in (None, "", " ", "4.2.x", "4.2.0-beta", "v4.2.0", "abc", "4..2", "4.2.0.0.0"):
            self.assertIsNone(wv.parse_version(bad), repr(bad))
        self.assertIsNone(wv.parse_version(420))
        # Surrounding whitespace is normalised by parse_version.
        self.assertEqual(wv.parse_version("4.2.0 "), (4, 2, 0))

    def test_compare_versions(self) -> None:
        self.assertEqual(wv.compare_versions("4.1.9", "4.1.11"), -1)
        self.assertEqual(wv.compare_versions("4.1.15", "4.1.11"), 1)
        self.assertEqual(wv.compare_versions("4.2.0", "4.2"), 0)
        self.assertIsNone(wv.compare_versions("garbage", "4.2.0"))

    def test_policy_verified_range(self) -> None:
        for version in ("4.1.11", "4.1.12", "4.1.13", "4.1.14", "4.1.15"):
            info = wv.evaluate_policy(version, "270416")
            self.assertTrue(info["supported"], version)
            self.assertEqual(info["status"], "supported", version)
            self.assertEqual(info["code"], "WECHAT_VERSION_VERIFIED", version)

    def test_policy_old_versions_unsupported(self) -> None:
        for version in ("4.1.9", "4.1.10", "4.0.9", "3.9.0"):
            info = wv.evaluate_policy(version, "1")
            self.assertFalse(info["supported"], version)
            self.assertEqual(info["status"], "unsupported", version)
            self.assertEqual(info["code"], "WECHAT_VERSION_UNSUPPORTED", version)
            self.assertTrue(info["guidance"])

    def test_policy_420_verified_by_readonly_hmac_decision(self) -> None:
        info = wv.evaluate_policy("4.2.0", "270416")
        self.assertTrue(info["supported"])
        self.assertEqual(info["status"], "supported")
        # 4.2 (no patch component) normalises to the same exact verified version.
        self.assertTrue(wv.evaluate_policy("4.2", "270416")["supported"])

    def test_policy_unknown_newer_versions_unverified(self) -> None:
        for version in ("4.1.16", "4.2.1", "4.3.0", "5.0.0"):
            info = wv.evaluate_policy(version, "1")
            self.assertFalse(info["supported"], version)
            self.assertEqual(info["status"], "unverified", version)
            self.assertEqual(info["code"], "WECHAT_VERSION_UNVERIFIED", version)
            self.assertTrue(info["guidance"])

    def test_policy_garbage_version_blocked(self) -> None:
        info = wv.evaluate_policy("4.2.x", "1")
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "detect_failed")
        self.assertEqual(info["code"], "WECHAT_VERSION_INVALID")


class WeChatVersionDetectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wx-version-test-"))
        self._saved_env = {k: os.environ.pop(k) for k in APP_ENV_KEYS if k in os.environ}
        self._saved_pythonpath = os.environ.get("PYTHONPATH")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in APP_ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(self._saved_env)
        if self._saved_pythonpath is not None:
            os.environ["PYTHONPATH"] = self._saved_pythonpath
        else:
            os.environ.pop("PYTHONPATH", None)

    def test_detect_supported_version_and_build(self) -> None:
        app = make_app(self.tmp, "4.1.15", "270416")
        info = wv.detect_wechat_version(app)
        self.assertTrue(info["ok"])
        self.assertTrue(info["detected"])
        self.assertTrue(info["supported"])
        self.assertEqual(info["status"], "supported")
        self.assertEqual(info["version"], "4.1.15")
        self.assertEqual(info["build"], "270416")
        self.assertEqual(info["appPath"], str(app))
        self.assertTrue(info["checkedAt"])
        self.assertEqual(info["policy"]["verifiedRange"], ["4.1.11", "4.1.15"])
        self.assertIn("4.2.0", info["policy"]["verifiedExact"])

    def test_detect_420_supported(self) -> None:
        app = make_app(self.tmp, "4.2.0", "270416")
        info = wv.detect_wechat_version(app)
        self.assertTrue(info["supported"])
        self.assertEqual(info["version"], "4.2.0")
        self.assertEqual(info["build"], "270416")

    def test_detect_unverified_and_unsupported(self) -> None:
        app = make_app(self.tmp, "4.3.0", "300000")
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "unverified")
        self.assertEqual(info["code"], "WECHAT_VERSION_UNVERIFIED")
        self.assertIn("4.3.0", info["guidance"])

        make_app(self.tmp, "4.1.9", "1")
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "unsupported")
        self.assertEqual(info["code"], "WECHAT_VERSION_UNSUPPORTED")

    def test_detect_missing_app(self) -> None:
        info = wv.detect_wechat_version(self.tmp / "does-not-exist.app")
        self.assertFalse(info["ok"])
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "not_installed")
        self.assertEqual(info["code"], "WECHAT_NOT_FOUND")
        self.assertIsNone(info["version"])

    def test_detect_missing_plist(self) -> None:
        app = self.tmp / "WeChat.app"
        (app / "Contents").mkdir(parents=True)
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "detect_failed")
        self.assertEqual(info["code"], "WECHAT_PLIST_UNREADABLE")

    def test_detect_corrupt_plist(self) -> None:
        app = make_app(self.tmp, raw_plist=b"not a plist at all")
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "detect_failed")
        self.assertEqual(info["code"], "WECHAT_PLIST_UNREADABLE")

    def test_detect_non_numeric_version(self) -> None:
        app = make_app(self.tmp, "4.2.x", "270416")
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["status"], "detect_failed")
        self.assertEqual(info["code"], "WECHAT_VERSION_INVALID")
        self.assertIsNone(info["version"])

    def test_detect_missing_or_non_numeric_build(self) -> None:
        app = make_app(self.tmp, "4.2.0", write_build=False)
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["code"], "WECHAT_BUILD_INVALID")

        app = make_app(self.tmp, "4.2.0", "build-xyz")
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["code"], "WECHAT_BUILD_INVALID")

    def test_detect_missing_version_key(self) -> None:
        app = make_app(self.tmp, write_version=False)
        info = wv.detect_wechat_version(app)
        self.assertFalse(info["supported"])
        self.assertEqual(info["code"], "WECHAT_VERSION_INVALID")

    def test_app_path_override_precedence(self) -> None:
        env_app = make_app(self.tmp / "env", "4.1.12", "111")
        explicit_app = make_app(self.tmp / "explicit", "4.1.14", "222")
        with mock.patch.dict(os.environ, {"WECHAT_INDEX_WECHAT_APP": str(env_app)}):
            self.assertEqual(wv.detect_wechat_version()["version"], "4.1.12")
            info = wv.detect_wechat_version(app_path=explicit_app,
                                            configured_app_path="/nonexistent")
            self.assertEqual(info["version"], "4.1.14")
            self.assertEqual(info["build"], "222")
        self.assertEqual(wv.resolve_app_path(configured_app_path=str(explicit_app)), explicit_app)

    def test_detection_is_not_cached(self) -> None:
        app = make_app(self.tmp, "4.1.15", "270416")
        first = wv.detect_wechat_version(app)
        self.assertTrue(first["supported"])
        make_app(self.tmp, "4.3.0", "300000")
        second = wv.detect_wechat_version(app)
        self.assertFalse(second["supported"])
        self.assertEqual(second["status"], "unverified")
        self.assertEqual(second["version"], "4.3.0")

    def test_cli_subcommand_supported_and_blocked(self) -> None:
        supported_app = make_app(self.tmp / "ok", "4.2.0", "270416")
        blocked_app = make_app(self.tmp / "new", "4.3.0", "300000")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "engine/src")
        env.pop("WCA_CONFIG", None)
        env.pop("WECHAT_INDEX_WECHAT_APP", None)
        env.pop("WCA_WECHAT_APP", None)

        ok = subprocess.run(
            [sys.executable, "-m", "wca", "wechat-version", "--json", "--app", str(supported_app)],
            cwd=str(self.tmp), env=env, capture_output=True, text=True,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        payload = json.loads(ok.stdout)
        self.assertTrue(payload["supported"])
        self.assertEqual(payload["version"], "4.2.0")

        blocked = subprocess.run(
            [sys.executable, "-m", "wca", "wechat-version", "--json", "--app", str(blocked_app)],
            cwd=str(self.tmp), env=env, capture_output=True, text=True,
        )
        self.assertEqual(blocked.returncode, 3, blocked.stderr)
        payload = json.loads(blocked.stdout)
        self.assertFalse(payload["supported"])
        self.assertEqual(payload["status"], "unverified")

    def test_ensure_config_rechecks_version_each_call(self) -> None:
        import common  # engine/appsupport/common.py

        home = self.tmp / "app-home"
        data_root = self.tmp / "wechat_files"
        account = data_root / "wxid_unit_test"
        (account / "db_storage").mkdir(parents=True)
        app = make_app(self.tmp, "4.1.15", "270416")
        env = {
            "WECHAT_INDEX_WECHAT_APP": str(app),
            "WECHAT_INDEX_WECHAT_DATA_ROOT": str(data_root),
        }
        with mock.patch.dict(os.environ, env), mock.patch.object(common, "ensure_model", return_value=None):
            first = common.ensure_config(home)
            self.assertEqual(first["wechatVersion"]["version"], "4.1.15")
            self.assertEqual(first["wechatVersion"]["build"], "270416")
            self.assertTrue(first["wechatVersion"]["supported"])
            self.assertFalse(first["versionBlocked"])
            self.assertEqual(first["accountId"], "wxid_unit_test")

            make_app(self.tmp, "4.3.0", "300000")
            second = common.ensure_config(home)
            self.assertFalse(second["wechatVersion"]["supported"])
            self.assertEqual(second["wechatVersion"]["status"], "unverified")
            self.assertTrue(second["versionBlocked"])

    def test_supervisor_blocks_watch_and_surfaces_version_change(self) -> None:
        import common  # noqa: F401
        import supervisor

        home = self.tmp / "sup-home"
        data_root = self.tmp / "sup-wechat"
        account = data_root / "wxid_sup_test"
        (account / "db_storage").mkdir(parents=True)
        app = make_app(self.tmp / "sup-app", "4.1.15", "270416")
        env = {
            "WECHAT_INDEX_HOME": str(home),
            "WECHAT_INDEX_WECHAT_APP": str(app),
            "WECHAT_INDEX_WECHAT_DATA_ROOT": str(data_root),
        }
        with mock.patch.dict(os.environ, env), mock.patch.object(common, "ensure_model", return_value=None):
            sup = supervisor.Supervisor()
            self.assertTrue(sup._wechat_supported())
            self.assertTrue(sup._can_watch())
            make_app(self.tmp / "sup-app", "4.3.0", "300000")
            sup.refresh_wechat_version(force=True)
            self.assertFalse(sup._wechat_supported())
            self.assertFalse(sup._can_watch())
            self.assertEqual(sup.wechat_version["status"], "unverified")
            self.assertIn("changedFrom", sup.wechat_version)
            self.assertIn("changeWarning", sup.wechat_version)
            sup._write_state(force=True)
            runtime = json.loads((home / "runtime.json").read_text(encoding="utf-8"))
            self.assertEqual(runtime["wechatVersion"]["status"], "unverified")
            self.assertEqual(runtime["watch"]["status"], "version_blocked")
            self.assertEqual(runtime["setup"]["wechatVersion"]["version"], "4.3.0")
            # Unsupported -> still blocked; supported upgrade later also warns.
            make_app(self.tmp / "sup-app", "4.2.0", "270416")
            sup.refresh_wechat_version(force=True)
            self.assertTrue(sup._wechat_supported())
            self.assertEqual(sup.wechat_version["status"], "supported")
            self.assertIn("changedFrom", sup.wechat_version)


if __name__ == "__main__":
    unittest.main()
