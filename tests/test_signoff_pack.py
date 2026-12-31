import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "signoff_pack.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("signoff_pack", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _audit_summary(**overrides):
    data = {
        "schema": "cloud-readonly-audit/v1",
        "mode": "offline_file",
        "scope": "all_schematic_pages",
        "readOnly": True,
        "cloudWrites": 0,
        "projectName": "Mock/BMS",
        "pagesAudited": 7,
        "schematicDocsAudited": 2,
        "components": 266,
        "nets": 171,
        "netlistSha256": "abc123",
        "pageErrors": [],
        "duplicateRefs": ["CN1"],
        "desyncCandidatesCount": 1,
        "desyncCandidates": [
            {"ref": "C8", "page": "BQ7693", "footprint": "C0603", "model3DTitle": "C0805_L2.0", "supplierFootprint": "0805"}
        ],
        "mpnValueCandidatesCount": 1,
        "mpnValueCandidates": [
            {"manufacturerPart": "MPN-X", "refs": ["C8", "C9"], "values": ["100nF", "1uF"], "count": 2}
        ],
        "missingProcurementCount": 1,
        "missingProcurementFields": [
            {"ref": "J1", "page": "P1", "value": "HDR", "footprint": "HDR-1x1", "missing": ["manufacturerPart"]}
        ],
        "protectedRefs": [],
        "protectedViolations": [],
    }
    data.update(overrides)
    return data


