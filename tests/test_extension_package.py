import hashlib
import json
import re
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "easyeda-extension"
RELEASE = EXT / "release" / "delta-eco-agent_v0.1.0.eext"


class ExtensionPackageTest(unittest.TestCase):
    def test_manifest_and_exported_menu_handlers(self):
        ext = json.loads((EXT / "extension.json").read_text(encoding="utf-8"))
        self.assertRegex(ext["name"], r"^[a-z0-9_-]{5,30}$")
        self.assertEqual(ext["name"], "delta-eco-agent")
        self.assertRegex(ext["uuid"], r"^[0-9a-f]{32}$")
        self.assertEqual(ext["version"], "0.1.0")
        self.assertEqual(ext["entry"], "./dist/index")
        self.assertEqual(ext["license"], "Apache-2.0")
        src = (EXT / "src" / "index.ts").read_text(encoding="utf-8")
        for page in ("home", "sch"):
            menus = ext["headerMenus"][page]
            group = next(m for m in menus if m["title"] == "Delta")
            fns = [item["registerFn"] for item in group["menuItems"]]
            self.assertEqual(
                set(fns),
                {"deltaPair", "deltaAudit", "deltaFixPreview", "deltaSignoff", "deltaRulesMarket", "deltaAbout"},
            )
            for fn in fns:
                self.assertRegex(src, rf"export (async )?function {fn}\(")
        # extension talks only to the local bridge endpoints with pairing semantics
        self.assertIn("/api/pair", src)
        self.assertIn("/api/action", src)
        self.assertIn("client: 'extension'", src)
        self.assertIn("Bearer", src)
        self.assertIn("X-Delta-CSRF", src)
        self.assertNotIn("order_pcb", src)
        self.assertNotIn("save_document", src)

    def test_release_eext_checksum_and_contents(self):
        self.assertTrue(RELEASE.is_file(), "release .eext missing")
        self.assertGreater(RELEASE.stat().st_size, 10000)
        sums = (EXT / "release" / "SHA256SUMS").read_text(encoding="utf-8").strip()
        expected = sums.split()[0]
        actual = hashlib.sha256(RELEASE.read_bytes()).hexdigest()
        self.assertEqual(actual, expected)
        with zipfile.ZipFile(RELEASE) as zf:
            names = set(zf.namelist())
            self.assertIn("extension.json", names)
            self.assertIn("dist/index.js", names)
            self.assertIn("images/logo.png", names)
            manifest = json.loads(zf.read("extension.json").decode("utf-8"))
            self.assertEqual(manifest["name"], "delta-eco-agent")
            bundle = zf.read("dist/index.js").decode("utf-8")
            for fn in ("deltaPair", "deltaAudit", "deltaFixPreview", "deltaSignoff", "deltaRulesMarket", "deltaAbout"):
                self.assertIn(fn, bundle)

    def test_readme_documents_install_and_boundaries(self):
        readme = (EXT / "README.md").read_text(encoding="utf-8")
        self.assertIn("127.0.0.1:49810", readme)
        self.assertIn("delta_local_bridge.py", readme)
        self.assertIn("不调用 `eda_order`", readme)
        self.assertIn("尚未在 EDA 扩展管理器中人工导入加载验证", readme)
        self.assertIn("doCrossProbeSelect", readme)


if __name__ == "__main__":
    unittest.main()
