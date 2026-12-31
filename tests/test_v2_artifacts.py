import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_v2_artifacts.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("check_v2_artifacts", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CheckV2ArtifactsTest(unittest.TestCase):
    def test_repo_passes_all_checks(self):
        mod = _load_mod()
        report = mod.run_checks(ROOT)
        failed = [c for c in report["checks"] if not c["ok"]]
        self.assertEqual(failed, [], f"failed checks: {failed}")
        self.assertTrue(report["ok"])
        self.assertEqual(report["counts"]["checks"], 15)
        ids = {c["id"] for c in report["checks"]}
        for cid in (
            "license-and-notice",
            "dual-engine-capabilities",
            "rule-pack",
            "distribution-templates",
            "manifest-videos",
            "rules-market",
            "write-executor",
            "signoff-pack",
            "selection-audit",
            "local-bridge",
            "extension-package",
        ):
            self.assertIn(cid, ids)

    def test_missing_license_and_distribution_detected(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = mod.run_checks(root)
            by_id = {c["id"]: c for c in report["checks"]}
            self.assertFalse(report["ok"])
            self.assertFalse(by_id["license-and-notice"]["ok"])
            self.assertFalse(by_id["distribution-templates"]["ok"])
            self.assertFalse(by_id["rule-pack"]["ok"])
            self.assertFalse(by_id["docs-index"]["ok"])

    def test_cloud_rollback_claim_is_rejected(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base = root / "templates" / "dual-engine"
            base.mkdir(parents=True)
            for name in ("engine-capabilities.yaml", "audit-summary.schema.json", "reconcile-report.md"):
                src = ROOT / "templates" / "dual-engine" / name
                (base / name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            caps_path = base / "engine-capabilities.yaml"
            caps_path.write_text(
                caps_path.read_text(encoding="utf-8").replace("byte_rollback: false", "byte_rollback: true"),
                encoding="utf-8",
            )
            check = mod._check_dual_engine(root)
            self.assertFalse(check["ok"])
            self.assertIn("cloud.byte_rollback must be false", check["detail"])

    def test_v21_checks_detect_missing_scripts(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            signoff = mod._check_signoff_pack(root)
            selection = mod._check_selection_audit(root)
            bridge = mod._check_local_bridge(root)
            extension = mod._check_extension_package(root)
            self.assertFalse(signoff["ok"])
            self.assertIn("signoff_pack.py missing", signoff["detail"])
            self.assertFalse(selection["ok"])
            self.assertIn("cloud_selection_audit.py missing", selection["detail"])
            self.assertFalse(bridge["ok"])
            self.assertIn("delta_local_bridge.py missing", bridge["detail"])
            self.assertFalse(extension["ok"])
            self.assertIn("extension.json missing", extension["detail"])

    def test_tampered_market_index_is_detected(self):
        mod = _load_mod()
        import json
        import shutil

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            market = root / "templates" / "rules" / "market"
            official = root / "templates" / "rules" / "official"
            market.mkdir(parents=True)
            official.mkdir(parents=True)
            shutil.copy2(ROOT / "templates" / "rules" / "market" / "index.json", market / "index.json")
            shutil.copy2(
                ROOT / "templates" / "rules" / "official" / "delta-cloud-core.yaml",
                official / "delta-cloud-core.yaml",
            )
            (root / "docs").mkdir()
            shutil.copy2(ROOT / "docs" / "rules-market.html", root / "docs" / "rules-market.html")
            (root / "scripts").mkdir()
            shutil.copy2(ROOT / "scripts" / "rule_market.py", root / "scripts" / "rule_market.py")
            index = json.loads((market / "index.json").read_text(encoding="utf-8"))
            index["packs"][0]["sha256"] = "0" * 64
            (market / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
            check = mod._check_rules_market(root)
            self.assertFalse(check["ok"])
            self.assertIn("sha256 mismatch", check["detail"])

    def test_forbidden_phrase_and_bad_manifest_sha_detected(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dist = root / "templates" / "distribution"
            dist.mkdir(parents=True)
            for name in (
                "release-notes-v2.md",
                "submission-update.md",
                "community-post.md",
                "rule-pack-proposal.md",
                "media-kit.md",
            ):
                src = ROOT / "templates" / "distribution" / name
                (dist / name).write_text(src.read_text(encoding="utf-8") + "\n" + "x" * 200, encoding="utf-8")
            (dist / "community-post.md").write_text(
                (dist / "community-post.md").read_text(encoding="utf-8") + "\n本条支持云端事务\n", encoding="utf-8"
            )
            check = mod._check_distribution(root)
            self.assertFalse(check["ok"])
            self.assertIn("forbidden claim", check["detail"])
            manifest = root / "docs" / "release-manifest.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{"videos":[{"file":"a.mp4","sha256":"BAD","uploaded":false}]}', encoding="utf-8")
            mcheck = mod._check_manifest_videos(root)
            self.assertFalse(mcheck["ok"])
            self.assertIn("bad sha256", mcheck["detail"])


if __name__ == "__main__":
    unittest.main()