def _make_audit_dir(root: Path, **summary_overrides) -> Path:
    d = root / "audit"
    d.mkdir(parents=True)
    (d / "audit_summary.json").write_text(
        json.dumps(_audit_summary(**summary_overrides), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (d / "cloud_snapshot.json").write_text(
        json.dumps(
            {
                "schema": "snapshot/v1",
                "components": [
                    {"ref": "C8", "value": "100nF", "footprint": "C0603", "manufacturerPart": "MPN-X", "supplierPart": "C1", "page": "BQ7693"},
                    {"ref": "J1", "value": "HDR", "footprint": "HDR-1x1", "manufacturerPart": "", "supplierPart": "C2", "page": "P1"},
                ],
                "nets": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (d / "audit_report.html").write_text("<html><body>mock audit report</body></html>", encoding="utf-8")
    return d


class FakeOps:
    def __init__(self, project_name="Mock/BMS"):
        self.calls = ["eda_script", "eda_script", "eda_check"]
        self.project_name = project_name

    def get_project_status(self):
        return {"project": {"name": self.project_name, "friendlyName": self.project_name.split("/")[-1]}}

    def get_netlist(self):
        return "PROTEL NETLIST 2.0\n"

    def get_bom(self):
        return "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tSupplier Part\n1\t1\t100nF\tC8\tC0603\t100nF\tMPN-X\tC1\n"

    def run_schematic_drc(self):
        return {"ok": True, "passed": True, "errorCount": 0, "warningCount": 1, "total": 1, "violations": [{"type": "warn"}]}


class SignoffPackTest(unittest.TestCase):
    def test_live_pack_builds_zip_with_manifest_and_exceptions(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audit_dir = _make_audit_dir(root)
            out_dir = root / "packs"
            now = datetime(2026, 12, 31, 15, 30, 0, tzinfo=timezone.utc)
            res = mod.build_signoff_pack(audit_dir, out_dir, ops=FakeOps(), now=now)
            self.assertTrue(res["ok"])
            zip_path = Path(res["zipPath"])
            self.assertEqual(zip_path.name, "signoff-20261231-153000.zip")
            self.assertTrue(zip_path.is_file())
            self.assertTrue((out_dir / "signoff-20261231-153000.zip.sha256").is_file())
            self.assertEqual(res["failed"], 0)
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                root_name = "signoff-20261231-153000"
                for rel in (
                    "manifest.json",
                    "README.txt",
                    "exceptions.md",
                    "rule_evaluation.json",
                    "audit_summary.json",
                    "audit_report.html",
                    "cloud_snapshot.json",
                    "netlist.protel2.txt",
                    "bom/bom_from_eda.csv",
                    "bom/bom_from_snapshot.csv",
                    "drc/schematic_drc.json",
                ):
                    self.assertIn(f"{root_name}/{rel}", names, f"missing {rel}")
                manifest = json.loads(zf.read(f"{root_name}/manifest.json").decode("utf-8"))
                exceptions = zf.read(f"{root_name}/exceptions.md").decode("utf-8")
            self.assertEqual(manifest["schema"], "signoff-pack/v1")
            self.assertEqual(manifest["mode"], "live")
            self.assertTrue(manifest["readOnly"])
            self.assertEqual(manifest["cloudWrites"], 0)
            self.assertEqual(manifest["projectName"], "Mock/BMS")
            self.assertTrue(manifest["drc"]["included"])
            self.assertTrue(manifest["drc"]["passed"])
            self.assertEqual(manifest["drc"]["warningCount"], 1)
            self.assertEqual(manifest["gateway"]["writeToolsCalled"], 0)
            self.assertEqual(manifest["gateway"]["toolsCalled"], ["eda_check", "eda_script"])
            self.assertEqual(manifest["ruleEvaluation"]["overall"], "pass")
            # every included file except manifest.json self entry must match its recorded sha256
            with zipfile.ZipFile(zip_path) as zf:
                root_name = "signoff-20261231-153000"
                for item in manifest["items"]:
                    if item["status"] == "included" and item["file"] != "manifest.json":
                        data = zf.read(f"{root_name}/{item['file']}")
                        self.assertEqual(hashlib.sha256(data).hexdigest(), item["sha256"], item["file"])
            statuses = {i["file"] or i.get("key"): i for i in manifest["items"]}
            self.assertEqual(statuses["netlist.protel2.txt"]["status"], "included")
            self.assertEqual(statuses["bom/bom_from_eda.csv"]["status"], "included")
            self.assertEqual(statuses["drc/schematic_drc.json"]["status"], "included")
            for degraded in ("preview/screenshot_2d.png", "preview/screenshot_3d.png", "manufacturing/gerber.zip", "manufacturing/pick_place.csv", "manufacturing/schematic.pdf"):
                self.assertEqual(statuses[degraded]["status"], "skipped")
                self.assertTrue(statuses[degraded]["note"])
            self.assertIn("待人工确认", exceptions)
            self.assertIn("C8", exceptions)
            self.assertIn("MPN-X", exceptions)
            self.assertIn("J1", exceptions)
            self.assertIn("工程师确认人", exceptions)
            self.assertIn("cloudWrites：0", exceptions)

    def test_offline_pack_uses_snapshot_bom_and_marks_skips(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audit_dir = _make_audit_dir(root)
            res = mod.build_signoff_pack(audit_dir, root / "packs", ops=None, now=datetime(2026, 12, 31, 16, 0, 0, tzinfo=timezone.utc))
            self.assertTrue(res["ok"])
            manifest = res["manifest"]
            self.assertEqual(manifest["mode"], "offline")
            self.assertFalse(manifest["drc"]["included"])
            self.assertIsNone(manifest["drc"]["passed"])
            statuses = {i["file"] or i.get("key"): i for i in manifest["items"]}
            self.assertEqual(statuses["netlist.protel2.txt"]["status"], "skipped")
            self.assertEqual(statuses["bom/bom_from_eda.csv"]["status"], "skipped")
            self.assertEqual(statuses["drc/schematic_drc.json"]["status"], "skipped")
            self.assertEqual(statuses["bom/bom_from_snapshot.csv"]["status"], "included")
            self.assertEqual(statuses["bom/bom_from_snapshot.csv"]["bytes"] > 0, True)
            with zipfile.ZipFile(res["zipPath"]) as zf:
                bom = zf.read("signoff-20261231-160000/bom/bom_from_snapshot.csv").decode("utf-8-sig")
            self.assertIn("Designator", bom)
            self.assertIn("C8", bom)
            self.assertIn("J1", bom)

    def test_project_mismatch_is_rejected_by_default(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audit_dir = _make_audit_dir(root)
            ops = FakeOps(project_name="Rosalier/other-project")
            with self.assertRaises(mod.SignoffError) as cm:
                mod.build_signoff_pack(audit_dir, root / "packs", ops=ops)
            self.assertIn("differs from audit summary project", str(cm.exception))
            # diagnostic-only override builds a pack clearly marked as mismatch (not valid for signoff)
            res = mod.build_signoff_pack(
                audit_dir,
                root / "packs2",
                ops=FakeOps(project_name="Rosalier/other-project"),
                allow_project_mismatch=True,
                now=datetime(2026, 12, 31, 17, 0, 0, tzinfo=timezone.utc),
            )
            self.assertTrue(res["manifest"]["scopeMismatch"]["detected"])
            self.assertTrue(res["manifest"]["scopeMismatch"]["allowed"])
            with zipfile.ZipFile(res["zipPath"]) as zf:
                exceptions = zf.read("signoff-20261231-170000/exceptions.md").decode("utf-8")
                readme = zf.read("signoff-20261231-170000/README.txt").decode("utf-8")
            self.assertIn("范围不一致警告", exceptions)
            self.assertIn("范围不一致警告", readme)

    def test_readonly_redline_is_enforced(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad1 = _make_audit_dir(root / "a", cloudWrites=1)
            with self.assertRaises(mod.SignoffError):
                mod.build_signoff_pack(bad1, root / "packs")
            bad2 = _make_audit_dir(root / "b", readOnly=False)
            with self.assertRaises(mod.SignoffError):
                mod.build_signoff_pack(bad2, root / "packs")
            bad3 = _make_audit_dir(root / "c")
            (bad3 / "harness.txt").write_text("", encoding="utf-8")
            with self.assertRaises(mod.SignoffError):
                mod.build_signoff_pack(root / "missing", root / "packs")

    def test_bridge_ops_blocks_non_readonly_tools(self):
        mod = _load_mod()
        ops = mod.BridgeSignoffOps(Path("nonexistent-bridge.mjs"))
        with self.assertRaises(mod.SignoffError) as cm:
            ops._call("eda_export", {"action": "export_gerber"})
        self.assertIn("not allowed", str(cm.exception))
        with self.assertRaises(mod.SignoffError):
            ops._call("eda_project", {"action": "save_document"})

    def test_cli_offline_exit_code_and_summary(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audit_dir = _make_audit_dir(root)
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                rc = mod.main(["--audit-dir", str(audit_dir), "--out-dir", str(root / "packs"), "--offline"])
            self.assertEqual(rc, 0)
            self.assertIn("SIGNOFF-PACK OK", buf.getvalue())
            self.assertIn("cloud_writes=0", buf.getvalue())
            self.assertTrue(list((root / "packs").glob("signoff-*.zip")))


if __name__ == "__main__":
    unittest.main()
