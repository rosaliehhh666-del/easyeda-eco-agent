from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASE_DIR = ROOT / "cases" / "real-ad131m04-tp1"
SPEC = importlib.util.spec_from_file_location("real_ad131m04_tp1_case", CASE_DIR / "run.py")
assert SPEC is not None and SPEC.loader is not None
case = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(case)


class RealAd131m04Tp1CaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.expected = case._expected()
        self.changeset = json.loads((CASE_DIR / "spec.json").read_text(encoding="utf-8"))
        self.changeset["blockUpdates"] = self.expected["block_updates"]
        self.changeset["changesetId"] = case.CHANGES_ID

    def test_checked_in_spec_matches_whitelist(self) -> None:
        self.assertEqual(case._plan_errors(self.changeset, self.expected), [])

    def test_whitelist_rejects_extra_operation_and_missing_protection(self) -> None:
        extra_op = json.loads(json.dumps(self.changeset))
        extra_op["operations"].append({"op": "remove_component", "ref": "R1"})
        self.assertTrue(case._plan_errors(extra_op, self.expected))

        extra_field = json.loads(json.dumps(self.changeset))
        extra_field["operations"][0]["footprint"] = "unexpected"
        self.assertTrue(case._plan_errors(extra_field, self.expected))

        missing_protection = json.loads(json.dumps(self.changeset))
        missing_protection["protectedObjects"].pop()
        self.assertTrue(case._plan_errors(missing_protection, self.expected))

    def test_outcome_accepts_only_tp1_endpoint_on_existing_rail(self) -> None:
        old_endpoints = ["C10.2", "L1.2", "U1.1"]
        new_endpoints = old_endpoints + ["TP1.1"]
        report = {
            "state": "PASS",
            "summary": {
                "intent": "PASS",
                "regression": "PASS",
                "global": "PASS",
                "protected": "PASS",
                "diff": "PASS",
                "trace": "PASS",
            },
            "sections": {
                "intent": {"summary": {"total": 11, "pass": 11}},
                "regression": {"summary": {"total": 5, "pass": 5}},
                "protected": {
                    "state": "PASS",
                    "results": [{"object": {"ref": ref}} for ref in sorted(case.PROTECTED_REFS)],
                },
            },
            "diff": {
                "object": {
                    "components": {"added": ["TP1"], "removed": [], "changed": []},
                    "nets": {
                        "added": [{"label": "3.3V_A", "endpoints": new_endpoints}],
                        "removed": [{"label": "3.3V_A", "endpoints": old_endpoints}],
                    },
                },
                "electrical": {"bomDelta": {"add": 1, "remove": 0, "replace": 0}},
                "file": {
                    "files": {
                        "unchanged": self.expected["unchanged_files"],
                        "changed": [],
                        "added": [],
                        "removed": [],
                    }
                },
            },
        }
        errors = case._outcome_errors(
            {"components": [{"ref": "R1"}]},
            self.changeset,
            {"state": "COMMITTED"},
            report,
            self.expected,
        )
        self.assertEqual(errors, [])

        report["diff"]["object"]["nets"]["added"][0]["endpoints"].append("R1.1")
        errors = case._outcome_errors(
            {"components": [{"ref": "R1"}]},
            self.changeset,
            {"state": "COMMITTED"},
            report,
            self.expected,
        )
        self.assertTrue(any("3.3V_A endpoints changed beyond TP1.1" in error for error in errors))

    def test_after_snapshot_checks_exact_testpoint_library_part_and_net(self) -> None:
        after = {
            "components": [{
                "ref": "TP1",
                "manufacturerPart": "5010",
                "supplierPart": "C9900013362",
                "footprintName": "Keystone5010",
            }],
            "pins": [{"ref": "TP1", "number": "1", "netLabel": "3.3V_A"}],
        }
        self.assertEqual(case._snapshot_errors(after, self.expected), [])

        after["components"][0]["manufacturerPart"] = "wrong-part"
        self.assertTrue(case._snapshot_errors(after, self.expected))


if __name__ == "__main__":
    unittest.main()
