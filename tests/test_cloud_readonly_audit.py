import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "cloud_readonly_audit.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("cloud_readonly_audit", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SAMPLE_PROTEL2 = """PROTEL NETLIST 2.0
[
DESIGNATOR
C8
FOOTPRINT
C0603
PARTTYPE
1uF
Device
CL10A105KB8NNNC
Symbol
CAP
Manufacturer Part
FN21F104Z500PAG
Supplier Part
C525279
Supplier Footprint
0805
3D Model Title
C0805_L2.0-W1.3-H1.3

*
]
[
DESIGNATOR
R1
FOOTPRINT
R0603
PARTTYPE
10kΩ
Device
0603WAF1002T5E
Symbol
RES
Manufacturer Part
0603WAF1002T5E
Supplier Part
C25804
Supplier Footprint
0603
3D Model Title
R0603

*
]
(
VCC
C8-1 CAP-1 Passive
R1-1 RES-1 Passive
)
(
GND
C8-2 CAP-2 Passive
)
"""


class CloudReadonlyAuditTest(unittest.TestCase):
    def test_parse_protel2_netlist_produces_snapshot_and_detects_4layer_desync(self):
        mod = _load_mod()
        snap, desync = mod.parse_protel2_netlist(SAMPLE_PROTEL2, project_name="TestCloud")
        self.assertEqual(snap["schema"], "snapshot/v1")
        self.assertTrue(snap["readOnly"])
        self.assertEqual(len(snap["components"]), 2)
        self.assertEqual(len(snap["nets"]), 2)
        by_ref = {c["ref"]: c for c in snap["components"]}
        self.assertEqual(by_ref["R1"]["pinNumbers"], ["1"])
        self.assertEqual(by_ref["C8"]["pinNumbers"], ["1", "2"])
        self.assertEqual(len(desync), 1)
        self.assertEqual(desync[0]["ref"], "C8")
        self.assertEqual(desync[0]["sizeCodesFound"], ["0603", "0805"])
        self.assertEqual(desync[0]["status"], "needs_review")

    def test_offline_cli_writes_snapshot_and_summary(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            nl = tmp / "netlist.json"
            nl.write_text(json.dumps({"ok": True, "netlist": SAMPLE_PROTEL2}), encoding="utf-8")
            out = tmp / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = mod.main(["--netlist-file", str(nl), "--out", str(out)])
            self.assertEqual(rc, 0)
            summary = json.loads((out / "audit_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "offline_file")
            self.assertEqual(summary["cloudWrites"], 0)
            self.assertEqual(summary["components"], 2)
            self.assertEqual(summary["desyncCandidatesCount"], 1)

    def test_live_cli_mocked_bridge_zero_writes(self):
        mod = _load_mod()
        calls = []

        def fake_bridge(_bridge, tool, args):
            calls.append((tool, args))
            if tool == "eda_project":
                return {"project": {"name": "Mock/BMS"}, "pages": [{"type": "sch", "name": "P1"}]}
            return {"ok": True, "netlist": SAMPLE_PROTEL2}

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            with (
                mock.patch.object(mod, "_call_bridge", side_effect=fake_bridge),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = mod.main(["--live", "--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(
                calls,
                [
                    ("eda_project", {"action": "get_status"}),
                    ("eda_check", {"action": "get_netlist"}),
                ],
            )
            summary = json.loads((out / "audit_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["mode"], "live")
            self.assertEqual(summary["projectName"], "Mock/BMS")
            self.assertEqual(summary["pagesCount"], 1)
            self.assertEqual(summary["scope"], "active_schematic_page")
            self.assertEqual(summary["schematicPages"], 1)
            self.assertEqual(summary["pcbDocs"], 0)
            html_report = (out / "audit_report.html").read_text(encoding="utf-8")
            self.assertIn("Mock/BMS", html_report)
            self.assertIn("C8", html_report)
            self.assertIn("0603, 0805", html_report)

    def test_analyze_consistency_detects_mpn_mixed_values_and_missing_procurement(self):
        mod = _load_mod()
        comps = [
            {"ref": "R1", "value": "1kΩ", "footprint": "R0603", "manufacturerPart": "MPN-X", "supplierPart": "C1"},
            {"ref": "R2", "value": "10kΩ", "footprint": "R0603", "manufacturerPart": "MPN-X", "supplierPart": "C1"},
            {"ref": "J1", "value": "HDR", "footprint": "HDR", "manufacturerPart": "", "supplierPart": "C81276"},
        ]
        mpn_cands, missing = mod._analyze_consistency(comps)
        self.assertEqual(len(mpn_cands), 1)
        self.assertEqual(mpn_cands[0]["manufacturerPart"], "MPN-X")
        self.assertEqual(mpn_cands[0]["values"], ["10kΩ", "1kΩ"])
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["ref"], "J1")
        self.assertEqual(missing[0]["missing"], ["manufacturerPart"])


if __name__ == "__main__":
    unittest.main()
