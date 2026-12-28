from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from eir import blocks, cli, regression, scaffold


def _snapshot() -> dict:
    return {
        "schema": "snapshot/v1",
        "components": [
            {"ref": "U1", "footprint": "pkg-u1", "footprintName": "IC"},
            {"ref": "C1", "footprint": None, "footprintName": None},
        ],
        "pins": [
            {"ref": "U1", "number": "1", "netLabel": "3V3", "net": "net-3v3"},
            {"ref": "U1", "number": "2", "netLabel": "GND", "net": "net-gnd"},
            {"ref": "C1", "number": "1", "netLabel": "3V3", "net": "net-3v3"},
            {"ref": "C1", "number": "2", "netLabel": "GND", "net": "net-gnd"},
        ],
        "nets": [
            {"identity": "net-3v3", "label": "3V3", "labels": ["3V3"], "endpoints": ["U1.1", "C1.1"]},
            {"identity": "net-gnd", "label": "GND", "labels": ["GND"], "endpoints": ["U1.2", "C1.2"]},
        ],
    }


class ScaffoldTest(unittest.TestCase):
    def test_generated_drafts_lint_and_check_baseline_snapshot(self) -> None:
        snapshot_doc = _snapshot()
        documents = scaffold.build_documents(snapshot_doc)
        blocks_doc = documents["blocks.yaml"]
        suite_doc = documents["tests.yaml"]

        self.assertEqual(len(blocks_doc["blocks"]), 2)
        self.assertEqual(documents["_summary"]["connectedPinAssertions"], 4)
        self.assertEqual(
            documents["protected_objects.yaml"]["protectedObjects"],
            [{"kind": "footprint", "ref": "U1"}],
        )
        self.assertEqual(blocks.lint_blocks(blocks_doc, snapshot_doc), [])
        self.assertTrue(regression.run_regression(suite_doc, snapshot_doc)["passed"])

    def test_cli_writes_review_drafts_and_refuses_to_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_path = root / "snapshot.json"
            out_dir = root / "scaffold"
            snapshot_path.write_text(json.dumps(_snapshot()), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = cli.main(
                    ["scaffold", "--snapshot", str(snapshot_path), "--out", str(out_dir)]
                )
            self.assertEqual(result, 0)
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["reviewRequired"])
            self.assertEqual(len(payload["files"]), 3)
            self.assertTrue((out_dir / "blocks.yaml").is_file())
            self.assertTrue((out_dir / "tests.yaml").is_file())
            self.assertTrue((out_dir / "protected_objects.yaml").is_file())

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = cli.main(
                    ["scaffold", "--snapshot", str(snapshot_path), "--out", str(out_dir)]
                )
            self.assertEqual(result, 3)
            self.assertEqual(
                json.loads(stdout.getvalue())["error"]["code"],
                "E_INVALID_INPUT",
            )

    def test_rejects_duplicate_component_refs_and_unknown_pin_refs(self) -> None:
        wrong_schema = _snapshot()
        wrong_schema["schema"] = "other/v1"
        with self.assertRaisesRegex(ValueError, "snapshot schema"):
            scaffold.build_documents(wrong_schema)

        duplicate = _snapshot()
        duplicate["components"].append({"ref": "U1"})
        with self.assertRaisesRegex(ValueError, "duplicate component ref"):
            scaffold.build_documents(duplicate)

        unknown_pin = _snapshot()
        unknown_pin["pins"].append({"ref": "R99", "number": "1", "netLabel": "GND"})
        with self.assertRaisesRegex(ValueError, "unknown ref"):
            scaffold.build_documents(unknown_pin)

    def test_infers_supply_and_ground_port_roles_and_lints_clean(self) -> None:
        snap = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "R1", "footprint": "fp-r1", "manufacturerPart": "0603WAF1001T5E"},
            ],
            "pins": [
                {"ref": "R1", "number": "1", "netLabel": "3V3", "net": "n1"},
                {"ref": "R1", "number": "2", "netLabel": "LED_A", "net": "n2"},
                {"ref": "R1", "number": "3", "netLabel": "GND", "net": "n3"},
            ],
            "nets": [
                {"identity": "n1", "label": "3V3", "labels": ["3V3"], "endpoints": ["R1.1"]},
                {"identity": "n2", "label": "LED_A", "labels": ["LED_A"], "endpoints": ["R1.2"]},
                {"identity": "n3", "label": "GND", "labels": ["GND"], "endpoints": ["R1.3"]},
            ],
        }
        docs = scaffold.build_documents(snap)
        roles = {p["net"]: p["role"] for p in docs["blocks.yaml"]["blocks"][0]["ports"]}
        self.assertEqual(roles["3V3"], "supply")
        self.assertEqual(roles["GND"], "ground")
        self.assertEqual(roles["LED_A"], "review_required")
        self.assertEqual(blocks.lint_blocks(docs["blocks.yaml"], snap), [])
        self.assertEqual(docs["_summary"]["supplyNets"], 1)
        self.assertEqual(docs["_summary"]["groundNets"], 1)

    def test_detects_sibling_groups_and_priority_tiers(self) -> None:
        snap = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "J1", "footprint": "fp-j1", "manufacturerPart": "USB-C"},
                {"ref": "U1", "footprint": "fp-u1", "manufacturerPart": "LDO-3V3"},
                {"ref": "R1", "footprint": "fp-r", "value": "1k", "manufacturerPart": "RES-1K", "supplierPart": "C1"},
                {"ref": "R2", "footprint": "fp-r", "value": "1k", "manufacturerPart": "RES-1K", "supplierPart": "C1"},
                {"ref": "C1", "footprint": "fp-c", "manufacturerPart": "CAP-100N"},
            ],
            "pins": [],
            "nets": [],
        }
        docs = scaffold.build_documents(snap)
        prot = docs["protected_objects.yaml"]
        self.assertEqual(prot["priorityTiers"]["highPriority"], ["J1", "U1"])
        self.assertEqual(prot["priorityTiers"]["standard"], ["C1", "R1", "R2"])
        self.assertEqual(len(prot["siblingGroups"]), 1)
        self.assertEqual(prot["siblingGroups"][0]["manufacturerPart"], "RES-1K")
        self.assertEqual(prot["siblingGroups"][0]["refs"], ["R1", "R2"])

    def test_cli_review_draft_flag_integrates_with_change_review(self) -> None:
        import runpy
        import yaml

        review_fn = runpy.run_path(str(Path(__file__).resolve().parents[1] / "cases" / "change-review" / "run.py"))["review_snapshots"]
        snap = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "R1", "footprint": "fp-r", "value": "1k", "manufacturerPart": "RES-1K", "supplierPart": "C1"},
                {"ref": "R2", "footprint": "fp-r", "value": "1k", "manufacturerPart": "RES-1K", "supplierPart": "C1"},
            ],
            "pins": [],
            "nets": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap_path = root / "snapshot.json"
            out_dir = root / "scaffold"
            snap_path.write_text(json.dumps(snap), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = cli.main(
                    ["scaffold", "--snapshot", str(snap_path), "--out", str(out_dir), "--review-draft"]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(len(payload["files"]), 4)
            draft_path = out_dir / "review_consistency_draft.yaml"
            self.assertTrue(draft_path.is_file())
            draft_doc = yaml.safe_load(draft_path.read_text(encoding="utf-8"))
            report = review_fn(snap, snap, draft_doc)
            self.assertEqual(report["state"], "PASS")
            self.assertEqual(report["consistency_review"]["state"], "PASS")


if __name__ == "__main__":
    unittest.main()
