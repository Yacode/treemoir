from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))


HARNESS = r'''
import Darwin
import Foundation

@MainActor
final class Runner {
    let home: URL
    let resources: URL
    let controller: SupervisorController
    init(home: URL, resources: URL) {
        self.home = home
        self.resources = resources
        self.controller = SupervisorController(homeURL: home, resourcesURL: resources)
    }

    func request(_ path: String, token: String? = nil) async -> (Int, Data) {
        guard let url = URL(string: "http://127.0.0.1:\(controller.readRuntime().port ?? 0)\(path)") else {
            return (0, Data())
        }
        var req = URLRequest(url: url)
        req.timeoutInterval = 20
        if let token {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
            req.setValue(token, forHTTPHeaderField: "X-WCA-Token")
            req.setValue("1", forHTTPHeaderField: "X-WCA-Request")
        }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            return ((resp as? HTTPURLResponse)?.statusCode ?? 0, data)
        } catch {
            return (-1, Data(error.localizedDescription.utf8))
        }
    }

    func run() async -> Int32 {
        guard await controller.startOwned() else {
            print("FAIL start: \(controller.lastError ?? "unknown")")
            return 1
        }
        let rt = controller.readRuntime()
        guard rt.ready, let port = rt.port, let token = rt.token, let pid = rt.pid, port > 0 else {
            print("FAIL runtime not ready")
            return 1
        }
        guard pid == Int(controller.process?.processIdentifier ?? -1) else {
            print("FAIL runtime pid mismatch")
            return 1
        }
        let health = await request("/api/health", token: token)
        guard health.0 == 200 else {
            print("FAIL health status=\(health.0) body=\(String(data: health.1, encoding: .utf8) ?? "")")
            return 1
        }
        let bootstrap = await request("/api/bootstrap", token: token)
        guard bootstrap.0 == 200,
              let bootObj = try? JSONSerialization.jsonObject(with: bootstrap.1) as? [String: Any],
              bootObj["api_version"] != nil else {
            print("FAIL bootstrap status=\(bootstrap.0) body=\(String(data: bootstrap.1, encoding: .utf8)?.prefix(300) ?? "")")
            return 1
        }
        let search = await request("/api/search?q=selftest&mode=fts&page=0&limit=5", token: token)
        guard search.0 == 200,
              let searchObj = try? JSONSerialization.jsonObject(with: search.1) as? [String: Any],
              searchObj["items"] is [Any] else {
            print("FAIL search status=\(search.0) body=\(String(data: search.1, encoding: .utf8)?.prefix(300) ?? "")")
            return 1
        }
        let unauth = await request("/api/bootstrap")
        guard unauth.0 == 401 else {
            print("FAIL header auth not enforced status=\(unauth.0)")
            return 1
        }
        let logs = home.appendingPathComponent("logs/supervisor.log")
        guard FileManager.default.fileExists(atPath: logs.path) else {
            print("FAIL supervisor.log missing")
            return 1
        }
        // Graceful stop must take down the owned supervisor process.
        controller.stopOwned()
        try? await Task.sleep(nanoseconds: 900_000_000)
        guard !controller.isProcessAlive(pid) else {
            print("FAIL owned supervisor still alive pid=\(pid)")
            return 1
        }
        // Restart recovery: same temp home, new runtime token/port allowed.
        guard await controller.startOwned() else {
            print("FAIL restart: \(controller.lastError ?? "unknown")")
            return 1
        }
        let rt2 = controller.readRuntime()
        guard rt2.ready, let token2 = rt2.token, rt2.port != nil else {
            print("FAIL restart runtime not ready")
            return 1
        }
        let health2 = await request("/api/health", token: token2)
        guard health2.0 == 200 else {
            print("FAIL health after restart status=\(health2.0)")
            return 1
        }
        controller.stopOwned()
        try? await Task.sleep(nanoseconds: 500_000_000)
        print("SELFTEST_OK health=200 bootstrap=200 search=200 unauth=401 restart=ok")
        return 0
    }
}

let homePath = CommandLine.arguments[1]
let resourcesPath = CommandLine.arguments[2]
Task { @MainActor in
    let home = URL(fileURLWithPath: homePath, isDirectory: true)
    let resources = URL(fileURLWithPath: resourcesPath, isDirectory: true)
    let runner = Runner(home: home, resources: resources)
    let code = await runner.run()
    exit(code)
}
dispatchMain()
'''


