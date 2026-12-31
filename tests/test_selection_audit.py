import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "cloud_selection_audit.py"

FIXTURE_NETLIST = """PROTEL NETLIST 2.0
[
Designator
C8
FOOTPRINT
C0603
Value
100nF
Manufacturer Part
MPN-X
Supplier Part

3D Model Title
C0805_L2.0-W1.3
Supplier Footprint
0805
]
[
Designator
C9
FOOTPRINT
C0603
Value
1uF
Manufacturer Part
MPN-X
Supplier Part
C14663
3D Model Title
C0603_L0.8
Supplier Footprint
0603
]
[
Designator
R52
FOOTPRINT
R0603
Value
DNP~120R
Manufacturer Part

Supplier Part

3D Model Title

]
[
Designator
C1
FOOTPRINT
C0603
Value
100nF
Manufacturer Part
CL10B104KB8NNNC
Supplier Part
C14663
3D Model Title
C0603_L0.8
Supplier Footprint
0603
]
(
VCC
C8-1
C9-1
)
(
GND
C8-2
R52-1
)
"""


def _load_mod():
    spec = importlib.util.spec_from_file_location("cloud_selection_audit", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SelectionAuditTest(unittest.TestCase):
    def test_refs_from_selection_variants(self):
        mod = _load_mod()
        self.assertEqual(mod.refs_from_selection({"selection": [{"type": "Region", "designator": None, "name": None}]}), [])
        ctx = {
            "selection": [
                {"type": "Component", "designator": "C8"},
                {"type": "component", "name": "C9"},
                {"type": "Net", "designator": None, "name": "VCC"},
                {"type": "Component", "designator": "C8"},
            ]
        }
        self.assertEqual(mod.refs_from_selection(ctx), ["C8", "C9"])
        self.assertEqual(mod.refs_from_selection({}), [])
        self.assertEqual(mod.normalize_refs([" C8, C9 ", "C9", "R52"]), ["C8", "C9", "R52"])

    def test_selection_audit_checks_and_library_candidates(self):
        mod = _load_mod()
        calls = []

        def fake_search(query, limit):
            calls.append((query, limit))
            return [
                {"name": "CL10B104KB8NNNC", "supplierId": "C14663", "footprint": "C0603", "description": "100nF"},
                {"name": "ALT", "supplierId": "C00000", "footprint": "C0603", "description": "alt"},
            ]

        report = mod.build_selection_audit(
            FIXTURE_NETLIST,
            ["C8", "C9", "ZZ9"],
            source="explicit_refs",
            library_search=2,
            max_queries=4,
            search_fn=fake_search,
        )
        self.assertEqual(report["schema"], "selection-audit/v1")
        self.assertTrue(report["readOnly"])
        self.assertEqual(report["cloudWrites"], 0)
        self.assertEqual(report["foundRefs"], ["C8", "C9"])
        self.assertEqual(report["missingRefs"], ["ZZ9"])
        s = report["summary"]
        self.assertEqual(s["selected"], 2)
        self.assertEqual(s["missing"], 1)
        self.assertEqual(s["footprintDesync"], 1)  # C8 C0603 vs C0805
        self.assertEqual(s["missingMpn"], 0)
        self.assertEqual(s["missingSupplierPart"], 1)  # C8 has empty supplier part
        self.assertEqual(s["missing3d"], 0)
        self.assertEqual(s["mpnMultiValue"], 2)  # C8 + C9 share MPN-X with different values
        by_ref = {c["ref"]: c for c in report["components"]}
        self.assertEqual(by_ref["C8"]["checks"]["footprint"], "candidate_desync")
        self.assertEqual(by_ref["C8"]["checks"]["basicLibrary"], "not_verified")
        self.assertIn("footprint_desync_candidate", by_ref["C8"]["findings"])
        self.assertIn("missing_supplier_part", by_ref["C8"]["findings"])
        self.assertEqual(by_ref["C9"]["checks"]["footprint"], "ok")
        self.assertEqual(by_ref["C8"]["voltageHint"]["voltage"], None)
        self.assertTrue(by_ref["C8"]["voltageHint"]["informationalOnly"])
        self.assertIn("VCC", by_ref["C8"]["nets"])
        self.assertEqual(calls, [("100nF C0603", 2)])
        cand = [c for c in report["libraryCandidates"] if c["ref"] == "C8"][0]
        self.assertEqual(cand["status"], "candidate_found")
        self.assertEqual(cand["candidates"][0]["supplierPart"], "C14663")
        self.assertEqual(len(cand["candidates"]), 2)

    def test_dnp_component_skips_library_search_and_voltage_hint(self):
        mod = _load_mod()
        calls = []

        def fake_search(query, limit):
            calls.append(query)
            return []

        report = mod.build_selection_audit(
            FIXTURE_NETLIST,
            ["R52"],
            source="explicit_refs",
            library_search=2,
            search_fn=fake_search,
        )
        self.assertEqual(calls, [])
        self.assertEqual(report["summary"]["missingMpn"], 1)
        self.assertEqual(report["summary"]["missing3d"], 1)
        cand = report["libraryCandidates"][0]
        self.assertEqual(cand["status"], "skipped")
        self.assertIn("DNP", cand["reason"])
        row = report["components"][0]
        self.assertEqual(row["voltageHint"]["voltage"], None)
        self.assertIn("missing_3d_model", row["findings"])

    def test_voltage_hint_parses_only_voltage_tokens(self):
        mod = _load_mod()
        self.assertEqual(mod.voltage_hint({"value": "10uF 50V X7R"})["voltage"], "50V")
        self.assertEqual(mod.voltage_hint({"value": "100nF"})["voltage"], None)
        self.assertEqual(mod.voltage_hint({"value": "4.7V"})["voltage"], "4.7V")

    def test_errors_for_no_refs_or_no_match(self):
        mod = _load_mod()
        with self.assertRaises(mod.SelectionError) as cm:
            mod.build_selection_audit(FIXTURE_NETLIST, [], source="explicit_refs")
        self.assertEqual(cm.exception.code, 3)
        with self.assertRaises(mod.SelectionError) as cm2:
            mod.build_selection_audit(FIXTURE_NETLIST, ["NOPE"], source="explicit_refs")
        self.assertEqual(cm2.exception.code, 4)

    def test_cli_offline_writes_json_and_html(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            netlist = td_path / "netlist.txt"
            netlist.write_text(FIXTURE_NETLIST, encoding="utf-8")
            out = td_path / "selection_audit.json"
            html_path = td_path / "selection_report.html"
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                rc = mod.main(["--netlist-file", str(netlist), "--refs", "C8,C9", "--out", str(out), "--html", str(html_path)])
            self.assertEqual(rc, 0)
            self.assertIn("SELECTION-AUDIT OK", buf.getvalue())
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["selected"], 2)
            page = html_path.read_text(encoding="utf-8")
            self.assertIn("Delta · 选中即查", page)
            self.assertIn("C8", page)
            self.assertNotIn("http://", page)
            self.assertNotIn("https://", page)
            # offline requires --refs
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                rc2 = mod.main(["--netlist-file", str(netlist), "--out", str(out)])
            self.assertEqual(rc2, 2)
            self.assertIn("--refs", err.getvalue())


if __name__ == "__main__":
    unittest.main()
