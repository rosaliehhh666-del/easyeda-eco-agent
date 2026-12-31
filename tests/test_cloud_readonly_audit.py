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

        def fake_cli(_bridge, tool, args, *_):
            calls.append((tool, args))
            if tool == "eda_project":
                return 0, json.dumps({"project": {"name": "Mock/BMS"}, "pages": [{"type": "sch", "name": "P1"}]}), ""
            if tool == "eda_script":
                return 0, SAMPLE_PROTEL2, ""
            raise AssertionError(f"unexpected tool {tool}")

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            with (
                mock.patch.object(mod, "_run_bridge_cli", side_effect=fake_cli),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = mod.main(["--live", "--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(calls[0], ("eda_project", {"action": "get_status"}))
            self.assertEqual(calls[1][0], "eda_script")
            self.assertIn("getNetlistFile", calls[1][1]["code"])
            self.assertEqual(len(calls), 2)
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


    def test_normalize_value_equivalences(self):
        mod = _load_mod()
        self.assertEqual(mod.normalize_value("0.1uF"), "100nF")
        self.assertEqual(mod.normalize_value("100nF"), "100nF")
        self.assertEqual(mod.normalize_value("0.1µF"), "100nF")
        self.assertEqual(mod.normalize_value("4.7k"), "4.7kΩ")
        self.assertEqual(mod.normalize_value("4.7kΩ"), "4.7kΩ")
        self.assertEqual(mod.normalize_value("4700Ω"), "4.7kΩ")
        self.assertEqual(mod.normalize_value("10R"), "10Ω")
        self.assertEqual(mod.normalize_value("1M"), "1MΩ")
        self.assertEqual(mod.normalize_value("4.7K"), "4.7kΩ")
        # Same value in different spellings must NOT be flagged as MPN multi-value.
        comps = [
            {"ref": "C1", "value": "0.1uF", "footprint": "C0603", "manufacturerPart": "MPN-C", "supplierPart": "C1"},
            {"ref": "C2", "value": "100nF", "footprint": "C0603", "manufacturerPart": "MPN-C", "supplierPart": "C1"},
        ]
        cands, missing = mod._analyze_consistency(comps)
        self.assertEqual(cands, [])
        comps[1]["value"] = "1uF"
        cands, _ = mod._analyze_consistency(comps)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["manufacturerPart"], "MPN-C")

    def _netlist_for(self, ref: str, value: str, net: str) -> str:
        return f"""PROTEL NETLIST 2.0
[
DESIGNATOR
{ref}
FOOTPRINT
R0603
PARTTYPE
{value}
Device
0603WAF
Manufacturer Part
MPN-{ref}
Supplier Part
C000{ref[-1]}
*
]
(
{net}
{ref}-1 RES-1 Passive
{ref}-2 RES-2 Passive
)
"""

    def test_all_pages_mocked_loop_restores_active_and_never_writes(self):
        mod = _load_mod()
        calls = []
        netlists = {
            "pa": self._netlist_for("R1", "10kΩ", "NETA"),
            "pb": self._netlist_for("R2", "4.7kΩ", "NETB"),
        }
        state = {"page": "pb"}

        def fake_cli(_bridge, tool, args, *_):
            calls.append((tool, args.get("action"), args.get("uuid")))
            if tool == "eda_project" and args["action"] == "get_status":
                return 0, json.dumps({
                    "project": {"name": "Mock/BMS"},
                    "pages": [
                        {"type": "sch", "name": "PageA", "uuid": "pa"},
                        {"type": "sch", "name": "PageB", "uuid": "pb"},
                        {"type": "pcb", "name": "PCB1", "uuid": "pcb1"},
                    ],
                    "documents": [{"type": "sch", "name": "", "uuid": "pb", "active": True}],
                }), ""
            if tool == "eda_project" and args["action"] == "open_page":
                state["page"] = args["uuid"]
                return 0, json.dumps({"ok": True, "action": "open_page", "uuid": args["uuid"]}), ""
            if tool == "eda_script":
                return 0, netlists[state["page"]], ""
            raise AssertionError(f"unexpected call {tool} {args}")

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            with (
                mock.patch.object(mod, "_run_bridge_cli", side_effect=fake_cli),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = mod.main(["--live", "--all-pages", "--out", str(out)])
            self.assertEqual(rc, 0)
            summary = json.loads((out / "audit_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["scope"], "all_schematic_pages")
            self.assertEqual(summary["pagesAudited"], 2)
            self.assertEqual(summary["schematicDocsAudited"], 2)
            self.assertEqual(summary["components"], 2)
            self.assertEqual(summary["nets"], 2)
            self.assertEqual(summary["cloudWrites"], 0)
            self.assertEqual(summary["tabSwitches"], 3)  # pa, pb, restore pb
            self.assertEqual(summary["duplicateRefs"], [])
            # Only get_status / open_page / eda_script(read-only) — never any write action.
            self.assertTrue(all(t in ("eda_project", "eda_script") for t, _, _ in calls))
            self.assertTrue(all(a in ("get_status", "open_page", None) for _, a, _ in calls))
            opens = [u for t, a, u in calls if a == "open_page"]
            self.assertEqual(opens, ["pa", "pb", "pb"])
            snap = json.loads((out / "cloud_snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual({c["ref"] for c in snap["components"]}, {"R1", "R2"})
            self.assertFalse(snap["crossPageNetsMerged"])

    def test_baseline_diff_detects_value_change_net_and_protected_violation(self):
        mod = _load_mod()
        base_text = self._netlist_for("R1", "10kΩ", "NETA")
        cur_text = self._netlist_for("R1", "4.7kΩ", "NETB")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base_dir = tmp / "base"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = mod.main(["--netlist-file", str(self._write(tmp / "base.json", {"netlist": base_text})), "--out", str(base_dir)])
            self.assertEqual(rc, 0)
            out = tmp / "cur"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = mod.main([
                    "--netlist-file", str(self._write(tmp / "cur.json", {"netlist": cur_text})),
                    "--baseline", str(base_dir / "cloud_snapshot.json"),
                    "--protected-refs", "R1",
                    "--out", str(out),
                ])
            self.assertEqual(rc, 0)
            summary = json.loads((out / "audit_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["diff"]["summary"]["componentsChanged"], 1)
            change = summary["diff"]["componentsChanged"][0]
            self.assertEqual(change["ref"], "R1")
            self.assertIn("value", change["changes"])
            self.assertEqual(summary["diff"]["summary"]["netsAdded"], 1)
            self.assertEqual(summary["diff"]["summary"]["netsRemoved"], 1)
            self.assertEqual(len(summary["protectedViolations"]), 1)
            self.assertEqual(summary["protectedViolations"][0]["ref"], "R1")
            self.assertIn("value", summary["protectedViolations"][0]["fieldChanges"])
            self.assertTrue((out / "audit_diff.json").is_file())
            html_report = (out / "audit_report.html").read_text(encoding="utf-8")
            self.assertIn("与基线对比", html_report)
            self.assertIn("R1", html_report)

    @staticmethod
    def _write(path: Path, payload) -> Path:
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
