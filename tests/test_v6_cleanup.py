from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))

from wca import webui  # noqa: E402


class V6CleanupTests(unittest.TestCase):
    def test_legacy_web_and_graph_modules_removed(self) -> None:
        self.assertFalse((ROOT / "engine/src/wca/web").exists())
        self.assertFalse((ROOT / "engine/src/wca/clusters.py").exists())
        self.assertEqual(webui.STATIC_ROUTES, {})
        people = (ROOT / "engine/src/wca/people.py").read_text(encoding="utf-8")
        for needle in ("/api/people/network", "/api/people/clusters", "compute_contact_clusters", "def network(self"):
            self.assertNotIn(needle, people)
        for name in ("test_cluster_labels.py", "test_cluster_labels.mjs", "test_cluster_semantic.py",
                     "test_phase_v51_removal.py", "bench_cluster_perf.mjs"):
            self.assertFalse((ROOT / "tests" / name).exists(), name)

    def test_reduce_motion_is_wired(self) -> None:
        design = (ROOT / "native/Sources/Treemoir/DesignSystem.swift").read_text(encoding="utf-8")
        self.assertIn("accessibilityDisplayShouldReduceMotion", design)
        self.assertIn("static func anim(", design)
        self.assertIn("Motion.anim(", (ROOT / "native/Sources/Treemoir/SearchView.swift").read_text(encoding="utf-8"))

    def test_people_seed_empty_and_model_metadata_clean(self) -> None:
        data = json.loads((ROOT / "engine/src/wca/people_seed.json").read_text(encoding="utf-8"))
        self.assertEqual(data.get("persons"), [])
        quant_path = ROOT / "engine/models/bge-small-zh-v1.5-int8/QUANT_INFO.json"
        if quant_path.is_file():
            quant = quant_path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", quant)
            self.assertNotIn("wechat" + "-asset", quant)

    def test_build_script_validates_no_web_or_graph_assets(self) -> None:
        text = (ROOT / "scripts/build_native.sh").read_text(encoding="utf-8")
        self.assertIn("rm -rf \"$RES/engine/src/wca/web\"", text)
        self.assertIn("rm -f \"$RES/engine/src/wca/clusters.py\"", text)
        self.assertIn("BAD_ASSET", text)
        self.assertIn("people_seed.json must be empty", text)
        self.assertIn("clusters.py", text)
        self.assertIn("cluster_labels.js", text)
        self.assertIn("cytoscape*.js", text)

    def test_source_tree_sensitive_scan_clean(self) -> None:
        scan = ROOT / "docs/opensource/scan_sensitive.py"
        if not scan.is_file():
            self.skipTest("public export tree does not include the private scanner")
        for target in ("engine/src/wca", "engine/appsupport", "native/Sources"):
            res = subprocess.run(
                [sys.executable, str(scan), str(ROOT / target), "--summary"],
                capture_output=True, text=True, timeout=120,
            )
            if res.returncode != 0:
                self.fail(f"sensitive scan failed for {target}:\n{res.stdout}\n{res.stderr}")
            self.assertIn("findings: 0", res.stdout, f"{target}: {res.stdout}")

    def test_public_export_builds_and_scans_zero(self) -> None:
        script = ROOT / "docs/opensource/build_public_export.py"
        if not script.is_file():
            self.skipTest("public export tree does not include the export builder")
        tmp = Path(tempfile.mkdtemp(prefix="treemoir-public-export-"))
        try:
            out = tmp / "export"
            env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(tmp)}
            res = subprocess.run(
                [sys.executable, str(script), "--source", str(ROOT), "--out", str(out)],
                capture_output=True, text=True, timeout=180, env=env,
            )
            if res.returncode != 0:
                self.fail(f"build_public_export failed:\n{res.stdout}\n{res.stderr}")
            self.assertIn("public export written", res.stdout)
            self.assertTrue((out / ".git").is_dir())
            self.assertFalse((out / "engine/src/wca/web").exists())
            self.assertFalse((out / "engine/src/wca/clusters.py").exists())
            scan = ROOT / "docs/opensource/scan_sensitive.py"
            sc = subprocess.run(
                [sys.executable, str(scan), str(out), "--summary"],
                capture_output=True, text=True, timeout=180,
            )
            if sc.returncode != 0:
                self.fail(f"export sensitive scan failed:\n{sc.stdout}\n{sc.stderr}")
            self.assertIn("findings: 0", sc.stdout, sc.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_built_bundle_has_no_legacy_assets(self) -> None:
        app = ROOT / "dist/Treemoir.app/Contents"
        if not (app / "Info.plist").is_file():
            self.skipTest("dist/Treemoir.app not built in this tree (public export ships no build artifacts)")
        res = app / "Resources/engine/src/wca"
        self.assertFalse((res / "web").exists())
        self.assertFalse((res / "clusters.py").exists())
        seed = json.loads((res / "people_seed.json").read_text(encoding="utf-8"))
        self.assertEqual(seed.get("persons"), [])
        bad = list(res.rglob("cluster_labels.js")) + list(res.rglob("cytoscape*"))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
