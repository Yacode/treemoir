from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import webui  # noqa: E402

TOKEN = "test-native-token-v6"


class _StubBackend:
    kind = "stub"

    def health(self) -> dict:
        return {"ok": True, "api_version": "1", "backend": "stub"}


class NativeHeaderAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="wca-native-auth-")
        cls.env = mock.patch.dict(os.environ, {"WECHAT_INDEX_HOME": cls.tmp.name})
        cls.env.start()
        cls.token_patch = mock.patch.object(webui, "AUTH_TOKEN", TOKEN)
        cls.token_patch.start()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webui.WebHandler)
        cls.httpd.daemon_threads = True
        cls.httpd.backend = _StubBackend()
        cls.port = int(cls.httpd.server_address[1])
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.token_patch.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def _request(self, method: str, path: str, headers: dict | None = None, body: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            res = conn.getresponse()
            raw = res.read()
            return res.status, dict(res.getheaders()), raw
        finally:
            conn.close()

    def test_api_requires_auth(self) -> None:
        status, _, raw = self._request("GET", "/api/health")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw)["error"], "unauthenticated")

    def test_api_accepts_bearer_header(self) -> None:
        status, _, raw = self._request("GET", "/api/health", {"Authorization": "Bearer " + TOKEN})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])

    def test_api_accepts_x_wca_token_header(self) -> None:
        status, _, raw = self._request("GET", "/api/health", {"X-WCA-Token": TOKEN})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])

    def test_wrong_header_token_rejected(self) -> None:
        status, _, _ = self._request("GET", "/api/health", {"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)
        status, _, _ = self._request("GET", "/api/health", {"X-WCA-Token": "wrong"})
        self.assertEqual(status, 401)

    def test_header_auth_does_not_unlock_static_pages(self) -> None:
        # Native header auth is API-only; it must never act as a web login.
        status, _, _ = self._request("GET", "/", {"Authorization": "Bearer " + TOKEN})
        self.assertEqual(status, 401)
        status, _, _ = self._request("GET", "/app.js", {"X-WCA-Token": TOKEN})
        self.assertEqual(status, 401)

    def test_web_token_cookie_flow_still_works(self) -> None:
        status, headers, _ = self._request("GET", "/?token=" + TOKEN)
        self.assertEqual(status, 302)
        set_cookie = headers.get("Set-Cookie", "")
        self.assertIn("wca_session=", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        cookie = set_cookie.split(";", 1)[0]
        status, _, raw = self._request("GET", "/api/health", {"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])
        # V6 is native-only: the legacy web UI is not shipped or served.
        status, _, _ = self._request("GET", "/", {"Cookie": cookie})
        self.assertEqual(status, 404)
        status, _, _ = self._request("GET", "/app.js", {"Cookie": cookie})
        self.assertEqual(status, 404)

    def test_post_with_native_header_skips_csrf_but_cookie_still_needs_it(self) -> None:
        status, _, _ = self._request(
            "POST", "/api/welcome/complete",
            {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"}, "{}")
        self.assertEqual(status, 200)
        status, headers, _ = self._request("GET", "/?token=" + TOKEN)
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        status, _, raw = self._request(
            "POST", "/api/welcome/complete",
            {"Cookie": cookie, "Content-Type": "application/json"}, "{}")
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "csrf_rejected")
        status, _, _ = self._request(
            "POST", "/api/welcome/complete",
            {"Cookie": cookie, "X-WCA-Request": "1", "Content-Type": "application/json"}, "{}")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