class SupervisorLifecycleTests(unittest.TestCase):
    def test_static_supervisor_and_header_auth_wiring(self) -> None:
        ctrl = (ROOT / "native/Sources/Treemoir/SupervisorController.swift").read_text(encoding="utf-8")
        for needle in [
            "startOwned()", "stopOwned()", "WECHAT_INDEX_PARENT_PID",
            "WECHAT_INDEX_HOME", "TREEMOIR_HOME", "HF_HUB_OFFLINE",
            "runtime.json", "TREEMOIR_SUPERVISOR_AUTOSTART", "onUnexpectedExit",
        ]:
            self.assertIn(needle, ctrl)
        api = (ROOT / "native/Sources/Treemoir/APIClient.swift").read_text(encoding="utf-8")
        self.assertIn("legacyCompatEnabled = false", api)
        self.assertIn("legacyCompatIsEnabled()", api)
        self.assertIn("func enableLegacyCompat()", api)
        app = (ROOT / "native/Sources/Treemoir/AppState.swift").read_text(encoding="utf-8")
        self.assertIn("TREEMOIR_LEGACY_API_COMPAT", app)
        self.assertIn("prepareBackend()", app)
        self.assertIn("shutdownForTermination()", app)
        # Owned supervisor crashes must not auto-restart; UI shows status and user retries manually.
        self.assertNotIn("scheduleSupervisorRestart", app)
        self.assertNotIn("supervisorRestartTask", app)
        self.assertNotIn("supervisorRestartAttempts", app)
        app_delegate = (ROOT / "native/Sources/Treemoir/TreemoirApp.swift").read_text(encoding="utf-8")
        self.assertIn("applicationWillTerminate", app_delegate)
        self.assertIn("appState?.shutdownForTermination()", app_delegate)

    def test_native_supervisor_start_search_stop_restart_headless(self) -> None:
        swiftc = shutil.which("swiftc")
        resources_ok = (ROOT / "engine/appsupport/supervisor.py").is_file() and os.access(
            ROOT / "runtime/python/bin/python3", os.X_OK
        )
        if not swiftc or not resources_ok:
            self.skipTest("swiftc or bundled runtime resources unavailable")
        tmp = Path(tempfile.mkdtemp(prefix="treemoir-m3-supervisor-"))
        try:
            harness = tmp / "main.swift"
            harness.write_text(HARNESS, encoding="utf-8")
            binary = tmp / "harness"
            comp = subprocess.run(
                [
                    swiftc, "-O",
                    str(ROOT / "native/Sources/Treemoir/SupervisorController.swift"),
                    str(harness), "-o", str(binary),
                ],
                capture_output=True, text=True, timeout=120,
            )
            if comp.returncode != 0:
                self.fail(f"swiftc harness failed:\n{comp.stdout}\n{comp.stderr}")
            home = tmp / "home"
            home.mkdir(mode=0o700)
            env = dict(os.environ)
            env.update({
                "TREEMOIR_HOME": str(home),
                "WECHAT_INDEX_HOME": str(home),
                "WECHAT_INDEX_WECHAT_DATA_ROOT": str(tmp / "no-wechat-data"),
                "WECHAT_INDEX_WECHAT_APP": str(tmp / "no-wechat.app"),
                "WECHAT_INDEX_NO_WATCH": "1",
                "WECHAT_INDEX_NO_MEDIA": "1",
                "WECHAT_INDEX_NO_PUSH": "1",
                "WECHAT_INDEX_AUTO_EMBED": "0",
                "TREEMOIR_RESOURCES_DIR": str(ROOT),
                "TREEMOIR_SUPERVISOR_START_TIMEOUT": "35",
                "PYTHONDONTWRITEBYTECODE": "1",
            })
            for key in ("TREEMOIR_LEGACY_KEYCHAIN_SERVICES", "TREEMOIR_DISABLE_LEGACY_COOKIE_HANDSHAKE"):
                env.pop(key, None)
            res = subprocess.run([str(binary), str(home), str(ROOT)], env=env,
                                 capture_output=True, text=True, timeout=120)
            if res.returncode != 0 or "SELFTEST_OK" not in res.stdout:
                log = home / "logs/supervisor.log"
                tail = log.read_text(encoding="utf-8", errors="replace")[-2500:] if log.exists() else "(no supervisor.log)"
                extras = []
                for name in ("searchd.log", "search_service.log", "web.log"):
                    lp = home / "logs" / name
                    if lp.exists():
                        extras.append(f"--- {name} ---\n{lp.read_text(encoding='utf-8', errors='replace')[-1500:]}")
                self.fail(
                    f"headless supervisor selftest failed rc={res.returncode}\n"
                    f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}\nlog:\n{tail}\n" + "\n".join(extras)
                )
            self.assertIn("health=200 bootstrap=200 search=200 unauth=401 restart=ok", res.stdout)
            rtp = home / "runtime.json"
            self.assertTrue(rtp.is_file())
            self.assertEqual(rtp.stat().st_mode & 0o777, 0o600)
            self.assertTrue((home / "logs/supervisor.log").is_file())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
