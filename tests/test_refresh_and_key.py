from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE_CANDIDATES = [
    ROOT / "runtime" / "node" / "bin" / "node",
    Path("/opt/homebrew/bin/node"),
    Path("/usr/local/bin/node"),
]


def _node() -> str | None:
    seen = []
    for cand in NODE_CANDIDATES + ([Path(shutil.which("node"))] if shutil.which("node") else []):
        if cand.is_file() and os.access(cand, os.X_OK) and str(cand) not in seen:
            seen.append(str(cand))
            try:
                proc = subprocess.run([str(cand), "--version"], capture_output=True, text=True, timeout=5)
            except Exception:
                continue
            ver = (proc.stdout or "").strip().lstrip("v").split(".")
            if proc.returncode == 0 and ver and ver[0].isdigit() and int(ver[0]) >= 22:
                return str(cand)
    return None


class RefreshHelperTests(unittest.TestCase):
    def test_snapshot_retry_and_quick_check_node_tests(self) -> None:
        node = _node()
        if node is None:
            self.skipTest("node runtime not available")
        script = ROOT / "tests" / "test_refresh_helpers.mjs"
        proc = subprocess.run(
            [node, str(script)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0,
                         f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("refresh helpers OK", proc.stdout)

    def test_refresh_uses_stamp_retry_and_quick_check(self) -> None:
        src = (ROOT / "engine" / "refresh" / "refresh.mjs").read_text(encoding="utf-8")
        self.assertIn("mtimeNs", src)
        self.assertIn("quickCheck", src)
        self.assertIn("SNAPSHOT_UNSTABLE", src)
        self.assertIn("QUICK_CHECK_FAILED", src)
        self.assertIn("st.ino", src)


if __name__ == "__main__":
    unittest.main()
