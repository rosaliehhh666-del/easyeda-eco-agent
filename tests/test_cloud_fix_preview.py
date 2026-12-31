import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "cloud_fix_preview.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("cloud_fix_preview", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sample():
    snapshot = {
        "schema": "snapshot/v1",
        "components": [
            {"ref": "C1", "page": "power", "value": "100nF", "valueNorm": "100nF", "footprint": "C0603", "manufacturerPart": "", "supplierPart": "C14663"},
            {"ref": "R1", "page": "power", "value": "10kΩ", "valueNorm": "10kΩ", "footprint": "R0603", "manufacturerPart": "0603WAF1002T5E", "supplierPart": "C25804"},
        ],
    }
    summary = {
        "projectName": "Mock/BMS",
        "missingProcurementFields": [
            {"ref": "C1", "page": "power", "value": "100nF", "footprint": "C0603", "missing": ["manufacturerPart"]},
            {"ref": "C2", "page": "power", "value": "DNP", "footprint": "C0603", "missing": ["manufacturerPart"]},
        ],
        "mpnValueCandidates": [{"manufacturerPart": "0603WAF1002T5E", "refs": ["R1", "R2"], "values": ["10kΩ", "1kΩ"], "count": 2}],
        "desyncCandidates": [
            {"ref": "C1", "page": "power", "footprint": "C0603", "model3DTitle": "C0805_L2", "supplierFootprint": "0805"},
        ],
    }
    return snapshot, summary


class CloudFixPreviewTest(unittest.TestCase):
    def test_preview_with_candidate_search_and_plan(self):
        mod = _load_mod()
        snapshot, summary = _sample()
        queries = []

        def fake_search(_bridge, query, limit):
            queries.append((query, limit))
            return [
                {"name": "CL10B104KB8NNNC", "supplierId": "C14663", "footprint": "C0603", "description": "100nF 50V X7R"},
                {"name": "CL10B104KB8NNN", "supplierId": "C00000", "footprint": "C0603", "description": "alt"},
            ]

        result = mod.build_preview(snapshot, summary, library_search=2, max_queries=5, search_fn=fake_search)
        prev, plan = result["preview"], result["plan"]
        self.assertFalse(prev["readOnlyPreview"] is False)
        self.assertEqual(len(queries), 1)
        self.assertEqual(queries[0], ("100nF C0603", 2))
        by_kind = {}
        for i in prev["items"]:
            by_kind.setdefault(i["kind"], []).append(i)
        c1 = next(i for i in by_kind["missing_procurement"] if i["ref"] == "C1")
        self.assertEqual(c1["status"], "candidate_found")
        self.assertTrue(c1["autoCandidate"])
        self.assertEqual(c1["suggested"]["supplierPart"], "C14663")
        c2 = next(i for i in by_kind["missing_procurement"] if i["ref"] == "C2")
        self.assertEqual(c2["status"], "skipped")
        self.assertIn("DNP", c2["reason"])
        self.assertEqual(by_kind["mpn_value_mismatch"][0]["status"], "manual_review")
        self.assertEqual(by_kind["footprint_desync"][0]["status"], "manual_review")
        self.assertEqual(by_kind["footprint_desync"][0]["refs"], ["C1"])
        # Plan only contains the C1 candidate change, requires confirmation, not executed.
        self.assertTrue(plan["requiresHumanConfirmation"])
        self.assertFalse(plan["executed"])
        self.assertEqual(len(plan["items"]), 1)
        self.assertEqual(plan["items"][0]["ref"], "C1")
        self.assertEqual(plan["items"][0]["changes"], {"manufacturerPart": "CL10B104KB8NNNC"})

    def test_offline_cli_writes_artifacts_without_bridge_calls(self):
        mod = _load_mod()
        snapshot, summary = _sample()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "cloud_snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")
            (tmp / "audit_summary.json").write_text(json.dumps(summary), encoding="utf-8")
            out = tmp / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = mod.main(["--audit-dir", str(tmp), "--out", str(out), "--library-search", "0"])
            self.assertEqual(rc, 0)
            self.assertTrue((out / "fix_preview.json").is_file())
            self.assertTrue((out / "fix_plan.json").is_file())
            html_text = (out / "fix_preview.html").read_text(encoding="utf-8")
            self.assertIn("云端修复预览", html_text)
            self.assertIn("C1", html_text)
            preview = json.loads((out / "fix_preview.json").read_text(encoding="utf-8"))
            self.assertEqual(preview["counts"]["libraryQueries"], 0)
            # Without library search, C1 is needs_manual_input and plan has no items.
            c1 = next(i for i in preview["items"] if i["kind"] == "missing_procurement" and i["ref"] == "C1")
            self.assertEqual(c1["status"], "needs_manual_input")
            plan = json.loads((out / "fix_plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["items"], [])
            self.assertEqual(plan["executed"], False)


if __name__ == "__main__":
    unittest.main()
