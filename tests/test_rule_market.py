import hashlib
import importlib.util
import io
import json
import shutil
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rule_market.py"
OFFICIAL_PACK = ROOT / "templates" / "rules" / "official" / "delta-cloud-core.yaml"


def _load_mod():
    spec = importlib.util.spec_from_file_location("rule_market", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RuleMarketTest(unittest.TestCase):
    def test_build_index_from_official_pack(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "index.json"
            rc = mod.main(
                [
                    "build-index",
                    "--rules-dir",
                    str(ROOT / "templates" / "rules"),
                    "--out",
                    str(out),
                    "--updated",
                    "2026-12-31",
                ]
            )
            self.assertEqual(rc, 0)
            registry = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(registry["schema"], "delta-rule-registry/v1")
            self.assertEqual(registry["updated"], "2026-12-31")
            self.assertEqual(len(registry["packs"]), 1)
            pack = registry["packs"][0]
            self.assertEqual(pack["id"], "delta-cloud-core")
            self.assertEqual(pack["version"], "1.0.0")
            self.assertEqual(pack["rulesCount"], 8)
            self.assertEqual(pack["path"], "official/delta-cloud-core.yaml")
            expected_sha = hashlib.sha256(OFFICIAL_PACK.read_bytes()).hexdigest()
            self.assertEqual(pack["sha256"], expected_sha)
            self.assertIn("readonly", pack["tags"])
            self.assertEqual(pack["engines"], ["cloud-gateway-readonly"])

    def test_search_info_and_unknown_pack(self):
        mod = _load_mod()
        registry_path = ROOT / "templates" / "rules" / "market" / "index.json"
        registry, _ctx = mod.load_registry(registry_path)
        self.assertEqual([p["id"] for p in mod.selected_packs(registry, "mpn")], ["delta-cloud-core"])
        self.assertEqual(mod.selected_packs(registry, "no-such-tag-xyz"), [])
        info = mod._find_pack(registry, "delta-cloud-core")
        self.assertEqual(info["title"], "Delta 云端只读核心规则包")
        with self.assertRaises(mod.RuleMarketError):
            mod._find_pack(registry, "missing-pack")

    def test_install_verify_idempotent_and_force(self):
        mod = _load_mod()
        registry_path = ROOT / "templates" / "rules" / "market" / "index.json"
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "installed"
            first = mod.install_pack(registry_path, "delta-cloud-core", dest)
            self.assertEqual(first["status"], "installed")
            target = dest / "delta-cloud-core.yaml"
            self.assertEqual(target.read_bytes(), OFFICIAL_PACK.read_bytes())
            meta = json.loads((dest / "installed.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["schema"], "delta-rule-installed/v1")
            self.assertEqual(meta["installed"]["delta-cloud-core"]["version"], "1.0.0")
            second = mod.install_pack(registry_path, "delta-cloud-core", dest)
            self.assertEqual(second["status"], "unchanged")
            # different local content without --force must be refused
            target.write_text(target.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
            with self.assertRaises(mod.RuleMarketError):
                mod.install_pack(registry_path, "delta-cloud-core", dest)
            forced = mod.install_pack(registry_path, "delta-cloud-core", dest, force=True)
            self.assertEqual(forced["status"], "installed")
            self.assertEqual(target.read_bytes(), OFFICIAL_PACK.read_bytes())

    def test_checksum_mismatch_is_rejected(self):
        mod = _load_mod()
        registry_path = ROOT / "templates" / "rules" / "market" / "index.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        registry["packs"][0]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as td:
            fake_registry = Path(td) / "market" / "index.json"
            fake_registry.parent.mkdir(parents=True)
            fake_registry.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
            # share the real pack directory layout next to the fake market dir
            (Path(td) / "official").mkdir()
            shutil.copy2(OFFICIAL_PACK, Path(td) / "official" / "delta-cloud-core.yaml")
            dest = Path(td) / "dest"
            with self.assertRaises(mod.RuleMarketError) as cm:
                mod.install_pack(fake_registry, "delta-cloud-core", dest)
            self.assertIn("checksum mismatch", str(cm.exception))
            self.assertFalse((dest / "delta-cloud-core.yaml").exists())

    def test_install_from_http_registry(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "official").mkdir()
            shutil.copy2(OFFICIAL_PACK, root / "official" / "delta-cloud-core.yaml")
            registry = mod.build_index(root, base_url="", updated="2026-12-31")
            registry.pop("baseUrl", None)
            (root / "index.json").write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")

            class QuietHandler(SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(root), **kw)

                def log_message(self, *a):  # noqa: D102
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}/index.json"
                dest = root / "installed"
                result = mod.install_pack(url, "delta-cloud-core", dest)
                self.assertEqual(result["status"], "installed")
                self.assertEqual((dest / "delta-cloud-core.yaml").read_bytes(), OFFICIAL_PACK.read_bytes())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_static_page_renders_self_contained(self):
        mod = _load_mod()
        registry_path = ROOT / "templates" / "rules" / "market" / "index.json"
        registry, _ctx = mod.load_registry(registry_path)
        page = mod.render_market_page(registry)
        self.assertIn("Delta · 规则模板市场", page)
        self.assertIn("delta-cloud-core", page)
        self.assertIn("python scripts/rule_market.py install delta-cloud-core", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "market.html"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mod.main(["build-page", "--registry", str(registry_path), "--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertIn("RULE-MARKET PAGE OK", buf.getvalue())
            self.assertIn("delta-cloud-core", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
