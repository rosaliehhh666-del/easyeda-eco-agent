from __future__ import annotations

import runpy
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "cases" / "change-review" / "fixtures"
REVIEW = runpy.run_path(str(ROOT / "cases" / "change-review" / "run.py"))["review_snapshots"]


def load_json(name: str) -> dict:
    import json

    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def load_expected() -> dict:
    return yaml.safe_load((FIXTURES / "expected_changes.yaml").read_text(encoding="utf-8"))


def load_bom(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class ChangeReviewTest(unittest.TestCase):
    def test_complete_scope_and_bom_pass(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("complete.json"),
            load_expected(),
            load_bom("complete-bom.csv"),
        )
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["summary"]["bom"], "PASS")

    def test_cross_page_omission_fails_even_when_bom_matches_candidate(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("missed-cross-page.json"),
            load_expected(),
            load_bom("missed-cross-page-bom.csv"),
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertIn(
            "C_SENSOR",
            {item["ref"] for item in report["component_review"]["missing_expected"]},
        )
        self.assertEqual(report["bom_review"]["state"], "PASS")

    def test_stale_bom_part_number_fails(self):
        report = REVIEW(
            load_json("before.json"),
            load_json("complete.json"),
            load_expected(),
            load_bom("stale-bom.csv"),
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertIn(
            ("U_SENSOR", "manufacturerPart"),
            {
                (item["ref"], item["field"])
                for item in report["bom_review"]["mismatches"]
            },
        )

    def test_unexpected_property_change_fails(self):
        after = load_json("complete.json")
        after["components"][0]["footprint"] = "unexpected-footprint"
        report = REVIEW(
            load_json("before.json"),
            after,
            load_expected(),
            load_bom("complete-bom.csv"),
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertIn(
            ("U_PWR", "footprint"),
            {
                (item["ref"], item["field"])
                for item in report["component_review"]["unexpected_actual"]
            },
        )

    def test_expected_component_and_net_additions_pass(self):
        before = {
            "schema": "snapshot/v1",
            "components": [{"ref": "U1", "value": "LDO"}],
            "nets": [
                {
                    "identity": "net-before",
                    "label": "3V3",
                    "labels": ["3V3"],
                    "endpoints": ["U1.1"],
                }
            ],
        }
        after = {
            "schema": "snapshot/v1",
            "components": [
                {"ref": "U1", "value": "LDO"},
                {"ref": "TP1", "value": "TP"},
            ],
            "nets": [
                {
                    "identity": "net-after",
                    "label": "3V3",
                    "labels": ["3V3"],
                    "endpoints": ["TP1.1", "U1.1"],
                }
            ],
        }
        expected = {
            "version": 1,
            "expected_component_changes": [],
            "expected_component_additions": ["TP1"],
            "expected_net_additions": [
                {"endpoints": ["TP1.1", "U1.1"], "label": "3V3"}
            ],
            "expected_net_removals": [{"endpoints": ["U1.1"], "label": "3V3"}],
        }
        report = REVIEW(before, after, expected)
        self.assertEqual(report["state"], "PASS")
        self.assertEqual(report["component_review"]["state"], "PASS")
        self.assertEqual(report["net_review"]["state"], "PASS")
        self.assertEqual(report["summary"]["component_additions"], 1)

    def test_net_label_change_is_reported(self):
        before = {
            "schema": "snapshot/v1",
            "components": [{"ref": "U1", "value": "LDO"}],
            "nets": [
                {
                    "identity": "stable-net",
                    "label": "3V3",
                    "labels": ["3V3"],
                    "endpoints": ["U1.1"],
                }
            ],
        }
        after = {
            "schema": "snapshot/v1",
            "components": [{"ref": "U1", "value": "LDO"}],
            "nets": [
                {
                    "identity": "stable-net",
                    "label": "VIN",
                    "labels": ["VIN"],
                    "endpoints": ["U1.1"],
                }
            ],
        }
        report = REVIEW(
            before,
            after,
            {"version": 1, "expected_component_changes": []},
        )
        self.assertEqual(report["state"], "FAIL")
        self.assertEqual(report["net_review"]["label_changes"][0]["before"], ["3V3"])
        self.assertEqual(report["net_review"]["label_changes"][0]["after"], ["VIN"])


if __name__ == "__main__":
    unittest.main()
